# 场景包审查工作台宿主契约

本文说明 `CodeScenePackageService` 为包作者与适配器提供的稳定边界。实现以 `package.json` 的 `zaneScenePackage` manifest 为基础，管理端生效配置可以覆盖 `presentation`、输入和执行器。

## Manifest

最小形态：

```json
{
  "zaneScenePackage": {
    "title": "评论审查",
    "version": "1.0.0",
    "entry": "index.mjs",
    "executor": { "sceneId": "published-scene-id", "versionId": "published-version-id" },
    "inputs": [{ "key": "action", "type": "text" }],
    "presentation": {
      "layout": "workspace",
      "workspace": {
        "reviewWorkbench": {
          "stateKey": "review-state",
          "private": true,
          "listPath": "queue",
          "itemFields": { "id": "id", "title": "title", "status": "status", "body": "body", "candidates": "candidates" },
          "task": {
            "path": "task",
            "statusField": "status",
            "fields": ["lastRun"],
            "lifecycle": { "actionId": "task.tick", "intervalMs": 60000, "maxRounds": 100 }
          },
          "rules": { "path": "rules", "inputKey": "rules", "valueField": "text" },
          "actions": [
            { "id": "review.approve", "label": "通过", "runAction": "review", "fixed": { "action": "approve" }, "fields": [{ "key": "item_id", "source": "item", "from": "id" }] },
            { "id": "review.reject", "label": "拒绝", "runAction": "review", "fixed": { "action": "reject" }, "fields": [{ "key": "item_id", "source": "item", "from": "id" }, { "key": "note", "source": "user", "type": "textarea", "required": true, "maxLength": 500 }] },
            { "id": "rules.save", "label": "保存规则", "runAction": "review", "fixed": { "action": "rules" }, "fields": [{ "key": "rules", "source": "user", "type": "textarea", "required": true }] },
            { "id": "task.start", "label": "启动", "runAction": "review", "fixed": { "action": "start" } },
            { "id": "task.pause", "label": "暂停", "runAction": "review", "fixed": { "action": "pause" } }
          ]
        }
      }
    }
  }
}
```

`executor`（或配置中的 `executors`）固定实际模型场景与发布版本。`reviewWorkbench` 是声明式视图/动作映射，不含可执行脚本。支持的动作 ID 是 `review.approve`, `review.reject`, `review.skip`, `review.edit`, `rules.save`, `task.start`, `task.pause`, `task.once`, `feedback.import`, `feedback.evaluate`；字段来源只可为 `item` 或 `user`。`feedback.*` 与审查动作一样走通用 `startForUser` 映射路径，不改变生命周期；`runAction` 仍只能指向包 manifest 声明且通过 `executionPolicy.actions`（本地包需在 `LOCAL_PACKAGE_ACTIONS` 内）的动作，不能授予任意 store 写入或命令。宿主只将映射后的、输入声明中存在的字段交给包。客户端提交的额外字段被拒绝。

## 包入口与 framework

入口为 `export default function create(framework) { return { run(input), task?: { tick(context), dispose(context) } } }`。`run` 接收 `{ inputs, action, runId, signal, log }`。任务 hook `tick` 接收 `{ action: "task.tick", inputs, runId, signal, log }`。运行代码以 `framework.store.get(key)` / `framework.store.set(key, value, { expectedRevision })` 读写状态。

`framework.env` 的 `projectDirectory`, `workbenchBaseUrl`, `packageId`, `packageRunId`, `ownerUserId`, `ownerScope` 为宿主值；`ownerScope` 是从认证用户 ID 派生的不可逆稳定隔离标识，不能从请求或包输入指定。`framework.scenes.run({ scene: key, inputs })` 只能选择已声明的 executor key，并经现有宿主场景提交和计费流程。不要把密钥或凭据放入包状态或日志。

## 存储隔离与旧数据

`reviewWorkbench.private: true` 时 `framework.store` 和用户 state endpoint 均按 owner scope 分区；写入 ID 形如 `packageId/ownerScope/key`。false 或省略时使用旧全局 ID `packageId/key`，因此兼容既有全局包状态。私有包的用户 state 读取只匹配对应 owner scope，不会回退读取历史全局文档。管理端的生效 presentation 覆盖也决定隔离；错误配置下宿主拒绝管理生命周期操作。

## 周期任务

只有同时具备 `task.tick` hook 与有效的 `task.lifecycle` 声明时，工作台才允许启停。`intervalMs` 范围为 1000 到 900000 毫秒，`maxRounds` 可省略或为 1 到 1000。任务启动为显式动作；新进程不自动恢复。宿主内任务键为 owner scope 与 package ID，已有任务不会重复启动；暂停 abort 在途 hook 并清 timer，重启会等上一轮 settle 后再继续。每轮重新验证凭证与 package 授权并走包运行预扣/结算。授权、hook 或取消失败时任务停止并退还该轮预扣。服务 dispose 会停止和等待任务；未知 hook lifecycle 不开放按钮。

## 无执行器的本地动作

无 executor 只允许 manifest 明确 opt-in：

```json
"executionPolicy": { "mode": "local", "actions": ["bootstrap", "import", "rules", "review", "task.tick"] }
```

当前允许的 action 名称严格为 `bootstrap`, `import`, `rules`, `review`, `task.tick`。这个 opt-in 只允许本地包动作被加载/运行；`framework.scenes.run` 始终要求固定已声明 executor，缺少时以 `PACKAGE_LOCAL_MODEL_ACTION_DENIED` 拒绝。普通旧包继续要求 executor。task tick 如需触发模型调用，仍必须通过 `framework.scenes.run`。

## 当前适配器接入

对 Rust core 或其他适配器，提供等价的隔离 store (`get/set` 带 expected revision)、认证 identity（包括可复核/撤销的会话身份）、executor allowlist 和受限 task hooks。直接调用既有包 `run` 可完成一次 bootstrap/import/rules/review 操作；不要直接从 UI 调任意文件或 scene API。宿主侧动作请求建议带 `actionId`, 可选 `itemKey`, 声明字段 `values`, `expectedRevision`, 可选 UUID `packageRunId`；revision 在实际 store commit 时必须再次校验。周期启停只交给宿主生命周期控制器。

## 默认与限制

- 未声明私有时按全局旧 store 读取；改成 private 会隔离新访问，历史全局值不会自动迁移。
- 生命周期默认暂停，不做启动时恢复。
- `task.start`/`task.pause` 必须存在有效 lifecycle 声明并经登录身份与 package 授权；不支持任意定时任务。
- 宿主把审查内容作为纯文本渲染；链接仅接受 http(s) 或相对路径。
- 权限变更在每轮边界生效；进行中的外部场景任务取消取决于 hook 是否传递并遵守 AbortSignal，宿主阻止取消后的结果写回。
- 本契约说明当前实现行为，不代表任意 adapter 已通过本机集成验证。

