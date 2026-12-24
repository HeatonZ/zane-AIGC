# 热更新来源校验支持 origin/main 向前更新计划

## 背景与目标
修复 `RuntimeHost._check_provenance()` 仅对照启动期静态 `self.deploy_main_sha` 做祖先校验导致无法不重启向前热更新到新 `main` 提交的问题。

## 修改范围
1. `backend/hotupdate/host.py`：在 `_check_provenance()` 中优先解析 `source_root` 的 `refs/remotes/origin/main` 作为权威主干目标（无远端 ref 的隔离测试环境仍回退至 `self.deploy_main_sha`），既守住「仅允许部署已合入 `origin/main` 的干净归档」门禁，又允许向前热更新至新 `origin/main` 提交。
2. `scripts/test_backend_hotupdate_host.py`：补充测试验证带 `refs/remotes/origin/main` 时允许向前热更新至更新的 `origin/main` 提交，并继续拒绝未合入 `origin/main` 的分支提交。
3. `package.json`：产品版本升至 `0.11.25`。

## 验证方式
- `test_backend_hotupdate_host.py`
- `bun run ci:local`

## 风险
- 仍需先将本次修改重启载入生产宿主一次；之后新合入 `origin/main` 的提交可直接走 `prepare -> validate -> apply` 免重启向前热更新。
