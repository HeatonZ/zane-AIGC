# 2026-12-14 工作台原生 assetId 参考图支持计划

## 范围

改造普通已认证运行提交入口（`submit_own_run` / `submit_own_scene` 及对应管理端入口），使 `inputValues` 中声明为图片字段的值可以直接携带 `{assetId, assetVersion}`。提交服务在写运行记录前，以提交用户的 `Principal` 权限读取素材服务的指定版本，校验为图片并读取真实字节，原子落入本次 run 的 `outputs/media`，然后把该字段改写为当前 run 可解析的 `media_collection` URL locator。

不做：不改生产数据/配置，不发版/重启，不修改场景、稿件、成片，不提交故事25 S01，不进入批量生成/装配/封面/归档/发布。

## 做法

1. `AssetService` 新增按 `Principal` 权限读取指定版本图片字节的内部方法；沿用现有素材版本/权限/二进制定位规则，严格使用传入版本号，并核对 SHA256、图片 MIME/字节签名、大小上限。
2. 新增运行提交材料化模块：只遍历发布快照声明为 `image`/`image_list` 的字段，以及既有图片输入键；识别并校验 `{assetId, assetVersion}`，拒绝残缺/非法引用；旧 path/url locator 与非媒体字段原样保留。
3. `RunService.submit_run` 接收可选 `asset_service` 与 `principal`，在 `_store.submit_run` 前完成材料化；任何错误都在运行记录创建前失败，若已写入媒体文件则回滚本次新建文件。重复 runId 仍由原存储层给出 409，且不重复改写材料。
4. 路由层把当前认证主体传给服务；装配层注入既有 `AssetService`。

## 验证

- 新增隔离 Python unittest：用内存 store、内存素材仓和临时 data_dir 跑提交。
- 关键断言调用真实 `HttpRequestProvider._multipart_files`，确认 provider 实际拿到的 multipart 字节 SHA256 与指定 assetId+version 一致。
- 覆盖：缺失版本、无权限、非图片素材、不可读字节、旧 path/url locator、text-only、重复提交/重试不污染 run。
- 运行 `bun run test:python`（`ZANE_PYTHON` 指向项目现有解释器）与必要的 Python 快检。

## 风险与限制

- 只在本地源码与隔离测试验证，不调用真实 provider、不改运行中的服务。
- 旧 path/url locator 的既有安全约束不变；本改动不扩大跨用户素材读取权限。
- 上线需要合入 main、升版、按项目发布流程 reload/部署；本任务不执行。
