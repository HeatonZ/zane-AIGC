# scene-packages/legacy

旧版场景包框架的归档说明。

三个代码场景包（`ai_image`、`drama_episode`、`story_video`）已按当前 Python/Bun 架构改写并迁到 `scene-packages/` 根目录，可被 `CodePackageService` 默认发现：

- 入口通过宿主桥接调用现有发布场景运行链（`SceneService`/`RunService`/`AssetService`）；
- 不再使用旧框架的 `scenes.wait` / `scenes.outputs` / `env.projectDirectory`；
- 不访问任意主机文件，不启动任意进程；导出走受控压缩包下载。

本目录只保留未被当前加载器读取的历史 v2 材料：

- `story_video/package-v2.json`：历史 v2 清单，`entry` 仍指向 `index.mjs`，原样保留。
- `story_video/index-v2.mjs`：对应的历史入口文件。

原目录中的本机探测脚本与样例文件因含本机路径未纳入公开仓库。
