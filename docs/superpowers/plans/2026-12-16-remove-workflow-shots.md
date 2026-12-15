# 只删除工作流 shots

## 范围

将视频提示词快照 v15（8 步）/v16（7 步）纯函数迁移至 v17（6 步）。只删除工作流多镜头分支与 shots 输入，保留 H3 正文官方 `[Shot N]` 分镜标记、现有单请求单文本输出与非分镜校验。版本升至 0.2.23。不写生产、不发布、不调用真实模型、不合并 PR。

## 实施

1. 补充 v16→v17、v15→v17、幂等和篡改拒绝测试；保留脱敏 v16 测试基线。
2. 先执行既有 normalized 删除/重绑，再执行限定 shots 删除；参数脚本精确替换且拒绝漂移，强校验最终形态及悬空引用。
3. rollout 按步骤身份检查两阶段白名单及所有其他 leaf 不变，返回基于迁移前位置的 changedPaths。
4. 更新公开样例、Python 隔离执行测试、使用指南与版本。
5. 全局扫描运行依赖，执行局部测试、指定 Python 的 ci:local；只读 GET revision 1959 草稿在内存 dry-run，复查 revision 未变化。
6. 提交、推送并创建 main 的开放 PR，记录证据；不合并。

## 风险与裁决

`select_video_output` 的代码还引用 `inputs.storyboard`；必须同步精确删除该聚合项，否则序列化残留且读取已删除端口。白名单仅允许这一精确代码替换，不允许任意 select 代码变化。参数步骤的 shots 端口也必须删除以免悬空引用。

H3 系统正文除指定 storyboard 专属段落及紧接的 cuts 段落外逐字保留，包括既有 `For T2VA or storyboard with no references` 字样（不是参数代码标识符）。

## 验证

Bun 两个脚本测试、Python 真执行器/受限 worker + fixture provider 测试、`ZANE_PYTHON=F:/project/zane/venvs/dev/Scripts/python.exe bun run ci:local`。生产只允许 GET，不保存私有草稿，不输出凭据。
