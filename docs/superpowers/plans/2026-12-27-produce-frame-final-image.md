# produce_frame 保存最终裁切输出而非原图（B 级）

## 背景与问题

`produce_frame` 调 `runImageScene` 后取 `res.media[0]`（`scene-packages/story_video/lib/actions/frames.mjs:133`）。`extractMedia` 按子场景 `outputs` 顺序收集所有 `image_list` 并去重，`image_generation` 的 `gpt_edit` / `result` 原图排在 `crop916` / `final_result` 之前，因此包内 `frame.image` 保存的是裁切前原图。local 兜底原图是 768×1376，不会经 crop916 变成 941×1672（线上实测 f11/f23 local 帧入包 768×1376，GPT 帧原图已是 941×1672）。

## 范围与做法

- 只改 `produce_frame` 的取图：在 `res.outputs` 中筛选 `stepId === "final_result"` 且 `key === "images"` 的 `image_list`，取其中的第一张；若子场景没有 `final_result` 输出（自定义绑定的其它生图场景或旧 mock），回退原有 `res.media[0]`，保持兼容。
- `image_generation` 的 `final_result` 本身实现 `skip_crop` 语义（有 `crop916` 图则取裁切图，无则取 `result` 原图），`story_video` 不自行拼 `skip_crop` 参数，也不改动生图场景配置。
- 不改 `select_frame_take` 与既有 takes 账本结构；既有 `take-*` 继续可选中。
- 根 `package.json` 在合并候选提交升版。

## 验证方式

- 红测先行：mock `scenes.run` 返回同时含 `gpt_edit` / `result` 原图、`crop916` 裁切图与 `final_result` 图的 `outputs`（带 `stepId`），断言 `produce_frame` 返回与落账的 `frame.image` / `takes` 均为 `final_result` 图；并覆盖 `skip_crop` 语义（`final_result` 只给原图时取原图、不强行裁）、无 `final_result` 时回退 `media[0]`、既有 take 通过 `select_frame_take` 正常切换。
- 定向跑 `scene-packages/story_video` 全部测试 + 新增测试，做变异验证（改回 `res.media[0]`、忽略 `stepId` 过滤必须被测试抓住）。
- 合并候选提交跑 `bun run ci:local`（`ZANE_PYTHON` 指向仓库既有 venv）。
- 合并部署后用真实 local / gpt 路径做只读或小样本验证，回传 run id 与 PNG 实测尺寸。

## 风险

- 非 `image_generation` 的自定义 `image` 执行器：通过无 `final_result` 回退 `media[0]` 兜底，行为不变。
- 既有已生成的旧 take 仍是历史原图，不追溯重裁，避免改动用户已定版图。
