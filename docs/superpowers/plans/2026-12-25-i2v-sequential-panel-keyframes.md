# 2026-12-25 I2V 逐镜原生串行起帧（`panel_keyframes`）

## 背景与问题
在 `S03`（`first_frame_refs` / `per_panel`）实测中，镜 2 切镜 3 出现明显出戏，根因集中在分镜层而非视频模型：
1. L 型多格分镜把各格画成「高潮结果态拼图」，镜 3 在 0.00s 就已经满屏暖金爆炸 + 长老张嘴破防，跳过「触石 → 起光」过渡。
2. 镜 2 骨龄石是光面黑石，镜 3 却突然冒出 5 个凹槽，且手势从全掌贴面变成食指点底孔，道具几何与轴线断裂。
3. 全局 `style` 中的「紫白雷光爆点」污染了平静的镜 2，导致镜 2 尾段出现紫白闪电后硬切暖金色。
4. L 型拼图左格偏竖幅，居中裁切成 16:9 会切掉起帧头顶。

## 范围与设计
保留现有 `Ref2VA` 多格分镜路线（`storyboard_mode: "auto" | "sheet" | "single_frame"`）不变，新增专为 `first_frame_refs` 服务的 **`storyboard_mode: "panel_keyframes"`** 逐镜原生 16:9 串行起帧模式：

1. **`format_standards.mjs`**：导出 `isCalmNonBurstShot(shotText)` 与 `sanitizeStyleForNonBurstShot(style, shotText)`，在平静/未激活镜头中剔除全局 `style` 里的雷光/闪电/爆点词。
2. **`storyboard.mjs`**：支持 `storyboard_mode: "panel_keyframes"`：
   - 逐镜原生比例生成（不裁拼图），注入 **I2V 0.00s 起始帧原则**（禁画提前爆炸/高潮终态）。
   - 第 `N>1` 镜自动把第 `N-1` 镜已保存起帧图放在 `images[0]` 作为首参考，注入 **跨镜视觉连续性硬锁**（锁定天色、色温、服装、道具完整几何结构与空间方位）。
   - 保存为 `panel_keyframes` 与 `panel_keyframes_source: "sequential_keyframes"`，**保留原有 `storyboard_image`** 不破坏 `Ref2VA`。
3. **`produce.mjs`**：
   - `first_panel` 与 `per_panel` 直接识别并复用 `panel_keyframes_source === "sequential_keyframes"` 的原生起帧（不重新拆旧拼图）。
   - `per_panel` 单镜渲染时按 `pText` 对 `style` 做非爆发态净化，并给平静镜头追加 `【本镜状态克制锁】`。
4. **`backend/domains/packages/runtime.py`**：`_crop_and_fit_canvas` 在竖幅裁横幅时改为偏上取景（`0.22`），避免旧拼图裁格切掉人像头顶。
5. **升版与契约**：`package.json` `0.15.3 → 0.15.4`，`scene-packages/drama_studio/package.json` `3.5.1 → 3.6.0`（`storyboard_mode` 增加 `panel_keyframes`）。

## 验证计划
- 单测：`bun test scene-packages/drama_studio/test/`（新增串行引用链、风格词净化、直用 `sequential_keyframes` 不拆拼图回归）。
- 后端单测：`_crop_and_fit_canvas` 竖裁横偏上取景回归。
- 全量门禁：`bun run ci:local` 与 `bun run check`。
- 独立评审通过后合并并确认线上工作台升至 `drama_studio 3.6.0`。
- 实测：为 `穿书恶毒女配推文片 #1` `s03` 生成 3 张原生 16:9 串行起帧，先人工 `read_file` 审完 3 张首帧连贯性，再重跑 `first_frame_refs` / `per_panel` / `mp: 2` 并逐帧与听音对照验收镜 2 → 镜 3 切镜。

## 风险与回退
- 风险：上游生图模型仍可能忽略文字中的孔洞数量约束，因此实测阶段必须在生成视频前先用 `read_file` 审核 3 张首帧图。
- 回退：所有改动隔离在新增枚举值 `panel_keyframes` 与 `first_frame_refs` 路径内，不影响默认 `Ref2VA` 路线与现有分镜图。
