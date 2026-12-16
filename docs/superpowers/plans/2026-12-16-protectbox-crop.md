# ProtectBox Crop Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修复默认裁切误拒绝可容纳主体；不可行和显式 anchor 的严格行为保持失败。

**Architecture:** core.code → ImageProcessHost.execute → parse_image_crop_plan → _process_one → _crop_box。保留默认中心偏好，只有未显式指定 anchor 才以主体约束求最接近中心的合法整数偏移；尺寸、比例、保护容差不变。

**Tech Stack:** Python unittest / Pillow / Bun，纯 CPU 合成媒体。

**Spec:** 用户本次修复要求；历史只读证据见 ../../archive/2026-12-15-image-generation-failures.md。

## Global Constraints

- 仅 HeatonZ/zane-AIGC；独立 worktree fix/protectbox-feasible-crop。
- 禁止合并、部署、重启、生产写操作、真实模型/GPU；Draft 不 bump。
- 不移除保护，不填边/重绘/拉伸以绕过主体与比例冲突。
- 显式 anchor 保持原窗口校验；无保护框行为、比例命中原字节归档保持不变。

## Root Cause Evidence

_crop_box 只计算 anchor 窗口，再检查 protectBox，没有求可行偏移。1211×1299 → 941×1672 的窗口宽 731，中心 left=240；主体 x=.78,width=.18，即 [944.58,1162.56]，窗口可移到 left=432 而仍在原图内，但旧实现拒绝。

历史七例 1672×941 → 941×1672，protectBox={x:.275,y:.16,width:.415,height:.45}，主体宽 693.88 > 窗口宽 530，无解。不能以修复代码声称这些历史运行成功；需授权统一生成/后处理画幅或人工决定新的输出契约。

## Review Focus

- 横/竖裁切、靠边与小数边界：真实窗口包含性检查。
- 显式 anchor=中心及非中心：不自动挪动。
- 不可行：仍 IMAGE_CROP_SUBJECT_CLIPPED，无新输出。
- 比例命中：SHA-256 相同；非命中：真实输出尺寸与目标比例。
- 闭合计划：不得接受内部状态字段或新路径权限。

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

## 交付说明

本次不宣称生产失败已恢复：实查生产 c116bccb 原图 1672×941、目标 941×1672、protectBox 宽 693.88 px > 最大裁切宽 530 px，且场景显式 anchor=0.5，属于数学不可行；保留 IMAGE_CROP_SUBJECT_CLIPPED。需场景维护授权统一生成/后处理画幅，或人工确认新的保护框/输出契约。
