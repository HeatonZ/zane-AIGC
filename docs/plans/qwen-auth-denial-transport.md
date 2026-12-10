# 稳定 Qwen 私有设置鉴权拒绝测试

**范围**：最终只更改 `scripts/test_qwen_private_patch.py`。不改鉴权、数据库、HTTP 服务或工作流。

**背景**：[PR #47 合并后的 Windows 测试](https://github.com/HeatonZ/zane-AIGC/actions/runs/48490191255/job/148958913404) 在客户端读最后一条拒绝请求的状态行时出现 WinError 10053，尚未执行预期 401 断言；根因未定。

**做法**：真实回环请求使用零字节请求体，确认未签发的 Bearer 即使和有效测试会话 Cookie 同时出现也只得到 401、AUTH_REQUIRED 和 no-store。旁边直接调用同一个 WSGI 应用，用声明为非空、禁止读取的输入证明拒绝时不读正文、不回退 Cookie、不读取或写入设置，并回滚、关闭鉴权连接。其余真实 HTTP 场景（包括成功保存）保留。不加重试、跳过或吞错。

**验收**：核对单方法及其独立评审记录；在最终候选树执行 `npm run ci:local`，记录提交、结果和未验项。历史红灯不代替本次验收。这个改动不验证或修复带非空正文的真实 TCP 中断。
