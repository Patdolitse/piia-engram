# Client Continuity Evidence

> Public-safe summary. This page intentionally excludes local file paths, raw
> logs, private markers, machine names, and copied-store contents.

## 4.32.1 shutdown and handoff checks

A Windows test used synthetic projects and four independent stdio client configurations (Codex, Claude Code, Cursor and Claude Desktop). All 12 directed pairs retrieved the expected record within the same project and excluded the other project. The test drove the protocol directly. It does not establish that every desktop model will call a tool on its own.

A normal close after two qualifying calls saves an activity log. A log lists tool activity. Full task details require a handoff with those details. A host that terminates its child without a graceful shutdown can lose work since the last checkpoint. With heartbeat protection enabled, Windows Codex takes an early checkpoint after the second qualifying call. Recent context prefers the final record when both exist. Explicit project updates remain separate from shutdown.

To reproduce the regression tests, run `python -m pytest tests/test_mcp_exit_save.py`. Check the persisted file, a fresh scoped read, the negative project control and the result of repeated shutdown. The exit code alone cannot verify persistence.

## English Summary

Engram is a local-first identity and memory layer. The current compatibility
strategy is to keep Engram's own governed memory core while supporting external
clients through clean bridges. Hermes and OpenClaw are consumers of Engram
context; Engram is not being repositioned as a Hermes or OpenClaw plugin.

| Client / flow | Verified level | What was verified | Claim boundary |
|---|---:|---|---|
| Hermes CLI via MCP | L4 | A controlled marker stored in a copied Engram store was recovered by Hermes through the Engram MCP bridge. The baseline without Engram did not recover it. Zero-pollution checks passed. | CLI surface only. This does not verify Hermes desktop behavior or broad benchmark superiority. |
| OpenClaw-compatible static file bridge | L3 | Engram exported a verified marker into OpenClaw-compatible `MEMORY.md`; OpenClaw `oc-path` parsed it. An empty baseline had no marker. Zero-pollution checks passed. | Static snapshot only. This does not verify OpenClaw live agent/model behavior. |
| OpenClaw live agent | Not verified | A live-agent probe was attempted in an isolated profile, but provider authentication was not configured. | Do not claim live OpenClaw agent continuity yet. |
| Synthetic Client X / Client Y matrix | Synthetic entry-point evidence only | Offline task fields are checked through real MCP stdio and supported hook payloads in both directions, with default/strict and manual/automatic results kept separate. | No real host or model. Queue capture, explicit-drain recovery and automatic continuity are distinct; unmet field contracts remain visible. No real-client L-level is added. |

The [synthetic continuity matrix](synthetic-continuity-matrix.md) provides the
reusable fixture contracts, runnable command and interpretation. It does not
upgrade any existing client verification claim or verify an untested client.

## Public Claim Language

The OpenClaw L3 label above records a static-file A/B check. It does not satisfy
the runbook's live-agent A/B behavior-gain gate; cite it with the static-snapshot
qualification. Tool-call client metadata is self-reported, not independent
evidence that the named client used or benefited from the memory.

Allowed:

- "Hermes CLI marker continuity via the Engram MCP bridge has been verified in
  a copied-store A/B run."
- "The OpenClaw-compatible static file bridge has been verified to L3 static
  snapshot A/B."
- "Raw validation logs and local machine paths remain private; public summaries
  are scrubbed and stay private."

Avoid:

- "Engram works with every AI tool."
- "OpenClaw live agent continuity is verified."
- "Full context is shared automatically."
- "Engram is a Hermes memory provider or OpenClaw plugin."

## Evidence Pack Index

Use this page as a public-safe index, not as a raw-log archive. Live validation
runs should stay in isolated local folders until scrubbed.

| Evidence class | Public-safe status | Validation boundary |
|---|---|---|
| Claude Code / Codex continuity | Public-safe summary only | Shows controlled cross-tool recall, not every MCP host. |
| Cursor / Windsurf setup | Setup-card eligible | Do not claim verified continuity until an L-level run exists. |
| Hermes CLI | L4 summary above | CLI bridge only. |
| OpenClaw static bridge | L3 summary above | Static file bridge only. |
| Raw logs / copied stores | Private | Never publish raw paths, markers, prompts, or local store contents. |
| Synthetic dual-client matrix | Synthetic harness | Real Engram entry points with synthetic data only; no real host/model verification. |

Before citing a client as "verified", use the L-level claim boundaries in
[`docs/runbooks/agent-client-validation.md`](../runbooks/agent-client-validation.md).

## 中文摘要

### 4.32.1 退出保存与接续验证

在 Windows 上使用合成项目，按 Codex、Claude Code、Cursor 和 Claude Desktop 的配置分别启动独立的 stdio 进程。12 个跨客户端方向均能读到同项目的预期记录，并排除其他项目的记录。此验证覆盖 MCP 协议，无法据此判断每个桌面客户端的模型是否会主动调用工具。

两次符合条件的调用后，正常退出会保存工具活动。任务目标、约束和下一步等细节需要写入交接内容。启用心跳保护时，Windows 上的 Codex 会在第二次符合条件的调用后保存早期检查点，生成最终记录后优先展示最终记录。进程被强制终止时，最近一次检查点之后的内容仍可能丢失。

运行 python -m pytest tests/test_mcp_exit_save.py 可复验。需检查实际落盘、重新读取、跨项目隔离和重复关闭，不能仅看进程退出码。

Engram 的方向是继续做自己的本地优先、用户可治理的记忆核心，同时为外部客户端提供兼容桥接。Hermes 和 OpenClaw 是 Engram 的外部消费端，不是 Engram 的主线，也不会把 Engram 改造成它们的插件。

| 客户端 / 流程 | 已验证级别 | 已验证内容 | 边界 |
|---|---:|---|---|
| Hermes CLI via MCP | L4 | Hermes 能通过 Engram MCP bridge 找回复制数据里的受控 marker；断开 Engram 的 baseline 找不到；零污染校验通过。 | 只验证 CLI，不代表 Hermes desktop，也不代表全面 benchmark 胜出。 |
| OpenClaw 静态文件桥 | L3 | Engram 导出的 `MEMORY.md` 能被 OpenClaw `oc-path` 解析到；空 baseline 没有 marker；零污染校验通过。 | 只验证静态快照桥，不代表 OpenClaw live agent / live model 行为。 |
| OpenClaw live agent | 未验证 | 已尝试 isolated profile 探针，但 provider auth 未配置。 | 暂时不能声称 OpenClaw live agent 连续性已通过。 |
| 模拟 Client X / Client Y 矩阵 | 仅合成入口证据 | 真实 MCP stdio 与受支持的 hook payload，双方向分别检查 default/strict、手动/自动模式。 | 无真实宿主或模型；排队、显式 drain 后恢复和自动接续分开计分，不新增真实客户端验证级别。 |

## 公开材料使用方式

上面的 OpenClaw L3 标签记录的是静态文件 A/B 检查，不代表通过 runbook 的 live-agent A/B 行为收益门槛；引用时必须保留“静态快照”限定。工具调用中的客户端元数据由调用方自行报告，不能独立证明所称客户端使用了记忆或获得收益。

这份文档可以作为公开说明或 release note 的依据。不要上传本机完整报告、raw logs、真实磁盘路径或真实 Engram 数据。需要公开时，只引用上面的级别、方法和边界。
