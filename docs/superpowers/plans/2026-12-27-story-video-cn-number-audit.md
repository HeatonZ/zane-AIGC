# narrativeAudit 两条 warn 兼容中文数字与常见器物（B 级）

## 背景与问题

`scene-packages/story_video/lib/narrative.mjs` 的 `HOOK_SIGNAL_REGEX` 单位表不含「工钱」，「两千工钱」不计入数字钩子信号，触发 `WEAK_HOOK`；`CONCRETE_DETAIL_REGEX` 只认阿拉伯数字、少量金额/时间单位和单据类名词，中文数字数量（如「一枚」「十二只」）及日常器物（木箱、铜钉、白布等）不命中，触发 `LOW_CONCRETE_DETAIL`。中老年口播稿因此稳定误报两条 warn（扣 20 分）。

## 范围与做法

- 只改 `HOOK_SIGNAL_REGEX` 与 `CONCRETE_DETAIL_REGEX` 两处正则：
  - `HOOK_SIGNAL_REGEX`：数字字符类保留中文数字/阿拉伯数字组合（已含一/二/两/…/十/百/千/万），单位表增加「工钱」（其余如「两千块」「两千块钱」已由「块」覆盖，纳入测试固化）。
  - `CONCRETE_DETAIL_REGEX`：新增「中文/阿拉伯数字 + 常见量词/金额单位（枚、只、条、块、元、张、把、碗、箱、件等）」分支，并补充常见日常器物/生产工具名词词表；原有分支全部保留。
- 不改任何其它正则、判据、严重度、扣分或 `fullText.length >= 60` 检查门槛，不动剧情逻辑 review 与 strict 门禁结构。
- 根 `package.json` 在合并候选提交升版。

## 验证方式

- 红测先行：真实 30 句《锔钉老碗·滚水》稿（带实际 `hook_line`/`twist_or_insight`/`takeaway`/`payoff_line`）断言 `issues` 不含 `WEAK_HOOK` 与 `LOW_CONCRETE_DETAIL`，且 `passed`/`grade` 不差于基线；另断言「两千工钱」「两千块钱」「两千块」「十二只」「一枚」等单独可命中。
- 反例：Hermes 给的 A/B/C 三条空泛句（含 ≥60 字纯空泛整稿形态，因既有 `fullText.length >= 60` 门槛短句不会评估 `LOW_CONCRETE_DETAIL`）断言两条 warn 仍命中。
- 跑 `story_video` 全部测试与变异验证，合并候选提交跑 `bun run ci:local`。
- 部署后输出正例与反例的真实 audit `code` 列表回执。

## 风险

- 器物词表或量词过宽会把空泛稿误判为有锚点：通过反例测试与变异测试约束，不收录抽象情绪词、单字「头/声/事」等易误命中的词。
