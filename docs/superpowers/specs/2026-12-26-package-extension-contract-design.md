# 场景包扩展契约与目录发现（方案 B，分两步）

**日期**：2026-12-26
**基线**：`0f20ace73c54b9c95cba474d8af04857759ec22a`（main 0.15.20）
**目标**：平台不写死业务名单；平台扫描指定文件夹注册扩展；业务包按契约暴露能力/行为。

## 分两步（各自独立 PR）

- **B-1（本 PR）**：能力契约与目录发现机制；清掉 `service.py`、`runtime.py`、`creation_fence.py` 中全部业务包名名单/条件（共 20 处代码）。`app.py` 的运营入口留到 B-2。
- **B-2（下一 PR）**：运营 MCP 入口契约（`app.py` 不再 import `operator_episode`、`ai_docs`/`ai_doctor` 走契约、scope 解析走契约）。

## 一、关键工程约束（实测确认）

1. 热更新快照加载器（`backend/hotupdate/loader.py` 的 `_DynamicImportCheck`）拒绝 `importlib.import_module(...)` 与 `__import__(...)`（非字面量或 backend 名一律拒绝）。
   已实测允许的写法：`importlib.util.find_spec(name)` + `importlib.util.module_from_spec(spec)` + `spec.loader.exec_module(mod)`。
2. 在快照中，模块 `__package__` 带 generation 前缀（如 `_zane_gen_gen_3.backend.domains.packages.extensions`）。
   因此用 `f"{__package__}.{stem}"` 构造全名，`find_spec` 会走 `sys.meta_path` 中的 `GenerationFinder`，拿到 `_SnapshotLoader`（会自动重写文件内 `backend.*` import 并做动态导入检查）。
   扩展模块内部统一使用**相对导入**（`from ..runtime import ...`、`from .contract import ...`）最稳妥。
3. 手动 `exec_module` 前必须 `sys.modules[spec.name] = module`，失败时清理，避免半加载状态。

## 二、目录与契约

新包：`backend/domains/packages/extensions/`

- `contract.py`：契约类型与 `ExtensionRegistry`（无第三方依赖）。
- `__init__.py`：`discover_extensions(directory: Path | None = None) -> ExtensionRegistry`、`get_default_extension_registry()`（懒加载单例）。`__init__.py` 只 import `contract.py`，不在模块导入期扫描，避免环。
- `drama.py`：drama 业务契约（覆盖 `drama_studio`、`drama_episode`）。
- `story_video.py`：story_video 业务契约（覆盖 `story_video`）。

### `ExtensionContract`（frozen dataclass, slots=True）

字段（语义逐一对齐现有行为，不新增能力）：

| 字段 | 类型/默认 | 替代的原平台写死逻辑 |
| --- | --- | --- |
| `package_ids` | `tuple[str, ...]`（必填非空） | 契约声明自己覆盖哪些包 |
| `user_state` | `bool = False` | `service.py` `_USER_STATE_PACKAGES`（私有工作台存储判断） |
| `asset_save` | `bool = False` | `runtime.py` `_ASSET_SAVE_PACKAGES` |
| `creation_fence` | `bool = False` | `service.py` 819 / 992 行的 `package_id != "drama_studio"` 判定 |
| `export_kinds` | `tuple[str, ...] = ()` | `runtime.py` `write_export` 的「包名 + kind」分派条件 |
| `export_video_filename` | `str | None = None` | `runtime.py` `read_export` 的 mp4 文件名分支 |
| `export_strict_video` | `bool = False` | True=文件不存在即 404（drama）；False=不存在回退 zip（story） |
| `presentation_repair` | `Callable[[dict], None] | None = None` | `service.py:640` drama 专属 presentation 修复块（整段搬进 `drama.py`） |

### `ExtensionRegistry`

- 构造 `ExtensionRegistry(contracts: Iterable[ExtensionContract])`：
  - 校验 `package_ids` 非空；同一 `package_id` 出现在两个契约里 → 抛 `ValueError`（启动即失败，不静默覆盖）。
  - 不允许空 registry 抛错（`contract.py` 自身测试要构造空 registry）；空注册表 `for_package` 返回 None。
- 方法：`for_package(package_id: str) -> ExtensionContract | None`；`contracts()` 返回元组；`package_ids()` 返回覆盖的包 id 集合。

### 各模块契约值（与现状等价）

`drama.py` 导出 `CONTRACTS: tuple[ExtensionContract, ...]`（两个条目）：
1. `package_ids=("drama_studio",)`：`user_state=True, asset_save=True, creation_fence=True, export_kinds=("episode-video","video-keyframes","split-storyboard-panels","concat-segment-clips"), export_video_filename=<episode.mp4 常量>, export_strict_video=True, presentation_repair=_repair_drama_presentation`。
2. `package_ids=("drama_episode",)`：同上但 `creation_fence=False`、`presentation_repair=None`（现状只对 `drama_studio` 开这两项）。

`story_video.py` 导出 `CONTRACTS`（一个条目）：
- `package_ids=("story_video",)`：`user_state=True, asset_save=True, creation_fence=False, export_kinds=("story-video","story-timeline"), export_video_filename=<_STORY_VIDEO_FILENAME 常量>, export_strict_video=False, presentation_repair=None`。

`extensions/__init__.py` 的 `discover_extensions`：
- 默认扫描 `Path(__file__).resolve().parent` 下非 `_` 开头的 `*.py`，跳过 `contract.py`（纯契约定义模块不导出 `CONTRACTS`）；收集每个模块的 `CONTRACTS` 元组（若模块没有 `CONTRACTS` 属性则跳过，允许后续放 helper 模块）。
- 返回 `ExtensionRegistry`。
- 文件名顺序排序（`sorted`）保证确定性。
- 模块导入失败要抛出带模块名的错误，不能吞掉后静默漏能力。

## 三、平台接线（B-1）

### `CodePackageService`（service.py）
- `__init__` 增 `extensions: ExtensionRegistry | None = None` → `self._extensions = extensions if extensions is not None else get_default_extension_registry()`。
- 3 处 `package_id in _USER_STATE_PACKAGES` 改为 `(c := self._extensions.for_package(package_id)) is not None and c.user_state`（可用小 helper `_uses_user_state(package_id)`）。
- `presentation_repair`：替换 `man.package_id == "drama_studio"` 块。
- 819、992 行 `package_id != "drama_studio"` 改为 `not (c and c.creation_fence)`。
- 删除 `_USER_STATE_PACKAGES` 常量。

### `PackageRuntime`（runtime.py）
- `__init__` 增 `extensions: ExtensionRegistry | None = None` → 同上默认策略。
- `save_asset`：`_ASSET_SAVE_PACKAGES` 检查改为契约 `asset_save`；删 `_ASSET_SAVE_PACKAGES`。
- `write_export`：
  - 保留前置校验（`plan` 非 dict 或无 `package_run_id` → 400）。
  - 取 `contract = self._extensions.for_package(execution.package_id)`，`kind = plan.get("kind")`。
  - 若 `contract is None or kind not in contract.export_kinds` → 原 `ApiError(400, "INVALID_EXPORT_PLAN", "未支持的场景包导出计划")`。
  - 若 `kind` 有实现方法（`_compose_episode` / `_extract_video_keyframes` / `_split_storyboard_panels` / `_concat_segment_clips` / `_compose_story_video`）→ 调对应方法。
  - 其余为 `story-timeline` 内联 zip 分支（保留原逻辑）。
  - 方法分派表是 kind→方法的映射（不是包名单）。
- `read_export`：按 `export_video_filename` / `export_strict_video` 重写分支（见契约表）。
- 两处硬编码 URL `f"/api/v1/self/packages/story_video/runs/..."` 改为 `execution.package_id` 插值（生成 URL 不变）。

### `CreationFence`（creation_fence.py）
- 删除 `PACKAGE = "drama_studio"`；`CreationFence` 增 `package_id: str = ""`（slots dataclass，放在默认字段区），`commit` 里 `create_private_ledger(self.package_id, ...)`，空则抛 `ValueError`（防御，不兜底业务名）。
- `operator_episode.py:476` 构造处传 `package_id=PACKAGE`（`operator_episode.py` 属业务侧，保留自己的 `PACKAGE` 常量）。

### 注入（`backend/runtime/build.py`）
- `build_services` 里构造一次 `extensions = get_default_extension_registry()`，同时传给 `PackageRuntime(..., extensions=extensions)` 与 `CodePackageService(..., extensions=extensions)`（同一个实例）。

## 四、验收

1. `service.py`、`runtime.py`、`creation_fence.py` 中（**精确相等**口径，不做子串匹配；动作标签 `"create_story_video"` 与方法名 `_compose_story_video` 不属于业务包名单，不在本 PR 清理范围）：
   - 不含精确等于 `"drama_studio"` / `"drama_episode"` / `"story_video"` 的字符串常量（`ast.Constant` 的 `value in {三个 id}`）；
   - 不含 `ast.Name.id` 或 `ast.Attribute.attr` 精确等于上述三个包名的标识符/属性名；
   - 用 AST 断言（按用户规则：不整文件子串当断言）。
2. 行为等价测试：
   - `_USER_STATE_PACKAGES` / `_ASSET_SAVE_PACKAGES` 各包 id 的判定前后一致（含 `drama_episode` 有 user_state/asset_save/export、无 creation_fence/presentation_repair）。
   - `write_export` 各 kind × 包组合的分派与不支持时报 `INVALID_EXPORT_PLAN`；`read_export` 三种分支（drama 严格、story 优先 mp4 回退 zip、无契约走 zip）。
   - `presentation_repair` 行为与原块逐字段一致（seriesFields 补齐、assemble_episode inputFields 补 auto_subtitles 等）。
   - `CreationFence.commit` 用构造传入的 package_id 写 ledger（传任意测试包 id 可验证，不再写死）。
3. 目录发现测试：
   - 临时目录放两个自定义契约模块 + 一个 helper 模块（无 `CONTRACTS`），验证只注册有 `CONTRACTS` 的契约、排序稳定、重复 `package_ids` 冲突抛 `ValueError`。
   - 默认目录扫描返回 drama 2 条 + story 1 条，共覆盖 `{"drama_studio","drama_episode","story_video"}`。
   - 热更新隔离测试：临时目录构造快照 `backend/` 最小副本（复制需要的包 `__init__` 与被测模块链），用 `GenerationFinder` + `sys.meta_path` 在 `_zane_gen_*` 命名空间加载扩展包，调用其 `discover_extensions()`，确认在 generation 前缀下能发现契约（证明不触发 `HOT_UPDATE_DYNAMIC_IMPORT` 且相对导入走前缀）。测试结束清理 `sys.meta_path` 与 `sys.modules` 中的前缀。
4. 变异验证（必须全被抓）：
   - `for_package` 不查表恒返回 None → 契约行为测试变红；
   - discovery 把 `drama.py` 排除/不扫描目录 → 默认注册表测试变红；
   - `write_export` 不查 `contract.export_kinds`（改回恒通过）→ 非声明包报错测试变红；
   - `service` user_state 不查契约改回 `False` → 私有存储测试变红；
   - `creation_fence` 忽略 `package_id` 写固定值 → 测试变红。
   每次恢复字节并核对 SHA256。
5. 门禁：`bun run test:python` 与 `bun run ci:local` 实跑并报告退出码与数量；版本 bump 0.15.21（若 main 已前进则下一个未占用版本）；不改契约 pin 1.7.31，无新 migration。
