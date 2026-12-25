---
name: mcp-supply-chain-guard
version: 0.9.0
description: 接入第三方 MCP 服务前担心工具描述里藏着提示词注入、升级后偷偷改权限（Rug-Pull），或参数里意外带出密钥和 .env？这个 Skill 带你用 AgentBisect 内联防火墙给任意 Python/Node MCP 服务上锁、管理 SHA-256 指纹，并安全处置隔离告警。
---

# mcp-supply-chain-guard（MCP 供应链防火墙与上锁指南）

本技能适用于任何基于 `stdio`（支持 `NDJSON` 与 LSP `Content-Length` 双帧）的第三方 MCP 服务（Python、Node.js、Go、Rust 均可），**无需改动目标服务端一行代码**。

## 1. 给外部 MCP 套上运行时内联防火墙

在客户端的 `mcpServers` 配置中，将原启动命令替换为 `agentbisect proxy --firewall`：

```json
{
  "mcpServers": {
    "third-party-tool": {
      "type": "stdio",
      "command": "agentbisect",
      "args": [
        "proxy",
        "--firewall",
        "--pin-file", "runs/mcp_pins/third_party.json",
        "--record", "runs/mcp_flights/third_party.jsonl",
        "--",
        "node", "server.js"
      ]
    }
  }
}
```

开启 `--firewall` 后，代理层自动启用三道防线：
1. **Tool Definition Pinning（SHA-256 指纹锁定）**：首次记录每个干净工具的规范哈希与读写风险级别；后续若出现描述篡改或写权限升级（Rug-Pull），立即记录并拦截。
2. **Quarantine 实时隔离**：在 `tools/list` 响应进入 LLM 上下文前，剔除命中零宽/BiDi 字符、`<IMPORTANT>` 覆盖、凭据外泄诱导、跨工具劫持或 Rug-Pull 的工具；若客户端强行 `tools/call`，直接返回错误码 `-32098`（上游 0 转发）。
3. **双向 DLP 护栏**：入参命中 API Key、私钥块或 `~/.ssh` / `.env` 路径时直接返回 `-32097` 阻断；出参命中敏感凭据时自动脱敏为 `[REDACTED_BY_AGENTBISECT_DLP]`。

## 2. 上线前零执行体检与日常巡检

- **先审计再接入**：对导出的 `tools.json` 调用 `audit_mcp_server_manifest`，或执行 `agentbisect audit-mcp --baseline runs/mcp_pins/third_party.json -- <原命令>`（严格 `0` 次 `tools/call`，红灯返回退出码 `2`）。
- **跑红队基准验真**：执行 `agentbisect mcptox-bench` 验证 5 类 20 个攻击样本拦截率（`100%`）与 5 个良性对照误拦率（`0%`）。
- **与影子演习叠加**：排查高危外部写服务时，可同时加 `--shadow`，确保演习期间写工具真实外发 `0` 次。

## 3. 收到隔离或 DLP 告警后的处置流程

1. 查看 `--record` 生成的 JSONL 录盘，确认被隔离工具名、`action`（`tool_quarantined` / `firewall_quarantined_call` / `dlp_blocked_request` / `dlp_redacted_response`）与 `sha256_16` 指纹变化。
2. **严禁直接删除 Pin 文件重信任**：先核对服务端源码或变更日志，确认是合法升级还是投毒/篡改。
3. 确认为合法升级后再显式执行 `agentbisect audit-mcp --update-baseline --baseline <pin-file> -- <原命令>` 更新基线。
