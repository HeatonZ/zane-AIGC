# 场景包核心重构：无导航独立项目 + 1 CDK = 1 服务

## 目标与范围

重做用户端场景包核心（`UserPortal` 与 4 套场景包视图）以及卡密授权契约，彻底去除「全部服务」目录与顶栏导航，使每个场景包都作为完整、独立的应用项目运行，并强制每一张 CDK 严格对应一个服务（场景包）。

## 做法

1. **后端：强制 1 CDK = 1 服务**
   - `backend/domains/credits/models.py`：`CreateRedeemBatchRequest.packageId` 改为必填非空字符串（读模型保持 `str | None` 以兼容历史库记录反序列化）。
   - `backend/domains/credits/service.py` & `backend/runtime/build.py`：在创建卡密批次时校验 `packageId` 必填且指向已加载且启用的场景包（可选注入校验器，避免破坏无包容器的单测）。
   - `backend/domains/auth/service.py` & `backend/runtime/build.py`：移除通用未绑定卡密的 `default_package_ids` 回退；`cdk_inspect` 与 `cdk_login` 对未绑定 `package_id` 的卡密返回 `409 REDEEM_CODE_UNBOUND`；新开账号与老卡复登均仅授权该卡密绑定的唯一 `package_id`。
2. **管理端发码页（`src/features/CreditManagement.tsx`）**
   - 移除「不绑定（登录后自己挑）」选项，改为必选绑定服务；加载到可用服务时默认选中第一项，未选服务时禁用生成按钮。
3. **前端场景包核心重构（`src/features/UserPortal.tsx`、`src/Application.tsx` 与 4 套场景包壳）**
   - 移除 `zclient-topbar` 全局顶部导航栏（`服务` / `作品` 切页与品牌顶栏）。
   - 移除「全部服务」目录页、`作品` 独立汇总页与各场景包内的 `← 全部服务` 返回按钮（不再向 `ServiceWorkspace`、`MultiTurnWorkspace`、`ServicePage`、`PackageReviewWorkbench` 传入 `onBack`；`PackageReviewWorkbench` 的 `onBack` 改为可选）。
   - 登录后直接按 `entryPackageId` → `#service=` → `user.packageIds[0]` → 唯一授权包直达目标场景包，作为满屏独立项目呈现；若账号无有效绑定服务则展示明确提示与退出入口。
   - 在各场景包自身头部（或右上角紧凑胶囊）内嵌轻量积分/账户弹窗入口（显示余额、积分记录、退出登录及管理端返回入口），不引入独立导航栏；提交与回执核对均停留在当前场景包内展示结果。
4. **文档、契约与测试**
   - 更新 `docs/guides/public-user-deployment.md` 并运行 `bun run docs:ai` 同步 AI 契约文档。
   - 更新 `scripts/test_backend_public_cdk_entry.py`、`scripts/test_backend_m6d_contract_parity.py` 与前端单测，覆盖必填 `packageId`、未绑定 CDK 拒绝、单包直达与无导航/无返回全部服务行为。
   - 升级 `package.json` 版本号至 `0.3.9`。

## 验证

- `bun run ci:local`（`typecheck | lint | docs:ai:check | docs:structure:check | test:python` + Bun 单测）
- `bun run build` 验证前端构建无误

## 风险

- 生产库中若存在此前未绑定 `packageId` 的旧卡密，在本次上线后将无法用于 CDK 登录（返回 `REDEEM_CODE_UNBOUND`），需由管理员重新发放绑定具体服务的卡密；历史批次列表与明细查询不受影响。
