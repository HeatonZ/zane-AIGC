# ProtectBox Crop Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 默认 strict 契约继续拒绝会裁掉主体的窗口；新增显式 opt-in 的 subject_first，使 crop916 在目标比例可行时按该比例尽可能大地裁，不可行时完整包含主体并输出最接近目标比例的真实画面。

**Architecture:** core.code → ImageProcessHost.execute → parse_image_crop_plan → _process_one → _crop_box。strict 保留原中心偏好、显式 anchor 严格校验与 LANCZOS 归一；subject_first 在整数像素边界上求完整包含 protectBox 的最优裁切窗口，anchor 仅作位置偏好，裁切后不缩放。场景侧只提交本地候选，不改生产草稿或发布版本。

**Tech Stack:** Python unittest / Pillow / Bun，纯 CPU 合成媒体。

**Spec:** 用户本次修复要求；历史只读证据见 ../../archive/2026-12-15-image-generation-failures.md。

## Global Constraints

- 仅 HeatonZ/zane-AIGC；独立 worktree fix-image-gen-crop-window-protectbox-subject。
- 禁止合并、部署、重启、生产写操作、真实模型/GPU；Draft 不 bump。
- 默认（省略 strategy 或 strict）严格契约不变：显式 anchor 或确实不可容纳时仍 IMAGE_CROP_SUBJECT_CLIPPED。
- subject_first 不移除保护、不缩主体、不拉伸、不补边；输出实际像素尺寸，媒体项记录真实 width/height。
- 比例命中仍原样归档；闭合计划只新增 strategy 字段，不接受内部状态字段或路径权限。

## Root Cause Evidence

strict 的 _crop_box 只计算 anchor 窗口，再检查 protectBox，没有求可行偏移。1211×1299 → 941×1672 的窗口宽 731，中心 left=240；主体 x=.78,width=.18，即 [944.58,1162.56]，窗口可移到 left=432 而仍在原图内，但旧实现拒绝。

历史七例 1672×941 → 941×1672，protectBox={x:.275,y:.16,width:.415,height:.45}。主体连续边界 x=[459.8,1153.68]，整数像素完整包含至少需 [459,1154]（宽 695）；目标 941:1672 的最大窗口宽约 530 px，strict 无解。subject_first 不把目标尺寸当硬约束：高度用满 941 px、宽度取 695 px，裁出 695×941，裁框 x=[459,1154]，主体像素完整保留，比例约 0.7386（目标约 0.5628）。

## Review Focus

- 几何排序：先最小化 |w/h − target|（整数交叉乘法精确比较 diff/h），再在同等误差下最大化面积；目标比例可达时选择其最大整数倍，不拿全图冒充最大裁切。
- 整数边界：protectBox 的归一化小数用 Decimal 还原再 floor/ceil；subject_first 不使用 strict 的 0.5 px 容差，避免把主体边缘裁掉。
- anchor：strict 显式指定时保持严格失败；subject_first 将 anchor 位置夹到合法区间，样例中心 anchor 在唯一可行位置下不生效。
- 输出链：media item 的 width/height 来自实际输出文件；前端没有 9:16 宽高硬编码，原图查看按原始字节 naturalWidth/naturalHeight 显示；素材保存复制真实字节，不写目标尺寸。
- 场景：examples/scenes/image-generation.json 仅为本地候选，不写生产草稿、不发布。

## Task 1: 修复默认裁切几何

**Files:** backend/engine/providers/image_process.py；scripts/test_backend_image_process.py；src/lib/contracts/capabilities.ts。

**Interfaces:** parse_image_crop_plan 返回内部 anchorExplicit 标记；_crop_box(width,height,plan) 签名与返回整数矩形不变。

- [x] 增加默认偏移红测、显式 anchor 严格回归、历史不可行合成案例与真实输出尺寸/主体像素检查。
- [x] 运行 scripts/test_backend_image_process.py：修复前 19 项中 4 项按预期因 IMAGE_CROP_SUBJECT_CLIPPED 失败；其余显式严格/不可行用例通过。
- [x] 计算各轴 offset 的合法区间：ceil(subjectEnd-cropSize-.5) ≤ offset ≤ floor(subjectStart+.5)，与 [0,sourceSize-cropSize] 相交；无解保留错误，显式 anchor 不变。
- [x] 更新能力说明，明确默认可移动、显式严格及不可行需调整生成画幅。
- [x] 修复后：scripts.test_backend_image_process 19/19；相关 image/default/provider 测试 44/44；随机 10,000 组几何检查无“可行却拒绝”（5623 成功、4352 严格失败，其余比例命中跳过）。
- [x] Bun 135 pass / 0 fail；typecheck、lint（exit 0，既有 2 warning）、worktree:check、docs:ai:check、docs:structure:check、ai:doctor（201 ops/156 paths/103 tools，未生成）均通过。
- [ ] Python 全套：421 项中 45 个失败/错误全部位于 test_backend_tela_serve，原 main 同用例复现 TELA_SERVE_BUSY，为生产常驻 Tela 锁占用的本机基线，与本次无关；未触碰/重启生产服务。
- [ ] 提交并按仓库规则创建 Draft PR；保持 Draft、不 bump、不合并部署。报告未触碰生产与仍需授权项。

## Task 2: 显式 opt-in 主体优先策略

**Files:** backend/engine/providers/image_process.py；scripts/test_backend_image_process.py；src/lib/contracts/capabilities.ts；src/types.ts；examples/scenes/image-generation.json。

**Interfaces:** plan 新增 `strategy`（默认 `strict`，opt-in `subject_first`）；subject_first 不把结果重采样到 targetWidth/targetHeight，输出媒体项附真实 width/height。

- [x] 先加红测：真实失败样本 1672×941、941×1672、protectBox={.275,.16,.415,.45} 与显式中心 anchor；旧实现因未知 strategy 字段/IMAGE_CROP_SUBJECT_CLIPPED 失败。
- [x] 实现 subject_first：目标比例可达时取最大整数倍；不可达时按精确比例误差最小化、面积最大化选窗；protectBox 以 Decimal 整数边界完整包含；anchor 位置夹到合法区间。
- [x] 默认路径保持不变：省略 strategy 或显式 strict 仍按旧规则校验；比例命中原字节归档；strict 仍 LANCZOS 缩放。
- [x] 真实输出尺寸与 metadata：合成 1672×941 主体样本裁出 695×941，主体左右/上边界像素仍在；媒体项 width/height 与实际文件一致。
- [x] 追踪前端：src 内无 9:16、941、1672 硬编码；MediaLightbox 从原始字节 naturalWidth/naturalHeight 读取尺寸；素材保存复制原字节，不写宽高元数据。
- [x] 场景候选：examples/scenes/image-generation.json 的 crop916 加 strategy=subject_first，输出引用改为裁切结果；该变更只在仓库本地候选，未写生产草稿/发布版本。
- [x] 专项测试：scripts.test_backend_image_process 24/24；200 组随机小尺寸暴力搜索与实现的最优窗口一致。
- [ ] 完整本地校验：bun run test:python / ci:local / docs checks，记录与 main 相同的无关基线失败。
- [ ] 提交并推送到 PR #126 同一 Draft 分支，改写 PR 描述；不 bump、不合并、不部署、不重启、不写生产。

## 交付说明

生产版本仍按 strict 运行：实查 crop916 目标 941×1672、显式 anchor=0.5、protectBox={.275,.16,.415,.45}；1672×941 输入在旧契约下仍会失败。仓库候选已让该步骤 opt-in subject_first，合成同尺寸样本裁出 695×941（窗口 x=459..1154、y=0..941），主体完整保留；这不是对历史运行的追溯修复，也不会在线上生效，直到有人授权把候选同步到场景草稿并发布新版本。
