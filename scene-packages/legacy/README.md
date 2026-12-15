# scene-packages/legacy

这里的三个代码场景包（`ai_image`、`drama_episode`、`story_video`）按原样归档保存，随仓库版本管理。

它们写于旧版场景包框架，入口使用了当前受限 Bun Worker 未提供的接口：

- `framework.scenes.wait` / `framework.scenes.outputs`
- `framework.env.projectDirectory`

当前 `CodePackageService` 只扫描 `scene-packages/` 的直接子目录，因此放在 `legacy/` 下不会被自动发现或对用户启用。适配当前框架（或改写入库的包契约）后再移动到 `scene-packages/` 根目录即可启用。

说明：
- `story_video/package-v2.json` 是历史 v2 清单，`entry` 仍指向 `index.mjs`，加载器不会读取该文件，原样保留。
- 原目录中还有本机探测脚本与样例文件，因含本机路径未纳入公开仓库。
