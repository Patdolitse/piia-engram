# Local review window / 本地审核窗口

## Open / 打开

Install piia-engram normally using Python with Tk support. On Windows,
double-click the installed **piia-engram-review.exe** launcher; it does not open
PowerShell or a console. You can pin that launcher to your taskbar. On other
desktop systems, start `piia-engram-review` from an application launcher or
terminal. The window does not require the optional browser Dock `[ui]` extra.

使用带 Tk 支持的 Python 正常安装 piia-engram。Windows 可双击安装生成的
**piia-engram-review.exe**，无需打开 PowerShell 或输入审批命令，也可将其固定到
任务栏。其它桌面系统可从应用启动器或终端启动 `piia-engram-review`。
该窗口不依赖网页 Dock 的可选 `[ui]` 安装包。

The launcher uses the same store selection as the local CLI (`ENGRAM_DIR` when
configured, otherwise the normal default). It never changes client configuration
or installs a service or startup task. If your Python distribution has no Tk,
use one with Tk support; the launcher will not silently install it.

启动器沿用本地 CLI 的存储选择（已配置的 `ENGRAM_DIR` 或正常默认目录）。它不修改
AI 客户端配置，不自动安装常驻服务或开机任务。Python 缺少 Tk 时，请使用支持 Tk 的
发行版；启动器不会静默安装依赖。

## Decide / 审核

Select one pending proposal. Review its complete content, type, scope, source,
risk and version. An identity proposal shows previous and proposed values;
a replacement shows the full entry it would retire. The complete proposal
section preserves structured steps, rationale, evidence, review dates and
relation fields present on the proposal.
Invisible control and formatting characters are escaped in the complete record
so they remain inspectable without controlling the display.

选择一条待审提案，查看完整内容、类型、作用范围、来源、风险和版本。身份提案展示
原值与提议值，取代提案展示将被停用的旧条目及其完整内容。完整提案区保留条目中已有的
结构化步骤、保留理由、依据、复查时间和关系字段；缺少的信息不会由窗口凭空补造。
完整记录中的不可见控制、格式字符显示为转义文本，便于核对而不会控制界面显示。

- **Approve / 批准并生效** applies only this displayed proposal and version.
- **Reject / 拒绝** uses the same rejection semantics as local CLI review.
- **Later / 稍后** leaves the proposal pending, with no approval or rejection.

Changing a proposal or its replacement target after display invalidates the
decision. Select it again and review the new content. Background refresh never
silently swaps in a new snapshot for the approval button. Opening, selecting,
refreshing, cancelling and closing do not approve anything.

提案或取代目标在展示后发生变化，本次决定会被拒绝；重新选择并查看新内容后再决定。
后台刷新不会悄悄用新版本替换批准按钮绑定的内容。打开、选择、刷新、取消及关闭均不会批准。

## Prompts / 提醒

Keep the review window running or minimized to receive prompts. New proposals
are detected from the persisted queue every five seconds. Prompts contain no
proposal body or private item identifiers; they offer **Review / 查看并审核**
and **Later / 稍后**, never an approval button. Duplicate versions are coalesced.
Turn off **Notify / 新提案弹窗提醒** for quiet operation.

保持窗口运行或最小化，程序每五秒检查持久的待审队列。提示不展示提案正文或私有条目编号，
只提供“查看并审核”和“稍后”，不在提示中提供盲批按钮。相同版本的提醒去重，多个新提案
聚合提示；取消勾选“新提案弹窗提醒”可静默运行。

When the application is closed, it does not issue prompts. Missed prompts do not
lose proposals: reopen the launcher to review the persisted pending queue. A
failed review is not reported as success and may have persisted partial results;
reload the current proposal before deciding again. Interrupted approvals use
the existing local review engine, not automatic background approval.

窗口关闭后不会弹窗，但错过提示不会丢失提案：重新启动仍能查看持久队列。审核失败不会报告
成功，但可能已持久化部分结果；重新读取当前提案后再决定。中断批准沿用现有本地审核引擎，
不自动后台批准。

## Seeing what Engram did / 查看 Engram 做了什么

The window title, which is also the text on its taskbar button, shows how many
prompt hints Engram delivered today (by your local date) and how many proposals
wait for review, for example `Engram · 3 hints today · 5 to review`. It is
updated by the window's regular check of the queue and follows your Engram
language preference. If the counts cannot be read, the title shows the pending
count only. The title holds counts only, never proposal content.

窗口标题（也就是任务栏按钮上的文字）显示 Engram 今天（按本地日期）送出的提问提示次数和
待审提案数，例如 `Engram · 今天提示 3 次 · 待审 5`。它随窗口对队列的定时检查一起更新，
语言跟随你的 Engram 语言偏好；读不到数据时只显示待审数。标题只有数字，不含提案内容。

For the details, run `engram activity` in a terminal: a short summary of the
last 7 days (sessions that received a brief, prompt hints and how many different
entries they named, reads made by the AI, split by client and by project),
followed by the most recent events with local times and entry titles. Use
`--days N` for another period and `--json` for machine-readable output.
`engram weekly` includes the same counts in one line. These commands only read.

想看明细，在终端运行 `engram activity`：先是过去 7 天的小结（收到简报的会话数、提问提示
次数及涉及的不同条目数、AI 主动读取次数，并按客户端和项目分列），再列出最近的事件（本地
时间、条目标题）。`--days N` 换时间范围，`--json` 输出机器可读格式。`engram weekly` 也会用
一行给出同样的数字。这些命令只读，不写任何东西。

The browser Dock (`engram serve --ui`, optional `[ui]` extra) has an
**活动 / Activity** page with the same summary as cards, the pending-review
count, and a timeline of events with a coloured tag per client. Click an entry
title to open that entry in the Dock. The page is read-only and, like the rest
of the Dock, is served only to your signed-in local session.

网页 Dock（`engram serve --ui`，可选的 `[ui]` 安装包）有一个 **活动 / Activity** 页：用卡片
显示同样的小结和待审数，下面是按时间排列的事件，每个客户端有自己颜色的标签；点条目标题
可在 Dock 里打开该条目。该页只读，和 Dock 其它页面一样只对本机已登录的会话开放。

All of this comes from the local activity record described in the user guide's
privacy section: it holds times, client names, counts, entry IDs, session IDs and project
names, never prompt text, and is never sent anywhere. The numbers say what was
delivered; they do not measure what the AI did with it. Setting
`ENGRAM_ACTIVITY_LOG=off` stops new records, after which these views stop growing.

以上内容都来自用户指南隐私一节所说的本地活动记录：只有时间、客户端名、条数、条目 ID、会话 ID 和
项目名，不含提示词，从不外发。这些数字只表示送达了什么，不衡量 AI 是否用上。设置
`ENGRAM_ACTIVITY_LOG=off` 后不再新增记录，这些视图也就不再增长。

## Boundaries / 边界

MCP tools gain no approval, rejection, identity-application or global-trust
permission. An agent confirmation flag or self-reported client name is not a
local UI decision. The review engine records `owner_ui` attribution in local
receipts; existing CLI review and backup formats remain available.

The local UI, like the local CLI, does not isolate the store from other programs
running as the same operating-system user. Keep desktop control and local file
access trusted. It does not claim independent human authentication.

MCP 不获得批准、拒绝、直接应用身份修改或授予全局信任的新权限。Agent 的确认参数或客户端
自报名称不等于本地界面决定。窗口以 `owner_ui` 来源记录本地回执，CLI 审核与备份格式不变。

本地界面与本地 CLI 一样，不隔离同一操作系统用户下的其它程序。请保护桌面控制与文件访问，
不要把窗口理解成独立的人类身份认证服务。
