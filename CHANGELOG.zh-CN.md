# 更新日志

[English](CHANGELOG.md) | [中文](CHANGELOG.zh-CN.md)

本文件记录 Engram 的所有重要变更。如需带升级说明的详细发布说明，请参阅 [GitHub Releases](https://github.com/Patdolitse/piia-engram/releases)。

格式遵循 [Keep a Changelog](https://keepachangelog.com/)。版本号遵循[语义化版本](https://semver.org/)。

## [Unreleased]

### 新增

- `engram loops` 列出续接简报交接的开放事项（当前焦点、下一步、卡点、约束、上次失败原因）；`engram loops close <id> --status done|cancelled|obsolete` 关闭其中一项，下一个会话就不会再被引去做已经做完的事；`engram loops reopen <id>` 撤销关闭。两者默认只预览，加 `--yes` 才执行，会写入审计日志，都是本地 Owner 命令，AI 客户端不能调用。更晚的记录再次写到已关闭的事项时，它会重新显示。详见[用户指南](docs/user-guide.zh-CN.md)。

- 项目检查点里保存的“下一步”，如果同一项目更晚的会话把同一件事列为已完成，就不再显示。更晚的会话没有提到检查点里的事项时，事项会保留，简报里多一行 `open_items`，说明它们来自较早的检查点。

- Claude Code：新增一个每次提问时运行的 hook（UserPromptSubmit）。`engram setup` 和 `engram doctor --fix` 默认会注册它，与现有 hook 一起。当前项目里已批准的经验、决策或 Playbook 的标题与提问明显相符时，它往上下文里加最多三行 `[approved] 类型 id: 标题`，外加一行说明哪些 Engram 工具能取到正文；否则什么都不加。同一主题有一新一旧两条已批准条目时，先列较新的那条；已被取代、归档或停用的条目从不列出。它从不加入条目正文，同一条目每个会话最多列一次，只读访问存储，不发起网络请求，并且始终放行提问。“已批准”指你在 `engram review` 里批准过、用 `engram confirm` 确认过或置顶过、且之后内容没有被修改的条目；AI 经 MCP 做的确认不算。一条都还没审核过的存储不会得到任何内容。关闭方式：在 Claude Code 传给 hook 的环境里设置 `ENGRAM_PROMPT_HOOK=off`（例如 `settings.json` 的 `env` 块）。详见 [Claude Code](docs/integrations/claude-code.md)。

- Claude Code：`search_knowledge`、`get_relevant_knowledge` 和 `get_resume_brief` 被标记为会话一开始就加载，而不是等模型搜索工具时才加载。在 Engram 的 server 配置项上设置 `"alwaysLoad": false` 可恢复延迟加载。

- 经验和决策可以带一个可选的 `applies_when`：用一句话说明这条在什么情况下适用。`add_lesson`、`add_decision`、`memory_store` 和 `update_knowledge` 都接受它；过长会被拒绝，不写入任何内容。它会显示在审核卡片上（并与提案要取代的那条的条件并排显示），能被搜索到，导出导入不丢失（导入时过长的条件会被截短并给出提示），也会显示在续接简报里该条目的那一行。没有这个字段的条目不受影响。

- 可选功能：在处理 hook 队列的那个进程的环境里设置 `ENGRAM_LESSONS_FROM_FAILURES=1` 后，如果一个会话记录了某件事失败的原因，或会话摘要报告了一次用户纠正或一次已修复的失败并说明了发生的情况，每个会话最多产生一条经验提案。这类提案在任何审批模式下都进入待审队列等待审核。默认关闭。

- 对待审的经验或决策，`engram review show <id>`（文本和 `--json`）与 `engram review interactive` 现在会显示一节“影响预览”：批准后会不会出现在本项目的续接简报里、会挤掉哪一条，或者为什么不会出现；用它自己的话组成的几个提问会不会让提问 hook 列出它，不会时说明原因；它与哪些条目高度相似、问题相同，会取代哪一条、会与哪一条并存；最后是一句描述性的结论。预览是只读模拟，不写入任何内容，`engram review show` 现在以只读方式打开存储。加 `--json` 时它在 `impact_preview` 键里。它只针对单个条目计算，审核列表和 `engram review export` 里没有；AI 客户端经 MCP 拿不到。详见[用户指南](docs/user-guide.zh-CN.md)。

- Codex：`engram setup` 配置 Codex 时，现在还会在 Codex 的 `hooks.json`（在 `CODEX_HOME` 下，未设置时在 `~/.codex`）里注册两个 Engram hook：会话开始时注入与 Claude Code 相同的续接简报；每次提问时注入相符的已批准条目标题，与 Claude Code 的提问 hook 加的内容相同。Codex 只运行你信任过的新 hook 或改过的 hook：需要在 Codex 里打开 `/hooks`，信任一次这两个 Engram 条目。Codex 的 `config.toml` 自己声明了 hook 时，不会新建 `hooks.json`，`engram setup` 会打印需要手动加进去的命令。`ENGRAM_CODEX_HOOKS=off` 关闭这两个 hook（管不到改为运行 Claude Code 的 Engram hook 的条目，例如手动加的）；`ENGRAM_PROMPT_HOOK=off` 关闭所有客户端的提问时标题。详见 [Codex](docs/integrations/codex.md)。

- Cursor：`engram setup` 配置 Cursor 时，现在还会在 `~/.cursor/hooks.json` 里注册 Engram 的会话开始 hook，新对话开始时带上续接简报。Cursor 没有提问时的标题注入。`ENGRAM_CURSOR_HOOKS=off` 关闭这个 hook。详见 [Cursor](docs/integrations/cursor.md)。

- `engram doctor` 现在会在 Codex 或 Cursor 已配置 Engram（或其 `hooks.json` 里已有 Engram 条目）时检查它的 hook，否则只提示运行 `engram setup`；`engram doctor --fix` 会补上缺少的、修好起不来或找不到你的存储的 Engram 条目。重复的 Engram 条目在 Cursor 里会被去掉，在 Codex 里只报告不删除，因为删掉一条会让 Codex 跳过排在它后面的 hook，直到你重新信任。你自己的 hook 保持原样，文件改动前先备份；无法解析或不符合客户端文档格式的 `hooks.json` 只报告原因，不做改动。

### 变更

- **行为变化：** 续接简报里的经验和决策现在是简短的索引，不再是正文：每条一个标注、id 和标题，每类最多三条，与当前焦点和下一步最接近的排在前面。你在 `engram review` 里批准过、用 `engram confirm` 确认过或置顶过、且之后内容没有被修改的条目标为 `approved`；其它条目（例如 AI 在默认审批模式下经 MCP 保存并确认的）标为 `auto-extracted, unreviewed`；已批准的排在前面。两个小节的标题改为 `Lessons (index)` 和 `Decisions (index)`，其后有一行说明 `search_knowledge` 可以取到正文。待审条目仍然不出现。

- **行为变化：** `engram setup` 为 Claude Code、Cursor、Codex 和 Windsurf 写入的默认指令片段，现在要求 AI 在接续之前的工作、或需要历史偏好、经验、决策时才读取记忆，只在出现值得长期保留的内容时才写入，并在你要求或工作暂停待续时才调用 `wrap_up_session`，而不是每个任务都读、每次会话结束都保存。`engram setup` 和 `engram doctor --fix` 会替换仍是旧版默认内容且未被改动的片段；你改过的片段不会被动。严格模式的片段不变。

- **行为变化：** 新决策与已有决策问题相同、选择不同时，如果两者明显适用于不同的情况（项目不同，或 `applies_when` 不同），不再作为“取代旧决策”的提案。它在任何审批模式下仍然等你审核，但不取代任何条目：审核卡片会写明它与哪条决策问题相同、判断为适用情况不同、建议并存。批准后两条决策并存并互相关联；否决则丢弃这条新决策。主题标签不同不算适用情况不同。情况相同或分辨不出时，仍然是与以前一样的取代提案。

- 提问 hook（Claude Code，以及现在的 Codex）也能照顾很短或接着上次的提问（如“继续”）：会一并列出与本项目交接里尚未关闭的事项（焦点、下一步、卡点）明显相符的已批准经验和决策，排在提问自己匹配到的条目之后，总数仍不超过三行，每行注明是哪个事项。用 `engram loops close` 关闭的、或已被后续会话完成的事项不会用到。其它提问只按提问自己的文字匹配；是否在接着之前的工作，看的是提问开头附近的词，所以开头附近带有“继续”“resume”这类词的具体提问（例如“fix the resume brief header”）也可能用到开放事项。条目的 `applies_when` 现在参与 hook 的匹配。

- `get_relevant_knowledge` 会把与本项目开放事项相关的已批准经验排在前面，返回结构不变。

### 修复

- 续接简报里点名了两个取回工具和两个审核工具，它们并不是 MCP 工具。现在点名的是 `get_project_context` 和 `get_recent_context`，并说明待审条目由本地的 `engram review` 处理。

- 生成续接简报的耗时不再随项目内经验和决策的数量增长；此前在有几千条的存储上，耗时可能超过会话开始 hook 的等待时间。

## [4.30.0] - 2026-11-27

### 新增

- PyPI 上有新版本时，续接简报末尾会多一行升级提醒，只使用 AI 客户端的用户也能看到。简报和会话开始 hook 只读取已保存的结果；MCP server 在后台刷新这个结果，每天最多一次，且不在启动时进行。这会新增一种默认网络调用（只请求公开的包版本信息，不携带任何关于你的数据）。`ENGRAM_NO_UPDATE_CHECK=1` 可关闭检查和提醒；CI、容器和测试环境中不检查。`DO_NOT_TRACK` 不控制这项检查，请使用 `ENGRAM_NO_UPDATE_CHECK=1`。

### 变更

- **行为变化：** 匿名使用计数现在默认每天发送一次。此前只有在显式开启并配置端点后才发送。每行说明用了哪些工具、大致次数（分桶，不是精确数字）、错误类别和记忆规模分桶，使用每天更换的 ID，不带每日信号的安装 ID；不包含内容、提示词、文件路径或错误正文。已有的退出选择继续有效，包括以前对统计或远程发送说过“不”：此后只有用本版本运行 `engram telemetry on` 或 `engram telemetry remote on` 才会开始发送计数。关闭方式：`engram telemetry off`、`ENGRAM_TELEMETRY=0`、`DO_NOT_TRACK=1` 或 `NO_TELEMETRY=1`；CI、容器和测试环境中自动不发。`engram telemetry status` 显示当前状态和原因，`engram telemetry preview` 显示实际发送的内容。每周反馈报告仍需显式开启。详见[使用信号与遥测](docs/telemetry-privacy.md)。

- 计数不再在工具调用过程中发送：先保存在用户配置目录，再由后台线程发出。`ENGRAM_TELEMETRY_URL` 现在收到的是新的分桶数据，而不是原先的载荷。

- `engram telemetry on` 和 `engram telemetry remote on` 会同时开启每日信号和每日使用计数；`engram telemetry on` 还会开启本地统计日志，该日志从不发送。

- `engram telemetry off` 和 `engram telemetry remote off` 会立即删除等待发送的使用计数。

- 更新检查现在在容器中以及每日信号能识别的所有 CI 系统中也会跳过。

- 使用信号的保留期由 400 天改为 395 天。

### 发布证据

发布前所需检查见[发布证据声明](release-evidence/README.md)。

## [4.29.0] - 2026-11-26

### 新增

- hook 队列现在会自动处理，不再需要手动运行 `engram hooks drain`：Engram MCP server 运行期间在后台处理，watcher 在每次扫描后处理。每轮处理的事件数量有上限，会先越过持续失败的事件以免它们挡住其它事件，两条事件之间让等待中的工具调用先执行，只写入会话记录、摘要和待审区里的待审提案，不批准任何内容。`ENGRAM_SPOOL_AUTODRAIN=0` 可关闭；`engram doctor` 会显示最近一轮自动处理的情况。详见[接续与捕获诊断](docs/resume-capture.zh-CN.md)。

- `engram lineage unlink <取代者id> <被取代id>` 可以撤销一条错误的决策取代关系：删除这条关系，并让被取代的决策恢复使用。默认只预览并显示两条决策，加 `--commit --yes` 才执行；这是本地 Owner 命令，AI 客户端不能调用。

- 在 Windows 上，当 PATH 上没有 `claude` 命令可供查询版本时（桌面版和 VS Code 扩展），`engram doctor --fix --hook-args` 和 `engram setup --hook-args` 会把 Claude Code hook 写成 `command` + `args`。需要 Claude Code 2.1.139 或更新版本；PATH 上的 `claude` 报告更旧的版本时会拒绝执行。

### 变更

- **行为变化：**AI 客户端用 `supersedes=<id>` 添加的决策，现在在任何审批模式下都是等待你审核的提案。此前在非严格模式下，它会立即取代被指名的决策，而且没有任何机制检查这两条决策是否相关。审核卡片会显示它要取代的那条决策，以及目标是被指名的还是推断出来的。

- **行为变化：**只是按问题匹配到另一条决策（问题相同、选择不同）的决策，现在对本地调用方也是取代提案；此前本地写入会立即取代旧决策。本地用 `supersedes=<id>` 指名目标的决策仍然立即取代。两条决策标题相同但问题不同时，不再被当作一条取代另一条。

### 修复

- `engram doctor` 不再打印可直接执行、会让一条决策退役的命令。发现一条仍在用、却被记录为已被取代的决策时，它现在显示两条的标题，提示“两条无关就不要执行取代”，并只给出预览命令；`engram doctor --json` 带有同样的配对信息。在其中一条命令被执行之前，被取代的那条决策不会出现在召回里。

- 决策取代不再停在一半：让被取代决策退役的那一步失败时，取代关系会被撤回；`engram conflicts resolve --action supersede` 也改为先让另一条决策退役，再写入取代关系。此前这类失败可能留下一条仍在用、却不出现在召回里的决策。

- 在 Windows 上，`engram doctor` 对“没有 Git Bash 就无法启动”的 Claude Code hook 给出的提示，现在把安装 Git for Windows 也列为解决办法之一。

- 项目里有不是合法 UTF-8 的文件时，处理队列不再让该项目排队的每一条 Claude Code Stop 事件都失败；项目快照现在会宽容地读取这类文件。

- 在 Windows 上，Claude Code hook 现在以 `command` + `args` 形式登记，由 Claude Code 直接启动，不经过 shell。此前写成一条命令字符串的 hook，在没有安装 Git Bash 且 Python 路径含空格时无法启动，因为 PowerShell 不能执行带引号的写法。这需要 Claude Code 2.1.139 或更新版本：setup 会向 PATH 上的 `claude` 查询版本，版本较旧或找不到时保留字符串写法。`engram doctor` 会指出仍写成一条字符串的 Engram hook，`doctor --fix` 原地转换。

- Claude Code hook 现在能找到默认位置以外的数据目录。此前 setup 只把 `ENGRAM_DIR` 写进 Engram 的 MCP 条目，而 hook 看不到它；使用自定义数据目录且没有设置系统级 `ENGRAM_DIR` 时，hook 读取和排队用的都是 `~/.engram`。hook 命令现在自带数据目录，`engram doctor` 会报告没有带上它的 Engram hook，`engram setup` 或 `doctor --fix` 会原地补上。

- `engram setup` 现在会像 `doctor --fix` 一样，原地修复 Git Bash 无法执行的已有 Engram hook（旧版本留下的裸反斜杠解释器路径）；此前它把这种 hook 当作已登记而保持原样。

- Engram MCP 服务启动时会在 stderr 上报告这种 hook，并建议运行 `engram doctor --fix`。它同样会报告与服务自身数据目录不一致的 hook，以及在找不到 Git Bash 的 Windows 机器上使用带引号 Python 路径的 hook。服务只读取 Claude Code 的设置，不会修改，也不运行 `claude` 命令。

- 接续简报不再因为大量无关的短会话记录而丢掉某个项目的上次会话。简报查看最新的 200 个会话，这个上限现在只计入带摘要的会话；此前每个会话文件都占名额，几天没碰的项目可能拿不到上次会话。

- Claude Code 的 `settings.json` 不是合法 JSON 时，`engram doctor` 现在会明确指出：一行信息，带文件路径和出错位置。此前它把所有 Engram hook 都报成缺失，`--fix` 则回答“已是最新”。这种状态下不会改写该文件。

- 终端里没有设置 `ENGRAM_DIR` 时，`engram doctor` 现在按 Claude Code 的 Engram MCP 条目里的数据目录检查 hook。此前，自定义目录只写在该条目里的用户会看到 hook “正常”，实际上 hook 用的是 `~/.engram`，`--fix` 也不处理。doctor 只读取该条目、不修改，会说明用了哪个目录，并在它与终端的 `ENGRAM_DIR` 不一致时明确提示；`engram setup` 会优先给出该条目里的目录。

- 在 Windows 上，如果已为账户或整台机器设置了 `ENGRAM_DIR` 且指向数据目录，`engram doctor` 不再报告“hook 没有带数据目录”，因为 hook 会继承它。只写在 MCP 条目里的目录仍会被报告。

- 在 Windows 上，当 hook 只能写成一条命令字符串（PATH 上没有 `claude`，或 Claude Code 早于 2.1.139）且 Python 路径含空格时，hook 现在使用 8.3 短路径，Git Bash、PowerShell 和 cmd.exe 都能启动它；带引号的写法在没有 Git Bash 时无法启动。所在卷没有短文件名时保留带引号的写法，`engram doctor` 会报告这条 hook 在没有 Git Bash 时无法启动，并给出处理办法。存在短路径时，`doctor --fix` 会改写已有的带引号 hook。

### 发布证据

发布前所需检查见[发布证据声明](release-evidence/README.md)。

## [4.28.0] - 2026-11-25

### 新增

- 任务检查点的可选开关现同样作用于 watcher 的 Codex rollout 捕获：在 watcher 进程环境中设置 `ENGRAM_HOOK_TASK_CHECKPOINT_V1=1` 后，分段中最后一条已完成助手消息末尾的五标签块会像 Claude Stop 快照一样附加到会话 digest，resume brief 因此带上目标、约束、阻塞、上次失败原因和下一步。watcher 路径无需配置 transcript 根目录白名单，不含有效标签块的分段保持既有捕获行为。详见[任务检查点说明](docs/task-checkpoint.zh-CN.md)。

### 修复

- setup 或 `doctor --fix` 写入的 Claude Code hook 在 Windows 的 Git Bash 下静默失效。hook 命令现在使用正斜杠解释器路径。`engram doctor` 会报告仍使用裸反斜杠路径的已有 hook，不再将其视为正常；`doctor --fix` 原地改写。doctor 也能识别以 `command` + `args` 登记的 hook，不再报告缺失或再添加一个，`--fix` 会移除重复的 Engram 登记。同步的 Stop hook 保持同步。

- Claude Code 和 Cursor 的 SessionStart 接续 hook：简报的存储模式检查每次读取只执行一次，而不是每层嵌套读取都执行；会话摘要遍历会跳过没有摘要的会话并设有上限，因此会话很多的存储上生成简报不再按“会话文件数 × 知识库大小”计时。hook 的读取预算默认 10 秒（可用 `ENGRAM_RESUME_HOOK_BUDGET_S` 覆盖，上限低于 hook 的注册超时），`engram doctor` 会报告最近 7 天的预算超时。

- Hook 捕获不再仅因策略或标记文件读取缓慢而丢失 Stop、PreCompact 或写入事件。0.5 秒加密时限现在只约束密钥派生与加密；策略检查和发布使用 hook 既有的截止时间，该截止时间不变。保护机制不变：要求保护的存储根仍不会发布明文，超出时限的加密操作仍然拒绝。

### 发布证据

发布前所需检查见[发布证据声明](release-evidence/README.md)。

## [4.27.0] - 2026-11-01

### 新增

- Claude Code Stop/PreCompact hook 新增可选标签式任务检查点：必须明确启用并配置 transcript 根目录白名单，生产端有界快照在持久化前检查隐私，重试使用冻结输入，原生恢复字段保留未审核警示。默认捕获与客户端注册不变。队列加密独立，下游会话 Markdown、digest 和发布中间文件仍为明文。PreCompact 仅尽力而为。详见[启用说明](docs/task-checkpoint.zh-CN.md)。

- 在启用加密的存储根保护 hook 队列正文，提供认证事件绑定、明文发布与启用加密共用的策略锁、有界意图发现与编码，以及只读恢复诊断。此策略按根本地选择启用，复制时必须保留策略与原始 salt。已知限制：恢复不完整、同时丢失加密标记与原始 salt，在另一根目录或主机上未配置密钥，或在初始化之前就设置了密钥，都不会留下持久的加密意图，此时捕获按未加密根处理。旧版明文队列继续可读；下游 archive、digest 和其它生成输出仍在保护范围之外。详见[范围与恢复说明](docs/hook-queue-protection.md)。

### 修复

- Codex 会话捕获支持当前 rollout 消息格式，保留旧格式行为，排除注入指令与工具载荷，并避免重复记录镜像消息。

- 所有 hook 来源的知识审计写入均省略候选正文。Cursor 调试输出仅记录固定形状与计数字段，新的防抖键使用哈希。

### 发布证据

发布前所需检查见[发布证据声明](release-evidence/README.md)。

## [4.26.0] - 2026-10-21

### 新增

- 隔离存储契约 v1，以 `CONTRACT_VERSION` 与 `require_contract("1")` 供自动化评估调用方固定行为；不兼容变更须采用新版本，并继续支持旧版或明确拒绝。
- 两种隔离模式支持原子 `admit(..., supersedes=item_id)`，同时核对族、主体与逐字相等的来源决策点，提供中断恢复和恢复冲突检查；回滚通过追加版本完成。
- 召回新增确定性的 `result_sha256`，覆盖有效截止、排除计数与有序内容引用，收据验证在字段存在时复算；已有账本继续可读且不重写。

### 修复

- 仅指定摘要元数据字段中完整的 64 位十六进制摘要跳过号码检测；自由文本和所有其它敏感数据检测保留原有检查。
- 普通存储包含回放标记知识时拒绝正常使用。只读 doctor 和本地 `engram repair replay-rows` 预览报告计数。应用修复须没有已识别的隔离证据，且标记行同时不超过 5 行、占全部经验、决策及归档行的 10%；否则应从备份恢复受损回放根的元数据。修复先备份并隔离符合条件的行，再在锁内遵循存储的加密策略从干净知识重建 Engram 自有固定位置的搜索索引、quick-context、身份卡及已有的固定状态页和 dashboard；重建失败时继续拒绝正常使用，直到重试完成。修复只报告过期生成文件（包括隐藏的旧快照），由 Owner 自行重生成或删除。调用者选择的输出在成功写入后记录路径、SHA-256 和生成时间；这些记录仅供参考，修复和清除索引都不会据此删除或覆盖目标。内容已变更或文件已不存在的目标列为未验证并保持不动。
- 两种隔离模式激活版本前都核对整条替代链的磁盘活动状态与收据。生命周期写入中断导致不一致时，以 `supersede_state_mismatch` 拒绝后续激活；reconcile 保留诊断。重试前须从一致备份恢复根目录及账本。

### 发布证据

发布前所需检查见[发布证据声明](release-evidence/README.md)。

## [4.25.0] - 2026-10-19

### 新增

- 两种隔离存储模式支持可选事件键，提供幂等重试、拒绝冲突复用，并让相同模板的事件保持独立。无事件键的准入保留既有行为。
- 召回收据记录快照 ID、有序条目 ID、内容哈希、生效截止时间、查询摘要与词数、数量上限和省略计数。`verify_recall_receipt` 可核对完整性，并识别后续退役、否决、内容变化和缺失，不返回条目正文。
- 回放经验的退役与恢复支持可选逻辑生效时间，同时保留真实收据时间与旧账本顺序。Owner 否决覆盖所有时刻。

### 变更

- 隔离存储的轮次、条目、主体与操作人标识必须是 ASCII 标识符（字母、数字及 . _ : / @ + -）；自由文本（包括含空格的名字）在写入前即被拒绝。召回收据不再保存原始查询文本。
- GitHub Actions 固定为完整提交 SHA，CI 依赖使用 `requirements.lock` 中的约束，并配置 Dependabot 与仓库 plugin-scanner 工作流。

### 修复

- 带事件键的隔离准入在写入中断后，可通过重试补齐缺失的完成收据。对账区分未完成准入、活动库重复行与追加式归档副本；被拒绝的准入关闭其待完成意图。
- 事件重试与召回收据复核采用与回放召回一致的逻辑生命周期状态，同时单独检查存储内容与完整性。

### 发布证据

发布前所需检查见[发布证据声明](release-evidence/README.md)。

## [4.24.0] - 2026-10-11

### 新增

- 隔离存储新增通用回放经验模式，用于离线回放与评估：根模式不可变，显式提供历史准入时间与时钟，保留证据截断和精确重复检查，支持有上限的较大容量，原生备份、导出和可单独使用的文本字段携带模式标记并由普通根拒绝；生产根打开时也拒绝已存入的回放来源，包括只读打开。回放准入中摘要不同的模板卡片保持 verified，生产模式的近重复待审行为不变。初始化收据绑定到对应根目录。该边界用于防意外混用，不防范能够同时改写两套根和账本的写入者蓄意篡改。

### 变更

- 接续简报与可选结构化包优先保留下一动作、阻塞/失败、约束和来源状态；渲染保留所有已选关键字段，截断（包括摘要截断）说明现有取回路径，token 数继续作为软估算。
- 原始接续材料标为先前会话记录，不提供审批或行动授权；简报和捕获诊断以缩短名称和本地身份标识当前存储，不暴露完整路径。
- 捕获诊断展示 pending/quarantine/partial/receipt 占用、封闭处理原因码、宿主消费 unknown、既有 drain 提示和只读留存候选；receipt 继续保留，诊断不自动 drain 或删除。

详见[接续与捕获指南](docs/resume-capture.zh-CN.md)。

### 修复

- 离线安装规划支持名称含 `publish` 或 `upload` 的本地目录，仍拒绝网络源、上传命令及允许目录之外的产物。
- OpenClaw 导入预览在拒绝回放材料或无效根元数据时保持文件不变，真实导入仍保留拒绝审计。
- 捕获积压诊断与 drain 重试在 Python 3.10 上识别 UTC `Z` 时间，保留旧事件的年龄与处理行为。

### 发布证据

发布前所需检查见[发布证据声明](release-evidence/README.md)。

## [4.23.0] - 2026-10-10

### 不兼容变更

- AI 工具通过 MCP `update_identity` 提议的身份修改（含信任边界）在所有模式下都等待本地审核，已批准值继续使用；迁移时用 `engram review show <id>` 比较，再用 `engram review interactive` 决定。
- OpenClaw `USER.md` 和 `SOUL.md` 导入即使用了 `--apply --yes` 也生成身份待审提案；先在本地审核批准，身份修改才会生效。
- 项目快照写入拒绝旧嵌套格式、混合字段和不支持的 schema；先用 `engram migrate-project` 预览，再确认保留备份的本地迁移。
- 备份导入在任何修改前验证传入与现有的项目快照，覆盖导入也不例外；受支持的 v1 标记（`1`、`"1"`、`"1.0"`）须先本地迁移，未知标记须使用受支持的备份。
- 原生备份导出拒绝存储目录内或受管理文件的目标，链接别名也受限制；选择外部目标或默认的同级 `<store-name>_exports` 目录。

### 新增

- `piia-engram-review` 打开原生本地审核窗口（Windows 可双击启动），完整展示提案、身份差异与取代目标，支持批准、拒绝、稍后及运行期间可关闭的无正文弹窗提醒。批准绑定当前展示的条目与版本，不增加 MCP 审批权限。需要带 Tk 支持的 Python。
- `engram setup --non-interactive` 为 Agent 默认提供只读安装计划，支持显式 `--apply`、客户端筛选、输出语言、带版本的 JSON，以及区分部分完成和用法错误的退出码。
- `llms.txt`、中英文 Agent 安装指引及 setup JSON 契约说明自动化安装。
- 身份提案进入本地审核、交互审核及导出标记，可用 `engram review show <id>` 查看当前值和提议值。
- `engram hooks drain [--dry-run] [--json]` 在本地处理延迟 hook 事件，doctor 只读报告队列。

### 变更

- 普通与高级 setup 不再询问遥测。每日匿名使用信号仍默认开启；详细统计默认关闭，需显式运行 `engram telemetry on` 开启（远程发送和反馈分别通过命令开启）。运行 `engram telemetry off` 或设置 `DO_NOT_TRACK=1` 可关闭；已有明确选择保持不变。
- 写入型 hook 原子发布持久的本地事件后退出，不等待存储锁；本地处理重试失败、按事件 ID 去重、隔离坏事件或超限事件，提取知识始终进入 staging。
- 延迟 hook 保留不可读转录、单项失败后继续处理、在缺失引用失败三次或满七天后隔离、验证 prepared 字段，并保留首次准备时采集的项目修订号。
- 写入型 hook 的 stdin 限制为 128 KiB 和一秒，SessionStart 采用只读存储和一秒应用预算，失败时返回 continue 且省略周报提示。
- MCP 启动和工具调用把 hook 队列留给本地处理，非交互 setup 保留安装备份且不修改身份、导入记忆或批准提案。
- `DO_NOT_TRACK=1` 或 `ENGRAM_TELEMETRY=0` 时，`engram stats` 不发出增长指标请求；`--online` 只允许本次请求，不开启遥测。
- Claude Code 握手、来源和 doctor 活动使用一致的客户端自报标签并兼容旧检查点，不把标签当作身份或授权证明。

### 修复

- Codex setup 保留表及内联表中的全部 Owner 服务控制和非托管环境值，合并旧项控制，并在值冲突时拒绝修改、提供手动步骤。
- 本地工作风格修改在同一身份锁内读取和写入，保留并发批准的其它字段值。
- 原生备份包含带版本且经过验证的身份提案与中断批准状态，恢复时不自动批准或重复提案、保留拒绝记录，MCP 待审导出限制保持不变。
- 原生备份导入在任何存储修改前拒绝冲突的身份拒绝记录或决定，保留中断的本地批准与身份值，并列出须本地解决或通过 `engram doctor --fix` 恢复的提案。
- 只读存储及 SessionStart 工作线程报告损坏的身份或知识文件时不生成隔离副本，只读或预览 CLI 命令跳过启动更新检查、使用提示与使用统计发送。
- 文档明确 MCP 启动从不导入其它工具的记忆或改动知识、身份内容，但启动和读工具仍可能写入会话检查点与使用记录。
- 身份批准中断后可通过同一批准重试或 `engram doctor --fix` 恢复，拒绝不能覆盖已经开始的批准。
- 批量身份预览按实际应用顺序处理、保留旧偏好回退并一致地拒绝不支持的标记；相关本地修改导致 `identity_conflict` 时须重新提案。
- 原生备份保留只有哈希的身份拒绝记录，原值改变后允许重新提案，同时保留对相同修改的否决。
- Codex setup 合并裸键或引号键的表及内联表 Engram 配置、保留环境值和旧项独有键，并在写入或提供手动步骤前备份及验证 TOML。
- Setup 只显示一次 Claude Code 终端重启提示，并在 Windows 控制台安全地以 UTF-8 输出帮助。
- 重试旧 hook 事件保留更新的会话 digest 和下一步，处理回执在移除事件前持久保存。
- 决策替代在版本、固定与审核校验、新决策保存、关系发布和旧项退役期间持有共享知识锁；旧版本不产生语义写入，固定或不可信目标仍保持提案行为。
- 已审核的替代关系在中间节点退役和可移植备份往返后仍有效，导出排除不可变修订快照，旧决策不再进入当前召回。
- 已审核决策替代同步旧项状态，doctor 识别历史不一致并提供本地修复命令，不改动存储。
- 普通 doctor 与容量诊断报告损坏文件时不生成隔离副本或写入存储，doctor 与 setup 可按任一顺序导入并保留兼容导出。
- Registry 校验采用 v0.1 API 并检查包版本及 latest 标记，超时、异常格式和版本不符均明确失败。
- 可观察到的传输中断返回 `transport_unavailable` 与重试指引并保留关闭后的写入边界，不自动重连或改动成功回复。
- 容量预览只按持久时间判断未来记录，避免规范化跨秒导致误报。
- 当前文档统一为 59 个 MCP 工具（Core 19 / Advanced 40），并区分已审核长期知识与无需 Owner 审核、用于接续的会话检查点和活动记录。

### 发布证据

发布前所需检查见[发布证据声明](release-evidence/README.md)。

## [4.22.0] - 2026-10-07

### 破坏性变更

- 经 MCP 修改已有条目必须带当前版本号（`version_required` / `version_conflict`），读取结果带 `version`，`supersedes` 的目标必须有效且属于相同作用域和项目。
  - **迁移：** 先读取，再传入 `expected_version`（合并用 `primary_expected_version` / `secondary_expected_version`，替换用 `supersedes_expected_version`），参考 `version_required` 中的示例，遇到冲突后重新读取。
- MCP `import_engram` 只能预览（`dry_run=true`）；写入请求返回 `local_only` 且不导入任何内容，该工具标为只读。
  - **迁移：** 在存放数据的机器上用 `engram import <backup.json> --apply --yes`（或 `engram import --format openclaw ... --apply --yes`）执行导入；`local_only` 回复会给出这条命令。
- AI 经 MCP 写入或改写的 playbook 在任何模式下都等你审核，已批准版本照常使用，待审手册不能执行（`not_approved`），`add_playbook` 回复 JSON，队列满时拒收新提案（`queue_full`，`ENGRAM_PLAYBOOK_QUEUE_MAX` 默认 10）。
  - **迁移：** 用 `engram review` 或 `engram review interactive` 批准还要使用的草稿；按 JSON 读取 `add_playbook` 的回复。
- 任何模式下决定待审提案都只能在本地进行：MCP 批准、提升、拒绝、归档、合并和 onboard 接受返回 `local_review_only`，列出、批量预览和 `review_item` 仍可用，风险分级直接判为 verified 的写入不变。
  - **迁移：** 用 `engram review` 或 `engram review interactive` 决定待审条目，用 `engram onboard-accept <id>`（或 `--all`）接受 onboard 候选；原先经 MCP 落盘批量审核的 AI 仍可用 `dry_run=true` 预览。
- AI 经 MCP 新增的决策若与已审核决策问题相同、选择不同，在任何模式下都是带 `pending_supersedes` 的待审提案；本地新增不变，已审核决策在你批准替换前照常使用。
  - **迁移：** 用 `engram review` 批准你要的替换。
- Engram 为经 MCP 新增的 playbook 生成新 id，忽略调用方传入的 `id`，本地新增时拒绝已占用的 id（`id_exists`）。
  - **迁移：** 从回复里读取 id，不要自行指定。
- 冷启动、接续简报、钩子和召回中的长期知识只包含已审核、当前有效的条目；`search_knowledge` 把未审核提案放在 `pending`，仅在 `include_superseded=true` 时返回 `superseded`，详见[用户指南](docs/user-guide.zh-CN.md#4-治理与审批ai-提议重要的由你审)。
  - **迁移：** 读取 `search_knowledge` 的客户端应单独读取 `pending` 分组，不要把它当作已审核内容；`{"tier": "staging"}` 过滤的结果现在在 `pending` 分组里。
- 启动 MCP server、冷启动和 `wrap_up_session` 不自动导入其它 AI 工具的记忆或规则文件，即使设置 `ENGRAM_MCP_STARTUP_SYNC` 或 `run_reconcile=True`。
  - **迁移：** 需要时运行 `engram import-memories`；导入内容进入待审区并生成回执。
- `manage_relation` 不能手工建立或移除内部 `supersedes` 版本关系（`supersedes_is_internal`）。
  - **迁移：** 使用带版本号的更新或替换提案，不要编辑版本关系。

### 新增

- 默认每天发送一次匿名使用信号，包含随机安装 ID、版本、系统、Python 版本、客户端名称和日期，不含记忆、路径、账号或参数；可用 `engram telemetry off`、`ENGRAM_TELEMETRY=0` 或 `DO_NOT_TRACK=1` 关闭（CI 和容器自动关闭），详见 [PRIVACY.md](PRIVACY.md)。
- 自动化调用方可使用独立的准入式存储，配有清理后的启动环境、固定容量、按时间检索、哈希链回执及本地 Owner 否决；其准入合同与个人存储分离。
- `engram doctor` 新增只读的“Client Connections”一节，显示各客户端的配置和最近 14 天调用情况（`--days N`、`--json`）。
- `engram import-memories` 列出在其它 AI 工具里找到的记忆和规则段落，确认后写入待审区并生成回执；`engram setup` 会询问是否现在导入一次（默认否）。
- `engram import --format openclaw` 在本地导入 OpenClaw 的 `SOUL.md` / `MEMORY.md` / `USER.md`；默认只预览，MEMORY.md 的经验进入待审区。
- `engram pin <id>` / `engram unpin <id>` / `engram pin --list` 保护已审核条目免于归档、导入或 MCP 修改，在召回中优先展示且修订须经本地审核，详见[钉住必须保留的条目](docs/user-guide.zh-CN.md#钉住必须保留的条目)。
- `engram review interactive`（`engram review -i`）在终端里逐条审核待审提案；确认汇总之前不写入任何内容。
- `engram review apply` 的 marks 支持 `supersede:<id>`、`skip`、拒绝时可选的 `reason` 和 `expected_version`，按固定顺序执行（同一次运行里可同时批准条目和取代它的提案），edit-type 也能修改决策的类型标签；`engram review export` 会生成 `marks-template.json`。
- 新条目记录自己从哪里来（`provenance.origin`；经 MCP 写入的还记录客户端自报的名称和版本），审核时显示；`provenance` 与 `source_tool` 写入后不能再通过更新修改（`provenance_immutable`）。
- MCP 工具声明标准的只读、破坏性、幂等和开放世界标注，作为客户端提示而非权限控制。

### 变更

- 近重复条目（相似度不低于 95% 但文字不同）进入待审区并带 `duplicate_candidate`，不再被拒绝；只有规范化后文字完全相同的才按重复拒绝。
- 审核卡和 `engram preview` 显示重复候选对应的旧条目、相似度和逐句差异。
- token 预算裁掉内容时，`get_resume_brief`、`get_recall` 和 `engram preview` 返回 `omitted`（条数、id、段名），文本形态的上下文末尾加一行说明。
- 按 id 读取（`get_knowledge_history`、`explore_knowledge`）会注明条目状态（`eligibility`），被取代的条目注明 `superseded_by`。
- MCP 说明和 setup 段落写明长期事实、明确日期和 `supersedes` 修订；setup 与 `doctor --fix` 刷新旧版默认段落并保留你的修改。
- `extract_session_insights` 和 `wrap_up_session` 在保存计数旁列出被跳过的候选及原因（`skipped_by_reason`）。
- `engram reconcile apply --commit --yes` 和 OpenClaw `MEMORY.md` 的经验都经过待审区并生成回执；旧版记忆迁移也受“读取其它 AI 工具文件”的关闭开关约束。

### 移除

- 移除未使用的内部函数 `ingest_extraction`。
- MCP `review_staging` 不再批准、拒绝或应用审查结果（见破坏性变更）。

### 修复

- **Claude Code 用户请重新运行 `engram setup`**，通过 `claude mcp add --scope user` 注册 Engram，不再使用未被读取的 `~/.claude/.mcp.json`，并可选择移除旧条目，详见 [Claude Code 配置](docs/integrations/claude-code.md)。
- 其它名称下的 Engram 条目（`piia-engram`，或任何启动 Engram 的命令）能被 doctor、status 和 dock 识别；setup 会把 `piia-engram` 条目迁移为 `engram`，不再另加一个服务器。
- setup 改写的客户端配置文件以原子方式写入；符号链接形式的配置保持为符号链接，在 macOS 和 Linux 上保留文件原有权限。
- Windows：其它进程短暂占用同一文件时写入不再失败，Engram 会在最多一秒内重试。
- JSON 备份（`export_engram`、`engram dock-export`）包含你的拒绝记录（只有哈希和元数据），`engram import` 会恢复它们；格式不对的记录会被跳过并计数。
- 字段类型不对（例如是列表）的拒绝记录会被跳过并计数，不再中断导出、导入或写入；本地文件里的这类记录也一样。
- Playbook 操作、执行计划和导入只接受普通文件 id，新增不覆盖已有手册，`get_daily_log` 只接受 `YYYY-MM-DD` 日期（`invalid_date`）。
- Playbook 导入使用加锁的独占插入，Windows 下 id 比较不区分大小写，只保留 `_index` 等实际内部文件名；导入失败只移除本次新增的正文。`_custom` 等安全旧 id 仍可读取、列出、审核，并包含在导出和备份中。
- 会话、每日日志和执行计划的路径保持在各自目录内，嵌套目录为链接时也一样。
- 会话保存、列表与摘要读取使用同一套文件名规则，兼容 `-session` 等安全的旧会话名。
- 原生导入在预览或执行任何变更前拒绝无效项目 id（`invalid_project_id`）。
- 涉及待审提案的 MCP 合并返回 `local_review_only`，不改动提案或已审核条目。
- MCP 来源的合并只修改经过版本校验的两个操作数，所有第三条目都不变，包括 `related_ids`。它们与被合并掉条目的链接保留，仍能按 id 读取。本地本人合并仍重映射未钉住条目的链接；两种来源都不改动钉住的第三条目。
- 合并、删除手册和恢复手册在提交锁内比对预期版本。
- 操作手册索引更新失败时恢复已有正文，不再移除它；原子字节写入会补齐短写，零进度时拒绝替换文件。
- `engram review` 在写入决定的同一把锁内比对你审核时的版本（`expected_version`），期间被改动的条目返回 `version_conflict`，不会被批准、拒绝或写入拒绝记录。
- 手册替换在审核锁内先持久记录目标与双方版本，再停用旧手册，包括旧库中两个版本都已批准且有效的情况。中断后只有记录的目标与版本仍一致，重放 `approve` 或同目标的 `supersede:<id>` 才会补完替换；无对应记录的其它已停用目标被拒绝。恢复先完成已停用正文的索引同步，再清除进行中记录。预览和预期版本检查仍然生效。
- 手册批准重试在审核锁内以正文为准协调索引的状态和层级，包括已经决定的条目，以及同目标 supersede 标记返回 `already_applied` 前的检查。`engram doctor` 只报告不一致而不改存储；`engram doctor --fix` 修复索引并解除已停用正文的固定。协调始终以正文为准，不删除任何正文。
- 读取信任边界不再写 `identity/trust_boundaries.json`；缺少的默认值只在内存中补齐。
- 读取知识（`get_lessons`、`get_decisions`、`get_playbooks` 等）只累加访问次数，不再刷新 `last_reviewed`，`get_stale_knowledge` 仍会列出你还没复习的条目；`last_reviewed` 只由你的确认和复习操作更新。
- doctor 的连接报告把服务启动描述为“不导入任何内容、不改动知识和身份内容”，不再称为“零写入”（读取仍会更新访问计数）。
- 所有项目的待审提案都会出现在 `engram review`、`engram review export`、`engram management` 和交互审核中，并显示 `project:<名称>` 作用域。
- 严格模式下 `manage_playbook(action="update")` 的回复是待审提案，不再回显整份提议的手册。
- `python -m piia_engram.setup_wizard` 不再因循环导入而失败。
- MCP server 记录连接客户端的日志行会去掉客户端名称里的控制字符并限制长度。
- setup 中关于预置最佳实践的中文提示改为与英文一致：审核确认后才会变为 verified。

## [4.21.2] - 2026-09-26

### 修复
- **你自己改过的指令文字会保留。** `engram setup` 和 `engram doctor --fix` 不再覆盖你在 `CLAUDE.md` / `AGENTS.md` 里改过的 Engram 段落（Cursor 的 `engram.mdc` 同理）；只有 Engram 各版本自带的原样文字才会更新，旧标记遗留的默认段落会合并成一段。
- **严格模式下的指令与严格模式一致。** 严格模式的库注入的文字是"只读 + 提案"，不再要求自动保存；doctor 会把旧的自动保存文字判为过期。
- **客户端 env 设置不会被 setup 清掉。** 重写客户端的 MCP 配置时，你加的 env 项（例如 `ENGRAM_APPROVAL`、`ENGRAM_RECONCILE`、审核队列上限）全部保留；严格模式的库会补上 `ENGRAM_APPROVAL=strict`。doctor 会列出客户端 env 块缺少的设置：Claude Desktop 和 Codex 只把这一块传给服务，不传你的环境变量。
- **`engram review apply` 的预览会显示已生效的项。** 已经生效的标记报为 `already_applied`，并给出 `pending` 合计；同一文件再执行一次不会再写新版本。
- **不带 `--fix` 的 `engram doctor` 对记忆库零写入。** 它以只读方式打开库。版本检查仍会联网，并可能写版本缓存；缓存改放用户缓存目录（可用 `ENGRAM_CACHE_DIR` 指定，`ENGRAM_NO_UPDATE_CHECK=1` 可关闭检查），不再放在库里。
- **导入的记忆保留全文。** 从记忆文件导入时，正文不再截到 500 字、摘要不再停在第一个换行：摘要取文件的 `description`（没有时取第一段），正文全部保留；确实需要截断时会在正文里标明。按旧摘要驳回过的记忆仍然保持驳回。

## [4.21.1] - 2026-09-26

### 变更（开启 `ENGRAM_APPROVAL=strict` 时）
- **AI 只提案，你来决定。** AI 通过 MCP 写入的经验、决策和操作手册都是待审提案；修改、批准、归档、合并、导入、改身份和关联、锚点检查，通过 MCP 一律拒绝，拒绝提示会指明该用的本地命令。
- **操作手册也是提案。** 待审的操作手册对 AI 不可见、不可执行；修改会生成一份完整的新提案，旧版在你批准前照常使用。待审最多 10 份（`ENGRAM_PLAYBOOK_QUEUE_MAX`），超出直接拒收，不会丢弃。
- **严格模式锁定。** 运行过严格模式的库会保持严格（`approval_mode.json`），即使环境变量丢失；只有 `engram review strict-marker --clear --operator <名字> --yes` 能解除。
- 严格模式下，服务端不再让 AI 自动写入或每次收尾；`wrap_up_session` 不保存项目快照；MCP `export_engram` 不导出待审提案。

### 新增
- 本地审核命令：`engram review export | apply | tombstone | untombstone | strict-marker`，以及 `engram playbook list --tier staging`。默认只预览；真正执行需要 `--operator <名字> --yes`，并写入审计记录。
- **驳回会一直有效。** 你用驳回标记驳回的提案会留下不含原文的记录；同样的内容（包括加了"教训："之类前缀的）从任何写入路径都会被拒绝（`rejected_before`），包括会话提取和后台对账。`engram review untombstone <id>` 可撤销驳回。

### 变更（所有模式）
- `telemetry_config.json` 里 `reconcile_authorized=false` 优先于 `ENGRAM_RECONCILE=1`；冲突会在启动时、审计日志和 doctor 中提示。
- 已退役的条目（不含版本快照）参与去重（`duplicate_retired`），恢复该条即可解除。与归档重复时返回里多了 `where` 和 `reason`。
- MCP `review_staging` 的批量操作可以批准或驳回待审操作手册。
- MCP 写入工具遇到被拒的写入，如实返回 JSON（含 `status`），不再显示"已记录"。
- 已下架的操作手册不能再修改或被合并，需先恢复。
- 每条审计记录新增 `mode`（`strict` 或 `default`）。doctor 会报告未收尾的驳回、严格锁定和对账冲突；MCP 服务启动时可能输出警告。
- **只读句柄绝不写入。** `Engram(read_only=True)` 拒绝写方法（`error: read_only`），也不再更新读取计数、使用事件和会话检查点。

### 保证范围
通过 MCP 工具的调用会被强制执行规则。本地命令的执行会记录操作人，事后可追溯。直接动 shell 或调用核心方法的操作，既拦不住也不会被记录。已锁定的库会一直保持严格，直到有人用带审计的命令解除；有 shell 权限的进程可以直接删掉锁定文件，审计历史里会显示模式发生了变化。

## [4.21.0] - 2026-09-24

### 变更
- **经验和决策的存储上限**（取代 4.20.2 的 200 条上限）：
  - 已审核、在用的记忆不会再因为"满了"被挪走。它们有一个硬上限（每类默认 1000 条）。到上限后，新记忆先进入待审队列，晋升其他记忆会被拒绝并返回 `capacity_full`，不写入任何内容。
  - 未审核的记忆（待审队列）有自己的名额（默认 100 条），并且至少保留 7 天，之后容量规则才可能把它们移入溢出归档。队列到达硬顶（默认 200 条）时，新的未审核记忆直接进入归档，回复里会明确说明（`placement: "archived"`）。
  - 退役的记忆（过时、被拒绝或软归档）在 30 天后移入归档；超过 100 条时会更早移入。
  - 每类 200 条现在是"建议整理"的提示线，不再是硬上限。所有上限都可以用环境变量调整：`ENGRAM_CAP_SOFT`、`ENGRAM_CAP_HARD`、`ENGRAM_REVIEW_QUEUE_MAX`、`ENGRAM_REVIEW_QUEUE_CEILING`、`ENGRAM_REVIEW_MIN_STAY_DAYS`、`ENGRAM_RETIRED_GRACE_DAYS`、`ENGRAM_RETIRED_MAX`。
  - 容量处理不再依赖能否读取版本链关系。正在写入的那一条仍然不会被挪走，本次写入要取代的那条决策也仍然保留。
- **版本历史放在归档里**：编辑一条记忆时，旧版本以 `<id>-prev-v<版本号>` 存进溢出归档，而不是留在活跃文件里。`get_knowledge_history`、决策历史和决策线索都会读取归档，历史保持完整。编辑历史快照仍返回 `snapshot_immutable`；编辑其他已归档条目会返回 `archived`，并提示先恢复。
- **未审核的修订不再遮盖它所修订的记忆**：修订被批准之前，原版照常出现在召回、会话恢复摘要和决策历史中。
- **导入与写入使用同一套规则**：不再按位置截断。超过队列硬顶的待审条目进入归档；如果导入会让已审核记忆超过硬上限，导入会被拒绝且不写入任何内容，除非运行 `engram import <文件> --apply --yes --allow-over-cap`（仅命令行）。覆盖导入会把被替换的本地条目移入归档，并保留本地的关系。备份里的归档部分也会导入；没有 id 的条目在重复导入同一文件时不会重复。导入在一次加锁操作里写完各部分；如果中途中断，再运行一次同样的导入即可完成。导入预览会显示将移入或直接放入归档的条目数。
- `update_knowledge` 的状态只接受 `active`、`outdated` 或 `rejected`。
- 相关经验的挑选会考虑所有可见的经验，而不只是最新的 200 条。

### 新增
- `engram retention plan [--json]`：只读查看已审核、待审、降级、退役各有多少条，归档按原因的计数，以及下一次写入会挪走哪些条目。`engram retention restore <id>` 把已归档的条目恢复回来（仍受硬上限和队列硬顶约束）。
- Dock 回收站也会列出已被移入归档的软归档条目，并可以恢复；版本快照不再出现在回收站里。
- `engram doctor` 和 MCP `doctor` 工具会报告上述计数、时间戳在未来的条目、归档中的残缺行以及中断的导入。健康报告把各类计数和归档并列显示，每周回顾会统计本周移入归档的数量。

### 修复
- 内部记账字段（如 `snapshot_of` 或容量相关的时间戳）不能再通过 MCP 写入内容设置。
- 读取不再等待正在进行的写入；此时跳过访问计数更新。
- 已在归档中的内容不会被再次捕获（未审核写入、MEMORY.md 导入、项目接入），对账只按完全相同的文本匹配归档条目。
- 批量写入中修订了本批刚归档的决策时，会保留修订关系。
- 编辑或合并某条记忆时，这条记忆本身不会被这次写入移入归档；编辑的回复会列出这次写入挪走的其他条目。批量结果会把直接放入归档的条目标为 `archived`。
- 被多次归档的条目读回时是最新状态；`backup-plan` 会统计归档中的残缺行；完整性检查把指向已归档条目的关系视为有效。
- 项目上下文只显示列表形式的技术栈和已知问题；分句时文件名、版本号和网址保持完整。
- `docs/trust.md` 说明了 "verified" 的含义。

## [4.20.2] - 2026-09-23

### 修复
- **知识上限处的溢出归档**：每类知识（lessons、decisions）最多保留 200 条活跃条目。被上限挤出活跃文件的条目现在移入只追加的溢出归档（`knowledge/overflow_archive/`），正在写入的那一条永远不会被挤出。归档先于活跃文件写入，保持记忆库的静态加密形态，从不改写已有记录，也不会被自动清理。
- **未审核条目先让位**：写入达到上限时，先移出 staging（未审核）条目，再动已审核条目；同一次批量调用（批量写入、笔记导入、会话提炼、配置与记忆对账、从其他工具导入）中较早写入的 staging 条目也一样。只有在没有可移出的 staging 条目时，才会移出已审核条目。同一次调用里再次出现刚被移出的相同条目时，按重复处理，不会再写一遍。
- **溢出可见**：发生归档时，写入结果带有 `overflow_archived_ids`，批量结果同样列出；`add_lesson`、`add_decision`、`memory_store` 的 MCP 回复、`engram reconcile apply` 的摘要和启动同步消息会说明移走了几条；每条被归档的条目都有一条只含 id 和原因的审计记录。
- **归档条目仍可取回**：`Engram.get_overflow_archived(kind, id)` 返回被归档的条目；`export_all` 在 `overflow_archive` 下包含归档内容；`backup-plan` 会列出归档文件。搜索、召回和列表调用仍只返回活跃条目，自动重新采集和对账导入会把已在归档中、仍为有效状态的内容视为已存在。
- **导入超出上限时改为归档而非截断**：从备份文件导入会使某类超过 200 条时，被挤出的条目（与以前一样按位置取最旧的）进入归档，导入的 JSON 结果如实报告写入和归档的条数。
- 召回中的 playbook 指针始终不超过 playbook 的预算份额（第一条指针也计入）；`context_preview` 以独立标签显示 playbook 桶。
- agent-transcripts 回退路径只接受末段为 `<uuid>/<same-uuid>.jsonl` 的精确形态；session id 只能由 `[A-Za-z0-9._-]` 组成（形近的 Unicode 字符会回退为时间戳 id）。
- 向量索引的 DDL 只来自固定的语句表，运行时不由数值拼接任何 SQL。
- 无法读取受保护条目集合时，上限处理一律保守跳过；本次写入即将取代的决策（无论自动检测还是显式指定）永远不会被移出。

## [4.20.0] - 2026-08-30

### 新增
- **Playbook 召回面（opt-in）**：`get_recall` 新增 `include_playbooks`（默认关闭）。开启后浮现第三个指针桶——近期 verified+active、项目可见的 playbook；仅元数据投影（id、标题、≤5 个触发提示、领域、≤240 字描述预览、版本、更新时间）；**完整 `steps` 永不进入任何召回载荷**（守卫测试钉死）。指针共享知识预算但有子上限：最多 2 条且 ≤25% 预算，lessons/decisions 保底容量（双向防饿死）。版本链经既有的类型无关折叠收敛到 HEAD；被取代快照与 staging 级 playbook 永不浮现；项目作用域 playbook 走后过滤尊重召回项目边界（lesson/decision 查询语义刻意不变）。
- **agent_context_pack 填充 playbook 槽位**：schema 里既有（此前硬编码为空）的 `context.playbooks` 槽位现经零写 recent reader 填充，遵守各角色的 `playbook_limit`；指针经净化+限长，绝不含 steps。
- **召回投影正确标注 playbook**：playbook 条目投影为 `type: "playbook"` 及指针字段，不再被误投影成空 summary 的 lesson。
- **真实面评测门**：`eval_recall` 支持 `surface: "get_recall"` 用例走真实召回载荷路径（旧 harness 只走原生 `search_knowledge`），含逐用例 `no_steps_leak` 断言；新增 3 例（指针浮现、默认关合同、跨项目隔离）——recall eval 11/11。

### 安全
- **共享 hardened transcript 读取器**（两个 Cursor 钩子——save 与 writeback）：transcript 路径必须（strict）解析落在白名单根内（payload workspace roots、owner 配置的 `ENGRAM_CURSOR_TRANSCRIPT_ROOTS`、或冻结的 `agent-transcripts` 路径形态）；符号链接/junction 逃逸一律 fail-closed 返回空摘要；只读 `.jsonl`；非 JSON 的畸形行跳过、绝不回显；单句柄限读（≤512KB 尾窗）。**破坏性变更**：白名单外的非标准 transcript 位置将得到空摘要——用 `ENGRAM_CURSOR_TRANSCRIPT_ROOTS` 迁移（发布说明已标注）。
- **session_id 写路径包含**：session id 在每个提取点净化为严格 `[A-Za-z0-9._-]` 字符集（≤128 字符），`save_agent_context` 再保险一次——构造的 id 无法逃出 `contexts/<tool>/` 目录。
- **向量索引 SQL 纪律**：嵌入维度只经唯一受审计 helper 进 DDL，每次 DDL 执行时对照**封闭** model→维度映射校验；未知 `ENGRAM_EMBED_MODEL` fail-closed（禁用向量层）而非静默回退插值；AST 绊线守卫任意值 SQL 插值，同时放行安全的 `?,?,?` 占位形态。
- **知识上限淘汰永不删版本链 HEAD**：200 行静默淘汰跳过任何带 supersedes 出边的 id（负控：上限处的 HEAD 连同其 lineage 存活）。完整的上限重设计留给 v4.21 保留策略轮。

### 明确推迟（有承诺）
- **历史保留策略（tombstone、剪枝、owner-OFF 策略、首跑 dry-run）**：按双评审结论切出为独立的 v4.21 设计轮——保留策略要么完整交付（tombstone 清单、崩溃协议、integrity/backup/export/counts 全面适配）要么不做；v4.20 只带上述最小 HEAD 保护防线。

## [4.19.1] - 2026-08-28

### 修复
v4.19.0 发布后终审发现的合同保真度缺口（全部由在 `main@ec4178d` 上验证为红的负控测试封印；收据本地留存）：
- **历史快照不可变**：更新被取代的快照 id（lesson/decision/playbook）现在返回 `snapshot_immutable` 拒绝，而不是改掉记录并嵌套出"快照的快照"（后者打穿星形版本拓扑）。
- **caller lineage 字段显式拒绝**（`lineage_fields_rejected`）：更新载荷里的 `version` / `snapshot_of` / `superseded_by` / `superseded_at` / `snapshot_version` / `supersedes` 直接中止更新——静默不再冒充成功。调用方面向的 `add_relation` 拒绝 `rel="supersedes"`（版本 lineage 只由修订原语生成）。
- **模糊去重命中绝不自动指认修订目标**：只有标题/摘要完全一致才填 `guidance.revision.target_id`；相似但不同的命中只给显式新建提示。
- **全零事件基线统一**："无父提交"哨兵与其余不可用基线一样走受控 merge-base 回退（显式 fetch + 祖先距离上界 + 无条件 HEAD 证据），封堵 v4.19 守卫加固的旁路。
- **加密存储零写**：未命中或 no-op 的知识更新不再重写存储文件（明文层 SkipWrite）——此前每个读形更新都会重加密并替换全部字节。
- **并发同秒快照 id 不再碰撞**：快照预留改用独占文件创建，同一 head 的并发修订无法共享一个 id（此前败者的清理可能删掉赢者的快照）。
- Playbook 修订在写锁内对活记录复核 CAS 与 no-op（锁外预读仅作参考）；竞争落败的 no-op 清掉自己的孤儿快照，绝不重复递增版本。
- `get_playbooks(mode="get")` 拒绝快照 id；`export_all` 只导出活跃 HEAD。
- `memory_store` 透传 `allow_similar_new` 并浮出 playbook 去重指引载荷；`get_knowledge_history` 增加 `total_body_size` + `pending_commit_ids` 和完整 playbook 正文字段。

## [4.19.0] - 2026-08-28

### 新增
- **统一知识修订闭环**：`add_lesson` / `add_decision` / `add_playbook` / `memory_store` / `update_knowledge` / `manage_playbook(update)` 汇入同一修订合同。内容变更自动保留旧正文为不可变快照（独立 id `{head}-prev-…`、`status=superseded`、`snapshot_version`）并递增惰性物化的数字 `version`；纯元数据变更（tier/status）不快照不递增。版本关系是内部生成的 `supersedes` 星形边——调用方永远无法写入 lineage 字段（验证为忽略/拒绝）——另有写入时环检测作为纵深防御。
- **修订指引取代静默吞没**：正文不同的去重拒绝现在携带 `likely_revision` 与结构化 `guidance`（精确的 `update_knowledge` 目标 id 与当前 `expected_version`，以及显式新建模式）。独立的 opt-in 参数 `allow_similar_new` 用于存入确实不同的相似条目（playbook 新条目 / lesson 关联条目），默认门强度不变。
- **乐观并发（CAS）修订**：`update_knowledge` / `update_lesson` / `update_decision` / `update_playbook` 接受 `expected_version`；过期预期返回 `version_conflict` 且零写入（锁内复核，两个并发修订恰好一个提交）。无任何变更的更新为 no-op（`revision_outcome: noop`）——不递增版本、不快照、不触碰时间戳。
- **`get_knowledge_history`（新核心 MCP 工具，第 19 个）**：lesson/decision/playbook 的显式修订历史读取——按 `snapshot_version` 新→旧枚举 supersedes 星形（遗留快照按 `superseded_at` 决胜），支持按精确版本号查找（未命中返回 `version_not_found`，绝不就近返回）、可选正文、并把崩溃遗留快照计为 `pending_commits` 而非历史。
- **发布守卫 merge-base 自愈**（`check_release_preflight.py`）：事件基线保持优先；当其不可读或不再是 HEAD 祖先（v4.18 发布链实测的 force-push 孤立）时，受控 `merge-base(origin/main, HEAD)` 回退恢复——显式 `git fetch origin main`、祖先距离上界（`--fallback-bound`，默认 100）、超界/无共同祖先/fetch 失败全部带诊断 fail-closed；回退模式无条件验证 HEAD final SemVer + 发布证据（封堵 `origin/main == HEAD` 旁路）。
- **canonical 计数补丁工件**（`check_canonical_counts.py --patch-output`）：全绿套件 + manifest 漂移时，门禁产出三个计数字段的 unified diff 供 review+apply（CI 中随 JUnit 一起上传）——人工应用前门禁保持红；红/空/畸形 JUnit 不产出补丁。

### 修复
- `update_playbook` 不再毁历史：修订先快照旧正文（文件 + superseded 索引项），playbook 版本链可像 lesson 一样追溯。
- `update_knowledge` MCP 文档字符串修正：正确声明 playbook 支持（实际早已分派）。
- 规避 playbook 修订中的同目录嵌套锁自死锁：快照写入移出头文件的锁定变更之外（同目录 JSON 写入共享一个锁文件串行）。

## [4.18.0] - 2026-08-27

### 新增
- **可选会话结束内容摘要 v2**（`hook_content_digest_v2`，默认关闭）：在新版本化偏好键下重新启用，激活公式严格（运行时门 ON + 字面 True；旧布尔键永不被查阅）。摘要管线由 20 用例攻击语料库加固（真实 transcript 信封、零宽/NFKC 同形字符键形态、跨 block/message 的跨行秘密对、7/8/9 字符短键边界、冻结转述集、三重截断边界、西里尔/希腊同形字符、三组交叉组合）——20/20 全绿。
- **攻击语料库作为一等工件**：`tests/fixtures/hook_digest_attack_corpus_v1.json` 以符号占位符存储（凭据形态符号存为片段数组，由 `scripts/eval_hook_digest.py` 运行时展开），跟踪文件不含字面凭据且 release sanitizer 持续扫描。
- **canonical 测试计数 CI 门禁**：固定的 ubuntu-latest / Python 3.12 job 运行真实全量套件并要求 collected/passed/skipped 与 `docs/public-facts.json` 完全一致；publish 在发布提交上复跑同一门禁。
- 冷启动上下文仅取 verified：staging 的 lessons/decisions/playbooks 不再出现在 `generate_context`/`quick_context`；tier 过滤下沉检索层。

### 修复
- **PII 形状项目哈希脱敏不再破坏 scope 过滤**：12-hex 项目哈希匹配中国手机号模式时被脱敏改写 source.project_id，导致 exact-scope 过滤排除项目自身的会话摘要。内部已验证项目标识现在原样保留，摘要正文仍过完整脱敏。这是确定性召回缺陷（PII 形状哈希 3/3 复现），非间歇性 flake。
- **项目身份三态机**：畸形 `.git` 文件（内容损坏/空/悬空 gitdir 目标）现在终止步进回退路径哈希身份，不再继续向上继承无关祖先仓库。只有真正缺失的 marker（ENOENT/ENOTDIR）继续向上；不可判定的（EACCES/EPERM/EIO/ELOOP/EBADF）全部关闭。
- 跨行秘密对：状态机读取归一化后的前一行（零宽/同形字符混淆键形态无法绕过配对），跨 block/message 边界持续，检测到对时同时移除键行和值行。
- 整体复扫在任何脱敏触发后永不返回原始摘要。
- memory-eval 失败现在报告逐 case 检查布尔值和子进程载荷（摘要保留 case 名称和检查，公开安全）。
- resume pack 确定性：包时钟可注入；冻结时钟全字典相等测试 + 真实时钟易变字段白名单测试。

## [4.17.2] - 2026-08-18

### 安全
- 从公开偏好白名单撤回 `hook_content_digest` 并关闭运行时门。底层实现仍保留但保持休眠，计划在 4.18 重新设计隐私模型；4.17.1 遗留值和手工编辑偏好均无法重新激活。本次变更不宣称物理删除了该功能。

### 修复
- 近期及冷启动 Playbook 召回现在同时要求 `status=active` 与 `tier=verified`，避免 staged Playbook 进入面向模型的启动上下文或占用近期条目预算。
- 项目身份发现现在将 `ELOOP`、`EBADF` 及其它 marker 探测/读取失败视为不可判定，立即回退到精确路径哈希身份，不再继续向上继承祖先仓库。
- 为每个缺口增加独立回归，并在修复前的 `v4.17.1@aec0328` 上验证为红。

## [4.17.1] - 2026-08-18

### 修复
可选内容摘要的终审阻断项（每项均有在修复前代码上验证为红的回归测试）：
- **真实 transcript 形态**：真实 Claude Code transcript 行同时带顶层 type 与 `message.content` 载荷；原解析器在真实 transcript 上读到 0 块。现在两种内容位置都被接受（嵌套仍要求 `role: assistant`）。
- **偏好可经公开 API 写入**：`hook_content_digest` 进入偏好白名单，`update_preferences`/`update_identity` 可开启（此前只能手改 JSON 文件）。
- **跨行秘密对**：键形态行后跟值行的组合在摘要拼装时被丢弃；提取输出守卫增加前句+当前句窗口扫描——单行模式此前对两行各自都不可见。
- **冷启动上下文仅取 verified**：staging 的 lessons/decisions 不再出现在 `generate_context`/`quick_context`；tier 过滤下沉到检索层，staging 条目也无法占用最新名额。

另：
- 项目身份步进改用显式 `stat`+errno 判别：仅真正缺失的 marker 继续向上；不可判定的 marker（EACCES/EPERM/EIO/...）终止步进回退路径哈希身份，绝不继承祖先仓库。 closes 随 Python 版本而异的漏洞（3.12 的 `is_dir` 传播 EACCES，3.13+ 吞掉并静默把不可读目录折叠进祖先仓库）。
- architecture 模块表行修复；4.17.0 的 CHANGELOG 条目附上本版本修复的摘要缺陷的诚实勘误。

## [4.17.0] - 2026-08-17

> **勘误（2026-08-18）：**下述内容摘要功能发布时存在三个缺陷，已在 4.17.1 修复——
> 摘要读取器读不出真实 transcript（合成形态解析器）；`hook_content_digest` 偏好
> 无法经公开 API 开启；跨行秘密对可进入 staging。默认仍为关闭，且 4.17.0 的公开
> 偏好 API 无法开启；但手工编辑 `preferences.json` 仍可能激活该路径，因此不能断言
> 不存在已开启部署。另：项目身份派生在不可读目录上不再崩溃（POSIX EACCES），已在
> 4.17.0 窗口内修复。

### 修复（4.17.0 内）
- 项目身份派生在 POSIX 不可读目录上不再抛异常（stat 的 EACCES 传播），由身份矩阵测试在非 root CI runner 上发现。


### 新增
- **可选的会话结束内容摘要**（`hook_content_digest`，默认关闭）：Claude Code stop hook 可将脱敏后的 assistant 文本节选送入知识提取，修复"纯元数据摘要永远过不了质量门槛"的结构性空转。仅采集 assistant 文本（用户消息与工具输入/输出永不采集）、冻结 transcript schema、有状态围栏/引用清洗、NFKC + 零宽归一化、组合脱敏、硬预算、整体复扫、落盘前输出守卫（命中即丢弃只记计数）、元数据化审计，以及覆盖混淆/跨边界形态的金丝雀套件。phase 1 残余风险见 PRIVACY.md。
- hook 端到端测试：真实 stop/start hook 入口以子进程进套件（此前仅反射与源码字符串 tripwire 把守）。
- 项目身份规则成为文档化契约（architecture.md）并附残余输入矩阵：现存文件/符号链接（活/断）、畸形 `.git`/`commondir`、大小写折叠、跨 cwd 稳定性、平台特有路径形态。
- `telemetry.log` 与 `beta_events.jsonl` 按同一大小上限轮转并进入存储足迹报告；`engram doctor --fix` 维护不再依赖足迹告警触发。

### 修复
- resume pack 顺序 flaky 根因修复：包时钟可注入（`contexts._utc_now_iso_seconds`），冻结时钟测试断言全字典相等，真实时钟测试白名单唯一易变字段。
- 备份清理在 mtime 平局下确定（名字内嵌时间戳破平）；升级备份版本解析不再折叠带连字符的 dev 版本（4.15.0-rc1 与 rc2）。
- memory-eval 失败现报告逐 case 检查布尔值与子进程载荷，而非裸 CalledProcessError。

## [4.16.0] - 2026-08-17

### 新增
- 嵌入式宿主门面（phase 1）：进程内宿主现在可以按契约（而不是版本字符串）准入本运行时。`piia_engram.embedded` 提供失败即关闭的握手（`require_compatible`）、对源码摘要可验证的无内容能力见证，以及零存储写入的有界任务上下文快照（仅关键词检索、公开等价投影）。契约、phase-1 边界与见证见 `docs/embedded-host-facade.md`。
- 门面表面由两个签入工件钉住并在 CI 验证：语义契约清单（`scripts/check_embedded_contract.py`）与随包能力见证（`docs/embedded/capability-witness.json`）；任何门面漂移都会让 CI 失败，直至显式更新，标识符变更必须伴随契约版本号提升。
- 运行时能力清单绑定门面标识符（`embedded_host_facade`、`embedded_task_context_snapshot`），两个兼容性平面保持一致。

## [4.15.0] - 2026-08-16

### 新增
- 面向嵌入方与宿主的运行时能力握手：`get_runtime_capabilities()`（schema `engram_runtime_capabilities.v1`）输出无内容的契约映射、能力码、MCP 面板计数和确定性指纹；`check_runtime_compatibility()` 与 `engram capabilities --json` 显式报告缺失能力码和契约不匹配，消费方可按能力门控而不是版本字符串。
- 幂等会话收尾：`wrap_up_session` 支持可选 `idempotency_key`，重试会重放已记录的操作状态而不是重复写入。新增核心工具 `get_wrap_up_session_status` 报告阶段级进度，包括中断后的 `stale_running` 仲裁。MCP 面板变为 58 总数 / 18 核心 / 40 高级。
- 存储自愈：`file_safety_ledger.jsonl` 与 `audit.log` 按大小上限轮转（`ENGRAM_LOG_MAX_MB`，默认 16 MB，保留一代 `.1`）；升级备份排除操作日志、同版本快照去重并封顶 3 个版本（`ENGRAM_UPGRADE_BACKUP_KEEP`）；瞬态运行时文件不再进入文件安全台账与滚动备份；`engram doctor` 增加只警告的存储足迹与激活状态报告，`--fix` 执行轮转/清理维护。
- 感知 git worktree 的项目身份：共享 git common-dir 的链接 worktree 归并为同一项目 id，父目录、嵌套仓库与相邻检出保持区分；旧路径哈希 id 以只读别名保留，不重写任何记录。
- Claude Code `SessionStart` 钩子执行与 MCP 路径相同的幂等 bootstrap；`Stop` 钩子改为调用真实的核心提取 API（`force_staging=True`，无人监督的写回一律落入 staging 待审），并在会话结束保存后刷新 `quick_context.md`；`engram setup` 收尾时给出明确的激活承诺与 doctor 检查提示。

### 修复
- MCP stdio 收尾卡顿：后台启动 reconcile 不再与常规写入争抢操作锁。
- Claude Code `Stop` 钩子调用了不存在的核心方法（`wrap_up_session`），导致每个实质性会话都静默跳过结构化提取；现改为调用 `extract_session_insights` 并在失败时留下可诊断痕迹。
- 澄清匿名活动遥测窗口；`engram setup` 工具计数改为从能力组派生，不再硬编码。

## [4.14.1] - 2026-08-05

### 修复
- 将 `mcp` 依赖锁定在 1.x（`mcp>=1.0,<2`）：mcp 2.0.0 移除了 Engram MCP 服务器启动时导入的模块，导致全新安装无法启动 `piia-engram-mcp`。新安装现在会自动解析到兼容的 mcp 1.x。如果现有安装已遇到此问题，运行 `pip install "mcp>=1.0,<2"` 或 `pip install -U piia-engram` 升级即可。

## [4.14.0] - 2026-07-10

### 新增
- Canonical product boundary 契约与守卫：公开包 root、可选扩展、工具面、导出面、公开文档、release evidence 和 publish allowlist 现在共用 `docs/public-facts.json` 中的机器可读边界。
- LIVE_SMOKE 可靠性与证据完整性工具：run record 现在保留 failure class、有边界的元数据、已校验的聚合证据和 append-only 本地历史，同时不暴露原始记忆正文、本地路径、凭据或 transcript。
- Longitudinal real-use evidence evaluator：本地采集与报告工具可以随时间跟踪 first-value evidence，并明确区分真实使用积累、synthetic checks 与 operational checks。

### 变更
- `search_knowledge` 现在通过薄 application service 供 CLI 与 MCP adapter 共用，在保持协议边界的同时维持行为一致性。
- Provenance 与 trust 语义收敛到 canonical helper：覆盖 source agent、confirmation source、trust projection、freshness 和 recall 可见 provenance；不安全标签和凭据形态 identifier 会 fail closed。
- Public facts 与测试收集改用确定性、隔离的环境 profile，并继续冻结 MCP 工具面为 57 个：17 个核心、40 个高级。

### 修复
- Product-boundary 与 release-surface guard 的诊断现在只报告规则码、文件和行号，不回显 private-looking path 或 unsafe public term 的匹配正文。
- Public fact sync 封住了 `PYTHONPATH`、pytest plugin autoload 和宿主真实 Engram store 对测试收集的环境漂移。
- Synthetic nested memory-eval validation 已收紧，避免 aggregate verdict 夸大 readiness。

### 文档
- 公开文档继续保持 remote telemetry 和 feedback 为独立显式 opt-in，默认仍关闭。
- First-value 与 longitudinal evidence 文案保持克制：local first-value collection 只有在客户端重启后才开始积累；synthetic 或 operational evidence 不能替代 real-use longitudinal readiness 验证。

## [4.13.0] - 2026-07-06

### 新增
- Continuity runtime contracts：session-end closeout 现在记录有边界、可观察的元数据，同时把较重的 reconcile 保持为显式维护路径。
- Agent context pack：调用方可以请求按角色裁剪、只读、带来源元数据和隐私安全 omission signals 的上下文包，供 subagent 和 orchestrator 使用。
- Anchor/LIVE_SMOKE evidence workflow：本地聚合证据可以被验证、打包并渲染成 owner-reviewed draft，但不会自动公开发布。

### 修复
- Wrap-up diagnostics 现在区分 MCP tool-boundary timeout 与本地 daily log 写入成功后的边界超时。
- Archived context 与 evidence validation 路径加固，能拒绝 malformed、overclaiming 或 private-looking evidence。

### 文档
- 新增 PR #40 review map，并明确 live PR state、checks、commit counts 必须从 `gh` 读取，而不是依赖持久文档快照。

## [4.12.0] - 2026-06-23

### 修复
- Playbook 写入改为原子操作：body 文件与共享索引在同一把锁内提交，部分失败自动回滚。
- Playbook 访问计数在文件锁内递增，修复并发读丢失增量的竞态。
- `save_execution_plan` 不再覆盖进行中的步骤状态——二次保存会与已有步骤进度合并，而非替换。
- Watcher 文件状态持久化改用深合并 + 单调水位线，防止并发扫描静默丢失 sibling 文件条目。
- Web reader SSRF 防御增加 DNS 解析检查，阻断 A 记录指向内网 IP 的域名（DNS 重绑定防御）；重定向跳转后再次校验 private-IP 黑名单。
- Staging 层级知识条目被排除出关系面——`add_relation` 不再接受未验证条目作为端点。
- `_update_json` 并发写导致的 JSON 损坏现以 fail-closed 处理，而非静默继续。
- 跨进程文件锁通过 `portalocker` 在所有可变存储上加固。
- 时区处理全面统一为 UTC。

## [4.11.0] - 2026-06-22

### 新增
- 包内自足网页 reader：`read_web_content` 现在无需外部边车即可提取正文。装 `pip install "piia-engram[reader]"` 即用。本地边车运行时优先用边车（YouTube 字幕、B 站、公众号等），否则降级到内置 reader 处理标准网页，再不行返回可操作的安装提示。

## [4.10.0] - 2026-06-22

> 注：4.10.0 已在 GitHub 打 tag，但未发布到 PyPI；其改动随 4.11.0 一并发到 PyPI。

### 新增
- 泄漏守卫扩展到全盘路径检测（任何 `X:\...` 模式）及 `cfut_`、`ARK_API_KEY`、PyPI token 形态。
- MCP `search_knowledge` 结果在协议边界施加体量上限——防止超大载荷淹没客户端上下文窗口。
- 知识写入时语义近重复 surfacing——新增经验/决策时若已有语义近似条目，会返回警告而非静默丢弃或合并。

### 修复
- `hf_` token 模式扫描器 ↔ sensitivity 配置漂移修复；新增全厂商平价守卫。
- `cli_commands` ↔ `setup_wizard` 循环引入已断开。

## [4.9.1] - 2026-06-20

### 修复
- 冷启动现在能经 `get_user_context` 兑现"它已经懂我"：自动导入你的 CLAUDE.md / AGENTS.md 规则原本在该工具上被静默挡死——一个非空的"未设置身份"占位串遮住了它的触发条件——导致全新用户拿到的是通用占位提示、而非导入的偏好。现已在首次调用时正常导入，与 `get_resume_brief` 一致。

## [4.9.0] - 2026-06-20

### 新增
- 升级前自动备份：当你的记忆库首次在更新版本的 Engram 下打开时，Engram 会在任何 schema 迁移发生**之前**，把你的数据——经验、身份、Playbook、项目上下文——快照到 `backups/engram-<版本>-<时间戳>/`，这样升级永远不会悄悄丢失或损坏你不可再生的记忆。只保留最近 5 份，每个版本最多触发一次，尽力而为：失败只告警、绝不阻断——除非确有待执行的 schema 迁移，这时它会停下来让你先清理磁盘，而不是无保护地迁移。设 `ENGRAM_NO_AUTO_BACKUP=1` 可关闭。
- Dock GUI 设置页：切换界面语言（中文 / English），一眼看到记忆库的治理 + 遥测状态（只读）。
- Dock GUI 规则与权限页：只读查看你的治理规则和各调用方权限档案。
- `engram dock-playbooks`：Dock GUI playbook 列表的命令行版，与 HTTP 路由共享同一核心。

## [4.8.0] - 2026-06-20

### 新增
- Engram Dock——本地浏览器 GUI。`engram serve --ui` 打开一个仅本地（127.0.0.1）的网页界面来管理你的记忆，不用敲命令：查看/编辑/归档经验与决策（支持批量归档 + 回收站一键恢复）、浏览 Playbook、看记忆库实时概览、一键拿到跨工具「接续」上下文粘到你正在用的 AI 工具里。安装：`pip install "piia-engram[ui]"`。

### 安全
- Dock GUI 安全优先：只绑 127.0.0.1（永不上网），用一次性启动令牌换服务端会话（HttpOnly + SameSite=Strict cookie），对 Host 头做白名单（防 DNS 重绑定），每次写操作都要 Origin + CSRF 令牌，响应无 CORS、带 `no-store` 和 `nosniff`，且永不把记忆库路径发给浏览器。读取零写；被拒绝的写不会打开可写库。

## [4.7.0] - 2026-06-19

### 新增
- 存在感闭环——Engram 每次起作用都可见。保存经验/决策/手册会返回品牌化、带信任层级的确认；`recall` 顶部多一行品牌化信任抬头（`[Engram Recall] N memories · X fresh · Y stale`，只用能证实的新鲜度计数，绝不假装 "verified"）；跨会话简报以 `[Engram] Resumed N memories from <项目> · last session <时间>` 开头。
- 周复盘：新命令 `engram weekly [--json]` 输出过去 7 天的 ≤10 行摘要——新增 lessons/decisions/playbooks 计数、top 领域、画像成长、待审积压，以及一条值得"重现"的旧记忆（确定性挑选，非随机）。SessionStart 每周一次、可忽略的提示提醒你它的存在。

### 修复
- 读取/拒绝写边界：被拒绝的只读外部调用不再产生任何附带写盘（例如 session checkpoint）；新的周复盘读取严格零写。

## [4.6.2] - 2026-06-19

### 新增
- 依赖后继检测：当一条仓库事实的依赖锚点因为该依赖被已知后继取代而失效（例如 `jest` → `vitest`），召回现在会以提示（`superseded_by`）的形式给出这次迁移，而不只是一个"失效"——已不成立的旧事实照常退回未确认的猜测，但你会同时拿到一个"去重新接入后继"的指引。映射是精选且保守的（仅高置信的测试框架迁移），且一旦该事实被重新验证，提示会自动清除。

## [4.6.1] - 2026-06-19

### 新增
- opt-in、content-blind 的首价值漏斗遥测：一个可选的本地信号，把你在 onboard → 可信召回 漏斗里**走到哪一步**（扫描/候选/接受/可信召回/跨工具召回）记成粗粒度的桶——绝不记**你记忆里有什么**。默认关、纯本地（本期不外发任何数据），并**绝对尊重** `DO_NOT_TRACK` / `NO_TELEMETRY`。绝不记录内容、文件名、路径、id、错误原文、持久标识，也**绝不记工具对**。新增 `engram telemetry funnel` 让你看自己的本地漏斗；详见 [docs/telemetry-privacy.md](docs/telemetry-privacy.md)。

## [4.6.0] - 2026-06-18

### 新增
- Dock owner 控制台质量面：新增 4 个本地、owner 运行的命令，供桌面客户端驱动。`engram dock-quality` 和 `engram dock-governance` 是零写汇总——知识质量计数 + 下一条审核 lane，以及治理就绪度 + 各客户端设置覆盖。`engram dock-review-queue` 按 lane 列出待审条目。`engram dock-quality-action` 执行单条 owner 确认动作（validate / promote / archive）：默认只预览，加 `--yes` 才写；promote 只作用于 staging 条目；archive 可恢复。四个命令都只返回元数据——不含标题、正文、推理或路径。

## [4.5.1] - 2026-06-18

### 修复
- `engram recall` 现在会为每条仓库支撑的事实显示 owner 信任块——为什么可信、它的锚点、上次验证时间、衰减策略——让"可信召回"这一首次价值在命令行就能看到，而不只在 MCP 客户端里。加 `--no-trust` 可隐藏。

### 新增
- 批量接受：`engram onboard-accept --all` 一条命令接受当前仓库的全部 staging 候选。默认先预览（会接受多少条、因锚点失效拒绝多少条、作为跨仓库跳过多少条），加 `--yes` 才写入。每条仍逐一对锚点校验，因此批次可部分成功，且绝不接受别的仓库的候选。

## [4.5.0] - 2026-06-18

### 新增
- onboard-repo 首次价值路径：`onboard_repo` 扫描本地仓库，生成带仓库 provenance 的 staging 候选知识；owner 再通过 `onboard_accept` / `accept_onboard_candidate` 接受候选，已接受的仓库事实可在 private-self owner recall 中带着 trust 信号返回。
- CLI 与 MCP 外壳：本地 CLI 支持扫描与接受流程，高级 owner-only MCP 面新增 `onboard_repo` 与 `onboard_accept`，默认 Tier-1 工具集保持不变。
- 验收证明目标：scan -> staging candidate -> owner accept -> trusted recall 的确认流程面向代表性仓库设计为 <=10 分钟内完成。

### 修复
- `accept_onboard_candidate` 现在会拒绝推广 `anchor_project_id` 与目标仓库解析出的 project id 不一致的候选，并保留其 staging 状态，避免跨仓库 provenance 被误信任。

## [4.4.0] - 2026-06-18

### 新增
- 来源感知的新鲜度：`compute_freshness` 现在先读每条知识的来源，再据此选择衰减策略。人工确认的事实仍走时间衰减；测试/锚点确认的事实是触发式的，不再受时钟驱动而变 stale。公开的 4 态 `freshness_status` 不变；来源感知以附加信号 `skip_decay` / `decay_policy` 叠加，由衰减、刷新、stale 呈现等路径遵守。
- owner 确认盖章：`confirm_knowledge` 记录显式确认来源（human、test 或 anchor）。agent 无法自证；每条写入路径都会剥离信任字段。
- 锚点读时校验器（`check_anchors`，owner 触发）：把一条事实绑定到仓库里可观察的锚点（某个依赖或文件），以项目的 git-remote 身份解析。锚点被判失效（依赖没了）时，把这条事实降回 guess（tier→staging、清除确认、保留 invalid 锚点状态作为证据）；查不出结果（unresolvable）则只回退到时间衰减，所以“查不了”不会被当成“它没了”。降级是单向的：依赖回来也不自动恢复信任，需刻意重新确认。

## [4.3.0] - 2026-06-17

### 安全
- 加固私有路径脱敏（更广的模式覆盖），并清除 fixture/代码中泄漏的本地路径。
- worker 反馈载荷改为服务端校验，并守护公开 worker 配置，避免 Cloudflare worker 配置泄漏。
- 收窄可信本地（trusted-local）写入：可信本地 agent 仍可直接写入低风险的新经验/决策，但高影响操作（改身份、覆盖既有知识、改关系）改为需 owner review。

### 新增
- `doctor` 与状态报告中可选地呈现治理状态。
- 知识的系统派生 provenance/标注元数据，并在 recall/staging/review 间打通标注验证闭环（标注由系统派生、仅作参考，agent 无法自设）。
- 经验版本快照（知识版本链），编辑时保留历史。
- Dock M1：只读的后端状态契约（`dock-status`）——零写、仅元数据。

## [4.2.0] - 2026-06-15

### 新增
- **只读零写入存储模式。** `Engram(read_only=True)` 现在保证真正的零写打开：
  字段迁移、信任边界回填、会话戳、更新提醒全部被抑制，客户端可以零副作用地
  读取存储。`engram preview --read-only` 在此保证下渲染记忆透视报告。
- **面向本地桌面客户端的只读 CLI。** 一组零写命令，用于拉取可直接粘贴的上下文
  而不改动存储：`dock-resume`（接续简报）、`dock-search`（关键词搜索）、
  `dock-list`（列出全部活跃经验/决策，供「我的记忆」一次性浏览）、
  `dock-portrait`（完整样式的用户画像 HTML）、`dock-archived`（列出已归档条目）、
  `dock-get-lang`（读取 owner 当前语言）；另有 `dock-export` 提供一键完整备份
  （会写出备份文件）。
- **从本地客户端管理 owner 知识。** `dock-onboard-scan` / `dock-onboard-commit`
  从粘贴文本或选定的项目文件夹（最近 git 提交 + README）提取经验/决策候选，
  供 owner 确认、可编辑后导入；`dock-update` 编辑条目内容；`dock-archive` /
  `dock-restore` 可逆地归档与恢复条目。
- **更丰富的用户画像 HTML。** 画像新增工作风格、知识构成、协作工具、"已陪伴
  N 天"，以及点击展开查看完整经验/决策内容的下钻。
- **Owner 语言切换。** `dock-set-lang` 写入 profile 的语言（zh/en），桌面客户端
  可一处切换自身界面与 Engram 的画像、隐私预览、CLI 输出的语言。

### 修复
- 加固 `read_only`，堵住若干惰性写入路径（字段迁移、原子写、信任边界回填），
  确保只读打开真正无副作用。
- pre-commit hook 现在选用可用的 Python 解释器，而不是 Windows Store 占位入口。

## [4.1.0] - 2026-06-12

### 新增
- **决策冲突治理。** 冲突检测在 `doctor`、上下文组装与召回三处收敛为同一套
  阈值；版本演进链（supersedes 关系）不再被误报为冲突。新增 owner 专用 CLI：
  `engram conflicts list [--json]` 只读视图，以及 `engram conflicts resolve
  --action supersede|archive|dismiss`（默认只预览；落盘需 `--commit --yes`）。
  `doctor` 现在给出最值得处理的冲突对样本（含 id 与分数），dismiss 抑制记录
  随原生导入导出一并迁移。
- **MCP 工具面 capability modes。** `ENGRAM_TOOLS` 在 `core` / `all` 之外
  支持按能力组合（`knowledge`、`governance`、`admin`、`integrations`，
  `+` 号拼接）；未知 token 安全回退到 core 并给出双语警告。`engram setup`
  新增工具面选择器（全部 53 / 仅核心 17 / 核心+知识库）——写入的默认值保持
  不变——`doctor` 会显示当前生效模式。指南见
  [docs/operator-mcp-cheatsheet.md](docs/operator-mcp-cheatsheet.md)。
- **`engram preview`（记忆透视 Memory Lens）。** 本地双语 HTML 报告，
  展示模拟 AI 调用方会收到的完整内容——身份卡、注入上下文，以及每条内容
  背后的治理决策。
- **供应链可验证性。** 发布流水线现在为发布的 wheel/sdist 产物生成 SBOM
  与 GitHub artifact attestations。自行验证方法见
  [docs/supply-chain.zh-CN.md](docs/supply-chain.zh-CN.md)
  （[English](docs/supply-chain.md)）。

### 修复
- 清零随 v4.0.0 发布带出的文档漂移（过期工具数与版本头），并让漂移守卫
  登记式排查既往漂移模式，确保同类回归无法再次发布。

### 文档
- README 新增 CI/守卫状态徽章与"自行验证"路径，链接公开守卫脚本与
  release-evidence 索引。

## [4.0.0] - 2026-06-11

### 变更
- **破坏性：MCP 工具面从 87 个合并为 53 个。** 相关操作族合并为带
  `mode`/`action` 选择器的单一工具；旧名在同一版本中直接移除（不设过渡别名）。
  默认加载的 17 个 Tier-1 核心工具保持不变。要点：身份读取 →
  `get_identity_facets`；Playbook 读取 → `get_playbooks`（`mode`）；Playbook
  管理 → `manage_playbook`；执行 → `playbook_execution`；staging 评审 →
  `review_staging`；知识关系 → `manage_relation`；关联探索 →
  `explore_knowledge`；决策线程并入 `get_decisions`（`thread_seed_id=` /
  `history_question=`）；画像 → `user_portrait`；调用方信任 →
  `manage_caller_trust`；OpenClaw 导入导出并入 `export_engram` /
  `import_engram`（`format="openclaw"`）；批量写入并入
  `memory_store`（`items_json=`）。完整老名 → 新调用映射与行为说明见
  [docs/migration-v4.zh-CN.md](docs/migration-v4.zh-CN.md)。
- **破坏性：旧 Playbook 作用域迁移移出 MCP**，改为 owner 专用本地 CLI：
  `engram playbook scope classify|apply|rollback|queue|resolve`（默认只预览；
  落盘需 `--apply --yes`）。
- **staging 评审门收紧**——`review_staging` 对包括 `list` 在内的所有 action
  先过写入门（旧 `list_pending_staging` 是只读类）；read-only-external 调用方
  现在连 `list` 也会被拒。owner 与 trusted-local 调用方不受影响。

### 文档
- 新增迁移指南 [docs/migration-v4.zh-CN.md](docs/migration-v4.zh-CN.md)；双语 README、
  用户指南、架构文档、operator 速查表、工具面分析与注册表元数据中的工具表格
  与数量全部刷新。

## [3.56.0] - 2026-06-11

### 新增
- **Claude Code Watcher 适配器**——通用 Watcher 现在可以从磁盘转录
  （`~/.claude/projects/`）捕获 Claude Code 会话。当 Claude 设置中已接线
  Engram Stop hook 时适配器自动让位，hook 用户绝不会被重复捕获；它只作为
  未接 hook 环境的兜底通道。
- **setup 内置增强检索开关**——`engram setup` 新增可选步骤，一键启用 hybrid
  检索（关键词 + 全文 + 语义向量）：提供 `[vector]` 依赖安装选项，把
  `ENGRAM_SEARCH=hybrid` 写入已检测 AI 客户端的 MCP 配置，并在 setup 收尾
  构建索引。重跑 setup 不再静默丢失客户端配置里已启用的 `ENGRAM_SEARCH`。
  hybrid 仍为默认关闭、自愿开启。

### 修复
- **Hook 失败不再静默**——Claude Code 和 Cursor 各 hook（停止保存、压缩吸收、
  续接简报注入、写回）依旧绝不阻塞宿主工具，但被吞掉的失败现在会在
  `<ENGRAM_DIR>/logs/hooks.log` 留下一行痕迹（有大小上限），与 Watcher 已有的
  `watcher.log` 可观测性对齐。

### 文档
- 混合检索现在可以从 README 和用户指南发现
  （`pip install "piia-engram[vector]"` + `ENGRAM_SEARCH=hybrid`），并新增
  混合检索指南的中文版。
- `docs/architecture.md` 追平 v3.55：新增"捕获通道"章节，记录 `hooks/` 与
  `watcher/` 两个子包及其契约；模块表更新到 v3.55 巨石拆分后的形态
  （`knowledge_ops` / `playbooks` / `tools_registry` / `doctor` /
  `cli_commands` / `search_index`）。

### 变更
- **Watcher 增量捕获**——Watcher 的检查点现在只携带上次成功保存之后新增的
  对话轮次（状态文件按文件记录字节 offset），不再每次重发整个转录的重叠
  尾部。长会话的 context 日志不再堆积重复内容。已有 Watcher 状态自动迁移；
  转录被重写/轮转时检测到并从头重读；写到一半的末行绝不消费（等写完整再收）。
- **内部结构重组（API 无变化）**——三个最大的模块按职责拆分以提升可维护性：
  `core.py` 拆出 `playbooks.py` / `tools_registry.py` / `knowledge_ops.py`
  mixin；`setup_wizard.py` 拆出 `doctor.py` / `cli_commands.py`；
  `mcp_server.py` 拆出五个 `mcp_tools_*.py` 模块。所有公开入口、MCP 工具面
  （87 个工具）与导入路径均保持不变。

## [3.55.0] - 2026-06-10

### 新增
- **通用会话 Watcher**（`piia_engram.watcher`）——后台轮询器，为不支持 hooks 的
  AI 工具自动捕获会话到 Engram contexts。内置 Codex 适配器（解析 rollout JSONL
  转录）。水位线增量扫描、按文件防抖、首跑不回灌历史、只写 contexts（绝不触碰
  知识库）。
- **一键自启安装**——`engram watcher install` 在 Windows 上配置按用户登录自启
  （启动文件夹快捷方式 + 无控制台启动器；无需管理员权限）。配套子命令：
  `start`、`status`、`uninstall`、`once`。非 Windows 平台输出 cron/systemd 指引。
- **历史召回触发规则**——四个支持工具的指令片段现在会告诉模型：用户问起历史
  对话时调用 `get_recent_context`。

### 修复
- **PyPI 发布门禁解堵**——v3.54.0 的 PyPI 发布被拦截：公开边界清理移除了
  `release-evidence/` 跟踪，而 CI 发布门禁仍依赖它。证据文件以"纯标记声明"
  形式重新跟踪（不含内部测试数或扫描明细）；详细记录留在本地。v3.54.0 从未
  发布到 PyPI，其变更随本版本一起发布。

## [3.54.0] - 2026-06-10

### 新增
- **Cursor 会话 hooks**——`sessionStart` 时自动注入续接摘要，`stop` 时自动保存会话上下文。
  适配 Cursor 真实协议（环境变量传输 `CURSOR_TRANSCRIPT_PATH` / `CURSOR_PROJECT_DIR`；
  stdin 为空）。带角色前缀的富转录提取、超长文件尾部读取、按会话 UUID 防抖、优雅降级到
  每日最小检查点。36 个新测试。
- **冷启动 Playbook 触发匹配**——`get_user_context` 现在在用户提示词命中触发关键词时
  自动浮现相关 playbook，无需手动查找。
- **推送后 GitHub 状态探针**（`scripts/post_push_closeout.py`）——只读
  `--github-status` 模式，push 后检查 CI / 发布状态但不触发任何操作。

### 修复
- **P0 安全：信任字段夹带漏洞关闭**——MCP 入口层现在剥离调用方自带的 `tier`、
  `approval_status` 字段；信任文档对齐。
- **并发压力测试诚实化**——Windows 锁超时偶发误判改为"无静默丢失"契约。
- **解密失败显示安全**——`ENGRAM_SECRET` 错误或缺失时，读取路径返回用户可见占位符
  而非抛异常。

### 变更
- **公开内容边界强制执行**——55 个内部文件（发布证据、runbook、计划、设计文档）
  从 git 跟踪移除并 gitignore。
- **`proposed_only` 写策略改名为 `direct_write`**，标签诚实化。

## [3.53.0] - 2026-06-08

### 新增
- **诚实头对头对比文**（`docs/honest-comparison.md` + `.zh-CN.md`）——中英双语叙事版
  对比 vs mem0、Basic Memory、ByteRover。每条竞品声明标日期、脚注竞品自己的公开文档
  （快照 2026-06-08）。含"对方赢在哪"、"我们更弱的地方"和诚实选型指南。
  为 `docs/comparison.md` 的配套深度版。

### 变更
- **定位重写（README 第一屏）**——以治理开头（"看得见、可改可删、可覆盖"），连续性退为
  底座。诚实纠偏：从所有公开文案、元数据、守卫测试中移除过度承诺用语（"只记你确认过的"
  "记什么由你说了算"等）。
- **已发布元数据诚实纠偏**——`.mcp/server.json`、`pyproject.toml`、
  `.claude-plugin/plugin.json`、`.cursor-plugin/plugin.json` 描述改为诚实能力框架
  （"AI 建议；高风险先等你审查；全部可见可逆"）。
- **守卫测试反转**——`test_public_positioning.py` 现断言诚实措辞，禁止过度承诺短语。
- **许可证从 Apache-2.0 变更为 AGPL-3.0-or-later。** 开源核心仍是可自由使用、
  修改、自部署的自由软件；联网或托管形式的再分发须以相同许可证开放对应源代码
  （AGPL 第 13 条）。3.52.0 及更早版本仍为 Apache-2.0，本变更自后续版本起生效。

## [3.52.0] - 2026-06-08

### 新增
- **新写入按风险分级的审批门（N3）**：新写入的经验/决策会先做风险评估。低/中风险
  条目自动吸收为 `verified`（approved，写审计），下次会话立即可用；只有高风险条目
  （凭证、shell 命令、权限规则、MCP 配置）才进 staging 待人工审。无人监督的回写钩子
  （如 Cursor）无论如何强制 staging，LLM 自动提取的条目不能自标 `verified`，
  调用方显式 pin 的 tier 会被尊重。`get_resume_brief` 在 handoff 顶部浮现
  `pending_review` 计数（含高风险条数）。
- **空库首次连接自动引导（auto-bootstrap）**：对空库的首次 `get_user_context` /
  `get_resume_brief` 会只读扫描已有规则文件（CLAUDE.md / AGENTS.md / .cursorrules）
  并导入，省掉一步手动设置。通过 `.bootstrap_done` 哨兵保证最多执行一次。
- **setup 语言选择**：`engram setup` 现在以数字选项的 中文 / English 语言选择开场，
  向导全程渲染双语文案，不跟随系统 locale。
- **Context Governance 提案型能力**：新增本地 proposal-only 的上下文治理辅助能力，
  覆盖 context usage report、role-scoped recall、Safe Context / Lockdown
  转换、freshness / conflict 提案、上下文压缩 replay packet，以及外部证据页面草稿。
  这些能力不会发布、push、tag、修改已存知识，也不会自动执行归档决策。
- **Context Governance 预览入口**：新增 advanced MCP 工具
  `preview_context_governance`，作为 safe-context、freshness/conflict、replay
  和 evidence 提案的统一 owner-gated 预览入口。

### 变更
- **setup 外部配置默认改为"确认后写入"**：`engram setup` 现在会检测受支持的客户端、
  列出将要修改的具体配置文件路径，并仅在一次按键确认后才写入 MCP 连接（每次写前先备份）。
  选"否"则一字不改。`--apply-external-config` 保留为跳过确认的非交互 / CI 路径。
- **公开信任叙事对齐新行为**：README（中英）、SECURITY、trust 文档和双语 quickstart
  现在如实描述"确认后写入"的外部配置流程与按风险分级的审批模型，同时保留真正成立的
  保证（写前备份、拒绝=零改动、ledger 路径脱敏、高风险仍需人工批准）。
- **MCP 工具面语义收口**：在公开文档、技能引用、Glama 元数据、CLI help 和 MCP
  docstring 中统一说明：Tier-1 / core 表示"高频入口、节省上下文预算"，不等于
  "只读安全集合"。owner export、owner/admin、可选本地集成、internal/dogfood
  和 legacy maintenance 工具面现在都有明确标注。

### 修复
- **工具面漂移保护**：新增测试锁定 owner/export 与 owner/admin schema 标记、
  `get_identity_card` 的 core-but-export 分类、本地工具图谱分类，以及 legacy
  Playbook 维护工具分类。
- **公开事实刷新**：当前本地事实更新为 3045 passed、2 skipped、3047 collected，
  MCP 工具数为 87 个（17 core / 70 advanced）。

## [3.51.2] - 2026-06-06

### 变更
- **Playbook 被动引用契约**：将已保存 Playbook 归一化为带版本的结构契约，
  保留 pitfalls / preconditions 等 prose 字段，暴露执行 outcome 汇总，
  增加可选 `required_tools` 工具依赖声明，并把 MCP `usage_policy` 运行时提示
  扩展到 `search_knowledge` 命中的 Playbook，让主复用路径保持治理语义。
- **Playbook 与工具图谱桥接**：Playbook 现在可用 canonical `required_tools`
  元数据声明本地工具需求，同时保留 `tool_refs` 作为输入别名。
  `prepare_playbook_execution` 会在运行时通过工具图谱解析可用性，返回
  `resolved_tools`、`tools_ready` 和 `missing_tools`，但不会把本机绝对路径写入
  Playbook 或 execution plan。

### 修复
- **工具版本未知状态**：当已登记工具没有可判断版本时，现在会显式返回
  unknown / unsatisfied 状态，而不是误报满足 `min_version` 要求。
- **公开事实刷新**：当前本地事实更新为 2906 passed、2 skipped、
  2908 collected。

## [3.51.1] - 2026-06-05

### 新增
- **公开信任证据页**：新增 `docs/trust-evidence.md`，把隐私 / 信任声明映射到
  确定性本地检查，并明确说明这些证据不能证明什么，方便外部技术读者审阅。
- **首价值 quickstart**：新增 `docs/quickstart-first-value.md`，用默认核心工具完成
  从安装、首次批准记忆，到新会话召回的最短路径。
- **MCP 工具面分析**：新增 `docs/tool-surface-analysis.md`，作为 analysis-only
  文档梳理 83 个 MCP 工具、17 core / 66 advanced 分层、功能簇和治理类别。

### 修复
- **公开信任声明漂移 guard**：新增 `scripts/check_public_trust_claims.py`、测试和
  CI / publish 接线，确保 README、SECURITY、PRIVACY、telemetry 文档中的网络、
  遥测、明文、可选加密和 endpoint 口径保持一致。
- **CI-like pytest 入口 guard**：新增本地检查，提前捕捉 `PYTHONPATH=src` 下测试
  导入 `scripts.*` 导致 GitHub Actions 失败的问题。
- **公开工具数漂移**：修正残留的 64 / 81 工具数表述，统一为当前 83 total、
  17 core、66 advanced。
- **同名项目区分**：澄清 `Gentleman-Programming/engram` 是无关项目，产品形态不同。

### 变更
- **公开事实刷新**：当前本地事实更新为 2881 passed、2 skipped、2883 collected。
- **发布流程可见性**：release orchestrator 拆分为 `prep` 和 `publish-fast` 模式，
  让本地证据检查与真正发布的热路径分开。

## [3.51.0] - 2026-06-05

### 新增
- **Recall Eval v1 基线**：新增确定性、合成、公开安全的 recall benchmark，
  用真实 `search_knowledge` 结果和期望 knowledge ID 打分，不使用真实用户存储、
  网络调用或 LLM judge。
- **Admission Guard v1**：新增只读候选记忆入库闸，将质量判断、重复检测和明显冲突
  路由合并成 metadata-only 动作：`accept`、`stage`、`reject`、`duplicate`、
  `review_update`。
- **Held-out Memory Eval Suite**：新增独立 held-out recall/admission fixture 和
  `scripts/run_memory_evals.py`，让记忆质量在发布前可以用聚合指标复现和引用。

### 修复
- **Admission 冲突漏判**：`without user confirmation` 这类发布授权否定短语现在会
  路由到冲突 / update review，不会直接作为新 lesson 接受；同时保留
  `without downtime` 作为非冲突部署表达，避免误报。
- **Eval CLI 源码漂移**：recall/admission eval 脚本现在优先加载当前工作树 `src/`，
  避免直接 CLI 运行时误导入已安装的旧包。
- **发布 workflow guard 覆盖**：CI、publish workflow 和 release orchestrator
  都已接入 memory eval suite gate，并用红灯测试证明该 gate 遇到退化期望会失败。

### 变更
- **公开事实刷新**：当前本地事实更新为 2865 passed、2 skipped、
  2867 collected。
- **暂缓 ranking/search 优化**：held-out suite 未暴露真实 recall failure，
  因此本轮没有改动 recall ranking/search。

## [3.50.0] - 2026-06-05

### 新增
- **动态生成导出脱敏 gate**：新增 release / CI guard，会构造合成 Engram 数据，
  真实生成 identity card、knowledge report 和 AGENTS export，再扫描生成物中是否
  存在 secret、路径、邮箱等泄漏形状。
- **只读 staging 队列工具**：新增 `list_pending_staging`，作为 reviewer / GUI
  可用的 metadata-only MCP 读取工具；`batch_review_staging` 的实际 mutation
  仍然受 write governance 约束。
- **Telemetry vNext 与 dashboard 文案对齐**：继续加固本地优先、默认关闭的
  telemetry contract，并让 dashboard 可见文案匹配当前能力边界。

### 修复
- **导出 metadata 脱敏**：domain label、source-tool label、section header、
  lesson summary/detail、decision 文本、stale title 和 related title 现在都会在
  identity card、knowledge report、AGENTS export 渲染前经过脱敏。
- **发布 guard 覆盖面**：release orchestrator、CI workflow 和 publish workflow
  都已接入动态生成导出脱敏 gate，不再只依赖静态 clean sample。

### 变更
- **公开事实刷新**：当前本地事实更新为 2830 passed、2 skipped、2832 collected；
  MCP 工具数为 83 个：17 个 core，66 个 advanced。
- **OpenClaw 公开边界保持收窄**：OpenClaw 仍只声明 L3 static file bridge
  静态文件桥证据；不声明 live OpenClaw agent / model continuity。

## [3.49.2] - 2026-06-05

### 新增
- **Cursor 写回 hook（默认关闭、只进 staging）**：新增受保护的 Cursor
  stop-hook 入口。默认不启用，带重入保护、transcript 大小上限，并统一通过
  `extract_session_insights` 写入 staging review，不会自动变成 verified 知识。
- **批量 staging 审查 MCP 工具**：新增 `batch_review_staging`，用于批量预览或
  审批/拒绝 staging lesson / decision。默认 dry-run，真正改写必须显式
  `confirm=true`，返回内容保持 metadata-only。
- **连续性与兼容性证据信号**：刷新 MCIC / client-continuity 相关证据和兼容脚手架，
  让 Hermes / OpenClaw 证据继续保持可复现、边界清楚，只基于 copied-store 或静态桥运行。

### 修复
- **乱码修复误报**：普通 ASCII 问号和正常中文不会再被误判为可修复乱码。现在只有
  Unicode replacement character 这类真实损坏符号才作为 repairable-loss 证据，
  原有强 mojibake marker 仍然保留。
- **Permission Profile vNext staging 边界**：`staging_optin` 不能再覆盖
  review / publish 阶段的 staging 排除规则，staging 可见性继续受生命周期阶段约束。
- **Doctor MCP 入口探测**：用测试锁定 setup wizard 对 MCP entry shape 的分类和
  有界 `--help` 探测行为。

### 变更
- **公开事实刷新**：当前本地事实更新为 2782 passed、2 skipped、2784 collected；
  MCP 工具数为 82 个：17 个 core，65 个 advanced。
- **OpenClaw 公开边界保持收窄**：OpenClaw 仍只声明 L3 static snapshot A/B
  静态文件桥验证通过；不声明 live OpenClaw agent / model continuity。

## [3.49.1] - 2026-06-05

### 修复
- **治理账本完整性检查**：`integrity` 现在会正确解包 ledger verify 返回的
  `(ok, message)`，不再把非空 tuple 当成天然通过。被篡改或损坏的治理账本会被报告为
  unhealthy，而不是静默通过。

### 安全
- **身份卡导出脱敏**：导出的 identity card 现在会在渲染前清理 lesson 摘要和
  decision question/choice 中的凭证形状、裸邮箱和用户主目录绝对路径，避免已存知识里的敏感片段进入可携带导出面。
- **遥测信任文档纠偏**：`SECURITY.md`、`CONTRIBUTING.md`、
  `docs/architecture.md` 和 `docs/comparison.md` 现在与 `PRIVACY.md` 使用同一套分层遥测口径：
  local telemetry 先写本地，remote telemetry 和 feedback 是独立显式 opt-in，
  且不收集身份正文、知识正文、项目路径、自由文本或错误栈。
- **测试数据边界文案**：客户端验证 runbook 和历史计划文档现在使用 isolated run root、
  isolated Engram dir、owner desktop 等占位路径，不再固化真实本机路径。

### 新增
- **公开主张漂移扫描**：`scripts/check_public_claim_drift.py` 会扫描当前跟踪的
  Markdown 文档，发现过期测试数、工具数和过度宣传语；历史 release evidence 会被显式跳过。
- **导出脱敏 linter**：`scripts/check_export_redaction.py` 可扫描已渲染导出文本，
  以 metadata-only 结果报告高置信 secret / PII 形状，不回显原始敏感值。
- **发布流程 dry-run 编排器**：`scripts/release_orchestrator.py` 提供本地只读发布清单，
  在真正远程发布前提前暴露 GitHub、PyPI、MCP Registry、Glama/manual 等授权和卡点。
- **确定性证据 harness**：新增离线合成证据脚本，覆盖客户端 A/B 信号、版本链确定性、
  召回排序复现、备份恢复 round trip、只读管理面、store integrity 故障、MCP schema drift、
  离线安装矩阵和有界并发压力测试。

### 变更
- **遥测边界测试**：新增 sealed-network 测试，证明默认关闭时 telemetry 不写本地 log、
  不尝试远程请求；远程 telemetry 仍然必须由用户显式 opt-in。
- **公开事实刷新**：当前本地事实更新为 2743 passed、8 skipped、2751 collected。

## [3.49.0] - 2026-06-04

### 新增
- **显式导入版本链实体化**：完整备份导入现在支持
  `engram import <backup.json> --apply --yes --materialize-version-chain`，
  用于 owner 确认后的同 key 知识冲突落链。dry-run 已标记为
  `review_version_chain_candidate` 的分歧 lesson / decision 会被导入为新的
  active 条目，写入 `supersedes` 边，并把旧条目标记为 `outdated`。默认
  `--apply --yes` 合并行为保持保守，不会实体化冲突；返回结果仍是
  metadata-only。
- **MCIC v1 基准**：新增 `demos/mcic_benchmark.py`，提供 10 个带测试目的的
  合成、metadata-only 多客户端身份连续性场景。覆盖显式召回、隐式个性化信号、
  对抗假前提防护信号、公开动作边界、版本链 HEAD 选择、负控和 provenance
  往返。该基准的主张刻意收窄：Engram 让下一个客户端拿得到信号；真实模型是否
  会照做仍需要单独 A/B 测试。
- **客户端验证证据脚手架**：新增 `src/piia_engram/client_validation.py`
  和 `scripts/run_client_validation.py`，把 Hermes、OpenClaw、Cursor
  以及后续 MCP host 的复制数据目录测试标准化。脚手架会记录测试目的、
  隔离的来源/目标路径、零污染 hash 证据和公开安全的双语摘要，并通过主张闸门
  避免把未经验证的 live client 行为写成已通过。

### 变更
- **MCP 启动同步延迟**：启动对账现在默认在 daemon 后台线程中执行，避免 stdio 客户端在 MCP initialize 阶段被本地 AI 记忆/配置扫描阻塞。设置 `ENGRAM_MCP_STARTUP_SYNC=eager` 可恢复旧版同步启动行为；设置 `ENGRAM_MCP_STARTUP_SYNC=off` 可在延迟敏感验证臂中跳过启动同步。stdio 启动下的 `auto_migrate()` 仍保持同步执行；启动对账与 MCP 写工具共享进程内写锁，避免启动期读-改-写 JSON 更新互相覆盖。
- **Cursor 插件显示名**：Cursor 插件 manifest 的显示名改为
  `piia-engram`，让本地插件界面与包名、MCP Registry 身份保持一致。

## [3.48.3] - 2026-06-04

本地导入候选版本。Engram 将完整备份的导入/导出逻辑从核心引擎中拆出，并新增更安全的 owner 导入预览路径。默认 `engram import <backup.json>` 仍然只读、只返回 metadata-only 预览，只有显式使用 `--apply --yes` 才会改写本地数据。

### 新增
- **Owner 导入预览 CLI**：`engram import <backup.json>` 默认执行 metadata-only dry-run；真正导入必须使用 `--apply --yes`，`--overwrite` 映射到 replace-mode import。
- **语义冲突预览**：dry-run import 现在会把同 summary 的 lesson、同 question 的 decision 中语义字段不同的候选标记为 `review_version_chain_candidate` 冲突，但不会写入版本链边，也不会改变已存知识。

### 变更
- **导入/导出拆分**：完整备份 export/import 逻辑迁移到 `ImportExportMixin`，缩小核心引擎文件表面，并为后续版本链实体化工作留出更清晰的边界。

### Release Evidence
- 见 `release-evidence/v3.48.3.md`。

## [3.48.2] - 2026-06-04

OpenClaw 兼容桥接加固补丁。OpenClaw 兼容的 `MEMORY.md` 导出现在只包含
verified 且 active 的知识，并加入保守的字节预算，避免静态文件桥把 staging /
pending review 内容带给外部客户端，也避免快照无限膨胀。

### 修复
- **OpenClaw `MEMORY.md` 导出边界**：`export_to_openclaw` 现在只导出
  `tier=verified` 且 `status=active` 的 lesson / decision。staging、pending、
  archived、rejected 或非 active 条目默认不会进入静态桥接文件。

### 变更
- **静态桥尺寸保护**：`MEMORY.md` 输出限制为 32 KiB，并裁剪过长 summary /
  reasoning，让 OpenClaw 兼容快照对外部客户端保持可读且边界清晰。
- **客户端验证文档**：新增 purpose-first 验证 runbook，覆盖 Cursor Agent、Hermes、
  OpenClaw 兼容流程和未来 MCP host 的证据要求、负控和零污染检查。

## [3.48.1] - 2026-06-04

性能补丁——在检索热路径上记忆化分词。无行为变化：搜索输出（token 集合、别名
扩展、排序）完全一致；不改 API、schema、遥测、治理或权限。

### 变更
- **分词缓存**——`_tokenize` 现在委托给进程级 `@lru_cache` 的纯函数，缓存键为
  `(text, expand_aliases)` 与导入期即静态的别名表。此前热路径在每次查询时对相同
  条目字段反复分词；记忆化后将这部分重复 CPU 计算折叠为一次字典查找。全量语料的
  热查询关键词搜索中位数 ~53ms → ~20ms（−62%）。缓存值为不可变 `frozenset`——
  只读消费者（`_score_item` 字段求交、`_bigram_similarity`）直接使用，需要修改的
  调用方（如 `_score_item`）获得新的 `set` 副本。

## [3.48.0] - 2026-06-03

本地产品批次——所有者确认的 apply 通路与就绪度展示。全部为 CLI / 仅所有者、
仅元数据；不新增面向 Agent 的 MCP apply 工具，不改遥测 schema，不改权限/治理，
不做硬删除，也不对外发布。

### 新增
- **产品使用流程加固**——`engram merge --json` 现在返回与 `engram merge apply`
  相同的仅元数据 dry-run apply 负载，预览 JSON 不再回显建议摘要或存储正文。
- **对账冲突预览 v2**——`engram reconcile conflicts [--json]` 仅展示冲突计数与
  匹配 id。只读、仅元数据，绝不导入、取代或覆盖既有决策。
- **GUI 安全的所有者操作**——`engram dashboard --json` 新增 `next_action` 及
  `actions` 列表（含 code/label/command/count/risk 与 `executes=false`），为未来
  UI 提供可安全渲染的元数据，不引入一键改动。
- **遥测控制台密码轮换助手**——`scripts/rotate_telemetry_dashboard_password.ps1`
  生成或接受 shell 安全的 `DASH_PASSWORD`，先打印供所有者交接，仅在带 `-Apply`
  时才写入 Cloudflare Worker secret。
- **近重复合并 apply（N4）**——`engram merge` 列出仅元数据的近重复建议；
  `engram merge apply` 预览/折叠，复用既有可逆的 `merge_knowledge` 软归档
  （次条标记 `outdated`/`merged_into`，绝不硬删除）。默认 dry-run，
  `--commit --yes` 才真正应用。新增 `src/piia_engram/merge_apply.py`。
- **对账导入 apply（N2）**——`engram reconcile` 将外部 AI 记忆候选分类
  （import / duplicate / conflict / skip）；`engram reconcile apply` 仅导入新颖
  （`import`）候选。重复与冲突仅作为元数据 no-op 展示，绝不改动既有知识
  （冲突→supersede 解析推迟）。默认 dry-run，`--commit --yes` 才导入。新增
  `src/piia_engram/reconcile_apply.py` 与只读 `Engram.collect_memory_candidates()`。
- **版本链 HEAD 展示（N5）**——新增 `version_chain.head_ids()` 及仅渲染的标注：
  召回输出新增 `meta.version_chain`（collapsed/heads_present），续接简报在存在被
  取代的版本链时给出提示（召回/控制台呈现当前 HEAD）。
- **控制台就绪度计数（D）**——`engram dashboard` 新增仅元数据的 `readiness` 区块：
  生命周期、对账、近重复合并、版本链 HEAD 的待所有者确认 apply 计数。

### 变更
- README 与 README.zh-CN 当前状态测试数更新为已验证基线：2469 通过、8 skipped、
  共收集 2477。

## [3.47.1] - 2026-06-03

公开事实同步补丁：Engram 新增机器可读的 public facts manifest，并把公开事实漂移检查接入 CI 和 PyPI publish workflow，防止 README、manifest、工具数、测试数和版本号在发布前再次漂移。

### 新增
- `docs/public-facts.json`：当前开发树的单一事实源，记录版本、测试数、MCP 工具分层和 telemetry 默认状态。
- `scripts/check_public_fact_sync.py`：公开事实漂移检查，已接入 CI 和发布流程。
- `scripts/count_mcp_tools.py`：通过 AST 确定性计算 MCP 工具数，不导入包、不产生副作用。
- `docs/runbooks/public-truth-sync.md`：说明 dev truth / released truth 的边界、远端 registry 只在发布时更新，以及实时核验清单。

### 变更
- README 和 README.zh-CN 当前状态表更新为已验证基线：2415 passed、8 skipped、2423 collected。
- 本地 release-build runbook 将 public fact sync guard 纳入发布前检查。

### Release Evidence
- 见 `release-evidence/v3.47.1.md`。

## [3.47.0] - 2026-06-03

遥测收尾版本：Engram 完成 Telemetry Analysis Contract v1/v1.1 闭环，补齐本地就绪校验、仪表盘分析卡片、远端 D1/Worker 收口证据，以及明确的 dashboard 访问控制说明。遥测仍然是 opt-in；不会收集身份、项目路径、prompt、知识正文或自由文本内容。

- **`engram telemetry-validate --remote-readiness`** —— 纯只读的部署前检查清单（payload↔schema 映射、worker 事件/反馈白名单、两个迁移文件、v1 先于 v1.1 的顺序、仪表盘"匿名日 ID"措辞 + v1.1 分桶卡片、客户端默认 opt-out、无内容字段）。不执行任何网络/D1/部署动作。
- **仪表盘 v1.1 分析卡片** —— worker 仪表盘新增 v1.1 派生分桶（版本采纳、知识激活、匿名回访分桶、错误趋势），以 v1.1 迁移为前提渲染，并标注为匿名日 ID 分桶（绝不声称"独立用户"）。
- **整合远端收尾 runbook** —— 单一规范流程（校验 → v1 迁移 → v1.1 迁移 → 部署 → 健康检查 → 冒烟 → 校验 → 清理 → 回滚），主机/数据库用占位符；v1 与 v1.1 runbook 交叉链接到它。
- **遥测隐私证据**（`docs/telemetry-privacy.md`）—— 明确的 opt-in / 无内容 / 轮换日 ID / 远端激活需用户授权声明，并补充 dashboard `DASH_PASSWORD` 边界。
- **本地 worker 冒烟测试** —— 静态测试锁定三层 insert（完整 v1.1 → v1 回退 → legacy）、内容字段拒绝、仪表盘标签，并在 `worker/test/` 下附可选 node 执行 harness。
- 修复 `parse_added_columns` 把 SQL 注释里的词误读为列名的潜在 bug。

### 运维
- 经用户明确确认后，远端 D1 schema 已迁移到 19 列，`engram-telemetry` Worker 已部署，临时冒烟事件验证 P0/P1 落库后已删除，并已为线上 dashboard 设置 `DASH_PASSWORD`。
- 清理后远端遥测真实计数：12 条事件、2 个匿名日 ID 分桶。

### 测试
- 遥测就绪检查：`READY`（9/9 项通过）。
- 遥测 Python 测试：122 passed。
- Worker/v1.1 测试：26 passed。
- Worker smoke harness：全部通过。

### Release Evidence
- 见 `release-evidence/v3.47.0.md`。

## [3.46.0] - 2026-06-03

信任与就绪版本：Engram 把"记忆信任闭环"产品化，并新增一整套本地、增量、仅提案（proposal-only）的就绪面（phase 6-13），不改变任何默认行为、不触碰远端状态。

### 新增
- **记忆信任闭环** —— recall 现在端到端携带来源（provenance）与新鲜度（freshness）信号。新增 `recall`、`quality_eval`、`reports_review` 表面，把 provenance/freshness 契约接入 MCP server，使检索到的知识可以连同来源和过期程度一起展示，且不改变默认排序。
- **Recall 与版本链表面** —— 新增 `recall_service`、`version_chain` 模块，在本地暴露确定性 recall 和知识版本链投影；由 recall 质量与 recall/version 端到端审计覆盖。
- **`engram backup-plan` CLI** —— 在升级前预览本地 Engram 数据的 metadata-only 备份计划，不执行任何破坏性动作。
- **`engram export-agents-md` CLI** —— 从本地知识为非 MCP 工具导出 `AGENTS.md` 身份/上下文文件，owner 授权。
- **生命周期 / 完整性 / 冲突调和 安全面** —— 新增 `lifecycle`、`integrity`、`reconcile_proposal` 模块及 `engram lifecycle`、`engram integrity` CLI，产出仅提案（proposal-only）预览（衰减/规模、自诊断、冲突调和），自身永不改写已存储知识。
- **Owner 控制面** —— 新增 `engram dashboard`（owner_dashboard）、`engram release-check`（release_readiness）、`engram telemetry-validate`（telemetry_validation）本地 CLI，以 metadata-only 投影汇总状态、发布证据就绪度和遥测载荷有效性。
- **跨工具连续性 harness** —— 新增 `continuity_harness` 模块与语料，提供本地、确定性的检查，确认 resume/连续性输出在不同工具间保持一致。
- **Permission Profile vNext（只读脚手架）** —— `permission_profile_vnext` 落地权限档模型与预览；read-gate 强制执行接线仍处于 gated 状态，默认不启用。

### 变更
- **遥测分析契约 v1.1（本地分桶）** —— 选择性开启的本地遥测载荷现在包含 v1.1 派生分桶（版本采纳、激活状态、回访分桶、错误趋势），传输层 `schema` 保持不变，所有取值均为短、无时间戳的分桶。
- Owner/management 投影继续只汇总计数与状态，不打印本地项目路径或已存储知识正文。

### 安全
- **send_feedback 边界加固** —— 反馈/遥测发送边界现在运行 fail-closed 拒绝名单与字段校验，确保没有自由文本知识正文离开本地发送边界；极短、有歧义的 CJK token 被拒绝，作为可接受的残余风险。
- **发布 / 公开边界加固** —— 刷新 publish allowlist，并保持定位文案诚实（不声称远端部署、真实同步、Cursor 实时 hook 或 read-gate 强制执行），使公开包表面与实际交付一致。

### 测试
- 全量套件：**2327 passed**，8 skipped，4 个预期内 `engram_core` 改名兼容 warning。
- 新增审计：provenance 接线、recall/version 端到端、proposal 正确性/确定性、feedback 拒绝名单、遥测契约 v1.1、lifecycle/integrity/reconcile、owner dashboard、发布就绪、连续性 harness、以及 permission-profile-vNext 预览。

### 未执行（用户把关）
- 本次发布准备不执行任何远端 Cloudflare Worker / D1 迁移、PyPI 上传、MCP Registry 或 Glama 更新、GitHub Release、tag 或 push。
- Permission Profile vNext read-gate 强制执行、Cursor 实时 stop-hook 回写、真实多设备同步仍为"已设计但 gated"，未启用。

### Release Evidence
- 见 `release-evidence/v3.46.0.md`。

## [3.45.3] - 2026-06-01

公开边界纠偏版本：Engram 从公开包表面移除一个内部内置 Playbook 模板，并把构建后 artifact 私有词扫描加入发布硬闸。

### 修复
- 从源码、CLI help、status 输出、README 命令示例、更新日志措辞和 release evidence 中移除内部内置 Playbook 模板；公开包只描述通用 Playbook 引擎能力。
- status 与 management 表面继续保持 metadata-only，不对外展示维护者工作流模板。

### 安全
- 新增 release artifact 私有词扫描脚本：构建 wheel / sdist 后解包扫描生成 metadata、README 副本、打包测试和包内文件，并使用 gitignored 的维护者私有规则。
- PyPI publish workflow 现在使用 internal strict 源码脱敏扫描，并在发布前以 strict 模式运行 artifact 私有词扫描。
- release evidence 现在要求 `artifact-private-scan` 标记，使包体级私有词扫描成为 CI 强制发布门禁。

### Release Evidence
- 见 `release-evidence/v3.45.3.md`。

## [3.45.2] - 2026-06-01

CI 入口补丁版本：Engram 现在让 cross-tool resume benchmark 测试同时适配 GitHub Actions 使用的 `pytest` console-script 入口，而不只依赖本地 `python -m pytest`。

### 修复
- 在 `tests/test_cross_tool_resume_benchmark.py` 增加显式 repo root 导入保护，修复 `pytest` 在只把 `src` 放入 `PYTHONPATH`、但没有把仓库根目录放入 `sys.path` 时的 CI 收集失败。

### 测试
- 全量套件：**2020 passed**，1 skipped，4 个预期内 `engram_core` 改名兼容 warning。
- CI 形态回归：`pytest tests/test_cross_tool_resume_benchmark.py -q` 在不设置 `PYTHONPATH` 时通过。

### Release Evidence
- 见 `release-evidence/v3.45.2.md`。

## [3.45.1] - 2026-06-01

CI 打包补丁版本：Engram 现在把 `demos` 命名空间作为可导入包处理，使干净 CI checkout 在 Linux、macOS、Windows 上都能稳定收集 cross-tool resume benchmark 测试。

### 修复
- 为 `demos/` 增加 package initializer，修复 CI 收集 `tests/test_cross_tool_resume_benchmark.py` 时的 `ModuleNotFoundError: No module named 'demos'`。

### 测试
- 全量套件：**2020 passed**，1 skipped，4 个预期内 `engram_core` 改名兼容 warning。
- 发布门禁：脱敏 high=0/warn=0，发布白名单完整，package build + twine check 通过。

### Release Evidence
- 见 `release-evidence/v3.45.1.md`。

## [3.45.0] - 2026-06-01

提取质量与管理工作流版本：Engram 现在更可靠地过滤短期提醒，保留带指标结果的工程发现，并为未来 GUI 提供更安全的 metadata-only 管理投影。

### 新增
- **指标型提取信号**：自动提取现在能识别延迟下降、百分比、耗时变化、回归等 measured outcome，让具体工程发现更容易进入待审核记忆。
- **短期提醒过滤**：tomorrow / send / email / call / remind 等短期个人任务默认不会进入长期记忆，除非同时带有可复用证据或指标结果。
- **Playbook 迁移影响摘要**：旧 Playbook 作用域 apply / rollback 预览现在返回只含元数据的影响计数、目标 scope 分布、跳过原因计数和确认状态，不暴露 Playbook 标题、正文、步骤或项目路径。
- **GUI-ready 管理过滤**：`engram management` 与 `build_management_view()` 支持按 review 类型/质量、Playbook 状态/scope 过滤，同时保持 metadata-only。

### 变更
- 管理文本和 JSON 输出继续只汇总计数与状态，不打印本地项目路径或已存知识正文。

### 测试
- 全量套件：**2020 passed**，1 skipped，4 个预期内 `engram_core` 改名兼容 warning。
- 发布门禁：脱敏 high=0/warn=0，发布白名单完整，package build + twine check 通过，独立审查通过。

### Release Evidence
- 见 `release-evidence/v3.45.0.md`。

## [3.44.0] - 2026-06-01

安装文件安全版本：Engram 现在在 setup 阶段默认只读外部 MCP 客户端配置，允许用户选择 Engram 数据目录，并在替换 Engram 自有 JSON 存储前保留备份。

### 新增
- **可选择 Engram 数据目录**：setup wizard 现在允许用户选择默认本地目录、其他磁盘或自定义 Engram root；生成的客户端配置会携带该 `ENGRAM_DIR`。
- **文件安全备份 ledger**：Engram 自有写入在替换既有 JSON 存储前会创建带时间戳的备份；ledger 只记录元数据和相对 Engram root 的路径。
- **管理动作 CLI**：`engram management action request|approve|reject|complete|list` 记录只含元数据的管理 receipt，便于后续 UI 提供用户可控的清理与审核流程，同时不打印知识正文。

### 变更
- setup 默认不再改写外部 AI 客户端配置文件。用户可以用 `--apply-external-config` 显式选择写入；dry-run 和普通 setup 会保持外部文件字节级不变。
- `engram doctor --fix` 和显式 setup 配置写入现在都会在触碰外部配置前走统一备份与 ledger 路径。
- 旧 MCP 配置里的自定义 `ENGRAM_DIR` 在 repair 或升级时会被保留，除非用户明确选择新的数据目录。

### 修复
- `auto_migrate()` 现在把旧 JSON/TOML MCP 客户端配置当作只读迁移提示，不再在 import-time startup 中静默修改。
- storage 更新现在会在原子替换既有 Engram 自有 JSON 文件前保留备份。

### 测试
- 全量套件：**1994 passed**，1 skipped，4 个预期内 `engram_core` 改名兼容 warning。
- 发布门禁：脱敏 high=0/warn=0，发布白名单完整，package build + twine check 通过，独立审查通过。

### Release Evidence
- 见 `release-evidence/v3.44.0.md`。

## [3.43.0] - 2026-05-31

连续性诊断版本：Engram 现在提供可分享的 metadata-only 交接证明、recall-loop 计数，以及更清晰的 Windows 编码诊断。

### 新增
- **仅含元数据的连续性证明**：`engram continuity` 报告已保存 session 数、参与工具、resume brief 构建状态、context-load / wrap-up 聚合信号和跨工具就绪状态，不打印 memory 正文、raw telemetry events、session IDs、decision reasoning 或本地完整路径。

### 修复
- `engram repair-encoding` 现在会说明 clean scan 代表存储的 Engram 数据是健康的；如果 UTF-8 文件在 Windows/PowerShell 中仍显示乱码，应检查终端显示编码。
- `engram status` 现在会在 CLI 由绝对路径启动且 console-script 目录不在 `PATH` 时，回退查找同目录的 `piia-engram-mcp` launcher，避免 Windows/Codex runtime 场景中的 MCP entry 误报。

### 测试
- 全量套件：**1834 passed**，1 skipped，4 个预期内 `engram_core` 改名兼容 warning。
- 发布门禁：脱敏 high=0/warn=0，发布白名单完整，release evidence 完整，独立审查通过。

### Release Evidence
- 见 `release-evidence/v3.43.0.md`。

## [3.42.0] - 2026-05-31

信任、接续与可携带性基础版本：Engram 现在提供更安全的恢复诊断、更强的跨工具接续简报、信任元数据基础字段，以及只含元数据的配置完整性检查。

### 新增
- **恢复保留 dry-run**：`engram recover-json lessons` 现在会为有效恢复候选输出不含正文的 retention plan，包含 overlap / union / overflow 计数和建议，不恢复 live store，也不打印 lesson 正文或 raw IDs。
- **30 秒接续简报**：`get_resume_brief()` 现在以 compact handoff 开头，包含项目、最近活动、下一步动作和 trust note，提醒 AI memory 只是参考上下文，不是新的用户授权。
- **Trust Mode 元数据基础**：lessons / decisions 现在携带派生的 `memory_state`、`approval_status`、`provenance`、`risk_level`、`risk_flags`、`approval_required`，同时保留既有 `tier` / `status` 兼容。
- **配置完整性诊断**：终端 `engram doctor` 现在报告 MCP config、AI instruction、shared instruction、Claude hook 和 project rule 的 metadata-only counts / hashes。

### 变更
- Trust metadata 由服务端派生且单调收紧：调用方不能自提 staging、压低 high-risk flags，或关闭 high-risk approval。
- `get_resume_brief()` 和非 `--fix` doctor continuity 检查读取 lessons / decisions 时不会隐式 backfill 旧格式 knowledge 文件。
- 文档现在如实说明 lessons / decisions 当前仍有 access-based staging promotion path，playbook review 仍保持显式确认。

### 修复
- 加固入口 help 与编码读取：CLI help 避免初始化副作用，Windows UTF-8 输出可靠解码，JSON 读取接受 UTF-8 BOM。
- 修复 Codex/MCP 配置生成：即使测试或 setup 运行在 Linux/macOS 上，也能从 Windows 风格源码路径推导正确的 `PYTHONPATH`。
- 关闭调用方通过 `memory_state`、`risk_level`、`risk_flags`、`approval_required` 与服务端派生状态冲突造成的 trust-field 自降级边界。
- 关闭非 `--fix` doctor 构建 resume brief 时可能改写旧格式 knowledge 文件的副作用。
- 修复 staging -> verified promotion 后派生 trust metadata 仍黏在 `staging/pending` 的问题。

### 测试
- 全量套件：**1826 passed**，1 skipped，4 个预期内 `engram_core` 改名兼容 warning。
- 发布门禁：脱敏 high=0/warn=0，发布白名单完整，package build + twine check 通过，独立审查通过。

### Release Evidence
- 见 `release-evidence/v3.42.0.md`。

## [3.41.0] - 2026-05-31

市场定位与信任说明版本：Engram 现在更精确地表达为面向 MCP 兼容 AI 编程工具的本地优先个人 AI 身份层，并补齐信任边界与公开跨工具连续性 demo。

### 新增
- **信任模型文档**：`docs/trust.md` 说明哪些内容留在本地、默认不会发生什么、治理边界、用户控制项和已知局限。
- **跨工具连续性 demo**：`docs/cross-tool-continuity-demo.md` 与 `demos/cross_tool_continuity_demo.py` 使用隔离临时 Engram root 展示 Claude Code -> Codex -> Cursor/Windsurf 的模拟交接。
- **渠道文案包**：`docs/listing-copy.md` 提供 MCP Registry、Claude plugin、PyPI、GitHub 和网站表述的保守公开文案。
- **公开定位回归测试**：`tests/test_public_positioning.py` 防止旧过度承诺、MCP Registry 描述超长、demo 泄露本机路径、公开文档漏加发布白名单。

### 变更
- README、中文 README、PyPI 元数据、MCP Registry 元数据、Claude 插件元数据、架构说明和竞品对比统一为“面向 MCP 兼容 AI 编程工具的本地优先个人 AI 身份层”定位。
- `docs/comparison.md` 现在把 Engram 与 OpenMemory、原生编码工具记忆区分开，而不是把它表述成通用 agent memory 数据库。
- 中文 README 安全说明补充可选 agent 治理环境变量，并明确它不是加密身份认证边界。

### 测试
- 全量套件：**1788 passed**，4 个预期内 `engram_core` 改名兼容 warning。
- 发布门禁：脱敏 high=0/warn=0，发布白名单全覆盖，MCP Registry manifest valid，独立审查通过。

### Release Evidence
- 见 `release-evidence/v3.41.0.md`。

## [3.40.0] - 2026-05-31

首次运行信心版本：Engram 现在在安装后提供更清晰的本地状态界面，包括 MCP 客户端配置健康、可分享的脱敏 HTML 状态页，以及后续常用命令。

### 新增
- **`engram status` MCP 客户端摘要**：CLI 现在用脱敏元数据报告哪些客户端已配置、哪些缺少配置。
- **更完整的状态 HTML**：`engram status --html` 现在包含 MCP Clients 表格和 Next Commands 区块，提示 `engram doctor`、`engram review`、`engram sessions`。
- **状态探测测试覆盖**：新增对 MCP 入口有界探测和 `status --help` 输出的回归测试。

### 变更
- `engram status --html` 将 Engram 存储路径渲染为 `<engram-root>`，方便把 HTML 作为脱敏证据分享而不暴露本机用户路径。
- `scripts/release_sanitize_check.py` 的用户可见消息改为 ASCII，避免 Windows 终端出现 mojibake。
- README、中文 README、架构说明、隐私示例、MCP Registry 元数据和 Claude 插件元数据同步到 v3.40.0。

### 修复
- 关闭状态 HTML 通过文本状态块嵌入本机 Engram storage path 的泄漏边界。
- 新增回归测试，确保 status HTML 不包含 MCP 配置路径、entry args/env、token 或本机 Engram root。

### 测试
- 全量套件：**1781 passed**，4 个预期内 `engram_core` 改名兼容 warning。
- 发布门禁：脱敏 high=0/warn=0，发布白名单全覆盖，独立审查通过。

### Release Evidence
- 见 `release-evidence/v3.40.0.md`。

## [3.39.1] - 2026-05-30

终端编码诊断补丁版：Engram 现在能帮助用户区分真实存储数据乱码与 Windows / 终端显示编码问题。

### 新增
- **`engram doctor` 终端编码诊断**：CLI doctor 现在会分别报告 stdout/stderr 编码、`PYTHONIOENCODING` 和 Python 运行时编码，并与存储数据的 `Encoding health` 分离。
- **Windows UTF-8 代码页支持**：将 `cp65001` 识别为 UTF-8，避免 `chcp 65001` 的 Windows 终端被误报为 legacy 编码。

### 变更
- 当 stdout/stderr 已经是 UTF-8 时，`engram doctor` 会把未设置 `PYTHONIOENCODING` 视为 OK，减少健康终端里的误导性提示。
- README、中文 README、cross-tool guide、架构说明和隐私示例同步到 v3.39.1。

### 修复
- 修复“Engram 数据本身干净，但终端显示层 Unicode 渲染异常导致用户误判数据损坏”的诊断盲区。

### 测试
- 全量套件：**1767 passed**，4 个预期内 `engram_core` 改名兼容 warning。
- 发布门禁：脱敏 high=0/warn=0，发布白名单全覆盖，独立审查通过。

### Release Evidence
- 见 `release-evidence/v3.39.1.md`。

## [3.39.0] - 2026-05-30

本地工作流可见性版本：Engram 现在为已保存会话、暂存知识审查和治理边界提供更清晰的本地入口，同时不改变默认本地优先的隐私模型。

### 新增
- **会话连续性 CLI**：`engram sessions` 只用元数据列出跨工具保存的 AI 会话，`engram sessions show <id>` 只打印用户明确指定的单个会话。
- **doctor 连续性检查**：`engram doctor` 新增 Continuity 段，区分干净新安装的“尚无保存会话”和真正的 resume brief 构建失败。
- **暂存知识审查 CLI**：`engram review`、`engram review show <id>`、`engram review approve <id> --yes`、`engram review archive <id> --yes` 为暂存 lessons / decisions 提供终端审查、确认和归档路径。
- **治理文档**：新增公开治理文档，说明调用方信任等级、读/写/导出门控、文件副作用加固、语料加密边界和 deny-by-default 工具矩阵。

### 变更
- README、中文 README、架构文档和隐私文档现在统一为 16 个核心工具 / 56 个高级工具 / 72 个 MCP 工具总数，并同步 `enc:v2` 加密表述、会话存储路径、playbook 存储路径和当前 CLI 入口。

### 测试
- 全量套件：**1762 passed**，4 个预期内 `engram_core` 改名兼容 warning。

## [3.38.0] - 2026-05-30

### 新增
- **编码修复防线**——新增 `engram repair-encoding` CLI，默认 dry-run 扫描当前 Engram root 中 JSON / JSONL / Markdown / text 文件里的高置信 mojibake。`--apply` 会先建时间戳备份，再修复可逆内容；已经丢字节的可疑内容只报告给人工复核，不盲猜。
- **doctor 编码健康检查**——`engram doctor` 现在包含 "Encoding health" 段，`engram doctor --fix` 可在常规自诊断流程中一并修复可逆乱码。

### 修复
- **Windows stdio UTF-8 加固**——MCP server 启动时会把 stdout/stderr 切到 UTF-8，避免 Windows GBK/CP936 默认控制台编码污染 MCP JSON 帧或中文输出。
- **写入入口文本归一化**——lesson、decision、playbook、profile、project snapshot、saved context 等写入路径会在持久化前修复高置信 mojibake，同时保守跳过正常中文。

### 测试
- 新增可逆 GBK mojibake 修复、正常中文不误修、不可逆可疑内容报告、Markdown context 修复、`doctor` 集成、MCP stdio UTF-8 启动等回归测试。
- 全量套件：**1742 passed**，4 个预期内 `engram_core` 改名兼容 warning。

## [3.37.0] - 2026-05-30

GUI 入口采用版本：piia-engram 现在提供更容易粘贴到各类 GUI AI 工具里的通用 MCP server 命令，setup wizard 也覆盖了两个新的 home 级 MCP 客户端。

### 新增
- **`piia-engram-mcp` console 入口**——MCP 客户端现在可以用一个命令启动服务器，不必写完整的 `python -m piia_engram.mcp_server`。旧的模块路径仍然可用，并调用同一个 `main()` 函数。
- **零安装 MCP 配置写法**——README 示例现在说明 `uvx --from piia-engram piia-engram-mcp`，适合用户不想预先 `pip install`、只想在客户端里粘贴命令的场景。
- **Trae 与腾讯 CodeBuddy setup 支持**——`engram setup` 可以写入它们的标准 home 级 MCP 配置文件（`~/.trae/mcp.json` 与 `~/.codebuddy/mcp.json`）。
- **国产 AI IDE 接入文档**——README / README.zh-CN 现在区分可自动配置的工具，以及通义灵码、文心快码、Qoder 这类 UI 管理或项目级配置工具。

### 测试
- packaging 测试现在钉住新的 `piia-engram-mcp` entry point，并验证它能解析到可导入的 callable。
- setup-wizard 测试现在钉住 Trae 与 CodeBuddy 配置路径，防止未来重构时静默丢掉这些 GUI 入口。
- 全量测试：**1720 passed**。

## [3.36.0] - 2026-05-30

身份层安全版本：知识正文静态加密、每个 AI 工具内联看到自己的权限边界、治理层对"写绕过"和"读路径副作用"双向封死。治理与加密两条线各自经过多轮独立对抗式审计，单是读路径闭合就走了五轮。

### 新增
- **语料静态加密（a5）**——知识正文字段（`summary`、`detail`、`question`、`choice`、`reasoning`、`title`、`description`、`outcome`）用预派生密钥（PBKDF2-SHA256 600K + 每个 engram 独立的 `.corpus_salt`）加每字段随机 AES-GCM nonce 加密，采用新前缀 `enc:v2c:`。元数据保持明文，搜索和过滤照常工作。向后兼容：明文条目透明放行，下次写入时惰性重加密。playbook 复合字段（steps / pitfalls / preconditions）、playbook 索引标题、执行计划派生文件（含 step notes）全部覆盖。
- **调用方权限内联呈现（a1–a3）**——AI 工具从第一条消息起就能知道自己的治理状态、信任级别、敏感度上限和写策略，无需额外 MCP 调用：`get_user_context` 和 `get_resume_brief` 追加"Caller Permissions"段，`search_knowledge` / `get_relevant_knowledge` 结果带 `_caller_permissions` 键。
- **`TOOL_GOVERNANCE_CLASS`**——对每个 `@mcp.tool` 的 deny-by-default 分类。反射测试会对任何既未分类也未显式豁免的工具亮红灯，未来漏挂门控的工具无法静默发布。
- **`maybe_refuse_owner_write`** 治理辅助函数，用于 owner-only 写/导出前置门控。

### 安全
- **写路径治理门（a4）**——18 个写工具（`add_lesson`、`add_decision`、`add_playbook`、`memory_store`、`update_knowledge`、`archive_knowledge`、`review_knowledge`、`merge_knowledge`、`link_knowledge`、`unlink_knowledge`、`update_playbook`、`archive_playbook`、`update_identity`、`register_tool`、`save_project_snapshot`、`start_project`、`save_agent_context`、`update_execution_step`）在调用方写策略为"no"（read-only-external）时执行前就拒绝。owner 与 trusted-local 调用方放行。
- **读路径对非 owner 零磁盘副作用（R5–R9）**——治理开启时，`read-only-external` / 低信任调用方不再能通过任何读类工具触发文件写入。此前一次"被拒绝"的读，仍可能在拒绝*之前*已经落盘。已闭合的面：知识读取时的 access-count / `last_reviewed` 写回、遥测（`_track` flush 与 `_beta` 事件文件）、`audit.log` 记录、以及 `contexts/mcp_auto/*` 会话检查点（后者仅在调用次数越过阈值后才触发，单次调用的测试因此漏过了它）。
- **权限管理工具加 owner-only 前置门控**——`set_caller_trust`、`revoke_caller`、import 现在在任何副作用之前就拒绝，低信任调用方无法靠"先写 grants 再被治理"自我提权。
- **`get_identity_card` 重分类为 export-owner-only**——它的磁盘导出现在按写入面门控，不再当作普通读。
- **所有治理门控 fail-closed**——若 owner 解析抛异常（grants 损坏、导入失败），副作用被抑制而非放行。门控的失败模式是"拒绝"，不是"放行"。
- **加密 fail-closed 加固**——存在任何既有密文（按完整文件内容扫描，含派生索引/执行文件，不止前 4KB）时若缺 `.corpus_salt`，则让 engram 打开失败而非新铸一个 salt；语料密钥激活时清除残留的明文 `search_index.db`，使"开启加密"不会被遗留索引架空；语料加密下整个混合搜索索引被抑制，防止明文落进 FTS 表。

### 变更
- **发布闸强制 R1/R5 自测准入规则**——`release-evidence/v<版本>.md` 现在除 `eval-gate` 外还要求两个 presence-only 标记：`negative-control`（R1：安全敏感改动的新回归测试必须被证明在修复前的代码上变红）和 `field-assertion-audit`（R5：被触碰的安全敏感模块里每个自由文本字段都要有落盘断言证明它不是明文写入）。两者须为 `passed` 或 `n/a`。这把 a5 审计中学到的纪律固化下来——当时"我写的测试全过"掩盖了四个明文泄漏 P1。
- CLI `engram reindex` 现在报告"corpus encryption enabled; persistent search index skipped/purged"，而非误导性的"reindexed 0"。

### 测试
- **治理写门控矩阵：166 个测试**——writer-spy 全 root 快照比对、对"读工具 × 客户端类型"的反射式 sweep（每个调用重复到越过遥测/检查点阈值）、root 外路径监控（伪造 `HOME`/`TEMP`）、以及 fail-closed 错误路径证明（owner 解析抛异常时仍须零写入），并配 owner 对照测试防止过度修正。每个门控都有 revert-to-RED 证明钉住：每个修复被确认在移除后会让对应回归测试变红。
- 语料加密和调用方权限工作在 a1–a5 及独立审计各轮中累计新增约 115 个测试，每个都在修复前的 commit 上做了 R1 negative-control 证明。
- 全量套件：**1718 passing**。

## [3.35.0] - 2026-05-29

决策链完善、决策修订历史、权限档案——首个让用户能追踪决策演变过程并控制谁可以访问 Engram 数据的版本。

### 新增
- **决策链自动取代（c1）**：`add_decision` 现在在同一问题得到不同答案时自动创建 `supersedes` 边。支持显式 `supersedes` 参数进行跨问题取代。去重比较器修复（`>` → `>=`），相似度平局时最新条目优先。
- **`remove_relation` MCP 工具**：`add_relation` 的撤销操作——移除知识条目间的类型化关系。幂等。
- **`get_decision_history` MCP 工具（c2）**：按问题文本（非 ID）查询决策的完整修订历史。返回时间线排序的修订列表、取代链和当前有效决策。使用二元组相似度匹配，阈值可配。
- **权限档案（a0）**：三个用户可控的治理 MCP 工具：
  - `get_permission_profile`：查看所有调用方的信任等级、自动分类规则和已撤销列表
  - `set_caller_trust`：设置或修改调用方的信任等级（private-self / trusted-local / read-only-external）
  - `revoke_caller`：前向撤销调用方的未来访问权限

### 变更
- MCP 工具总数：65 → **72**（16 个 Tier-1 核心 + 56 个 Tier-2 高级）。
- README "量化数据"刷新至 v3.35.0（1439 测试，72 工具，16 核心）。

### 测试
- 新增 50 个测试：决策链 c1（14）+ c2（15）+ 权限档案（21）。
- 完整套件：**1439 个**测试通过。

## [3.34.0] - 2026-05-29

治理层（a0）、决策链脚手架（c0）、playbook 被动参考 header——首个带运行时信任执法和产品级"AI 不自动执行"安全属性的版本。

### 新增
- **治理层（a0，需手动开启）**：设置 `ENGRAM_GOVERNANCE=1` 启用运行时信任执法。非 owner 调用者（不受信任的 `web` 层级）无法读取、导出或派生超出其信任上限的存储知识。全部 65 个 MCP 工具按 deny-by-default 分类：受治理（返回过滤）、仅 owner 导出（写前拒绝）、或安全白名单（已注释）。默认关闭——不开 flag 零行为变化。
- **Playbook `usage_policy` header**：MCP 工具返回的每个 playbook 和执行计划现在都带有 `usage_policy` 字段，指示消费方 AI 将其视为被动参考——逐步与用户确认后再执行，不得自动驱动决策或一键跑完。应用于 `get_playbook`、`get_playbooks`、`get_recent_playbooks`、`prepare_playbook_execution`、`get_execution_status`。
- **决策链脚手架（c0）**：`add_relation` 和 `get_decision_thread` MCP 工具——知识条目间的类型化/有向关系与链路重建。为未来决策链可追溯性奠基。
- **敏感度自动分类**：零配置安全分类器，基于内容启发式分配 `public` / `work` / `secret`。供治理门使用，治理关闭时可安全忽略。

### 安全 / 加固
- **治理层 a0 读路径切换——经独立复审 6 轮（R15→R20）**：
  - R15：未知信任层级 fail-closed + 接入所有知识体读取
  - R16：全工具 deny-by-default 覆盖（不再依赖名称前缀启发式）
  - R17：`refresh_quick_context`、`get_identity_card`、`export_knowledge_report` 文件副作用门
  - R18：`prepare_playbook_execution` 写前门（执行计划文件泄漏）
  - R20：非 owner 抑制 hybrid 搜索索引（`search_index.db` FTS 表泄漏）
- **通用文件副作用 harness**：参数化回归测试覆盖全部 41 个受治理/导出工具，大小写无关内容比对，覆盖断言（新工具不在 harness 中自动失败），反验证明（证明 harness 确实能抓到真实泄漏）。
- **哈希链治理审计账本**：仅追加的 `governance_ledger.jsonl`，SHA-256 链用于防篡改检测。

### 变更
- 仓库文档采用英文规范策略（国际化通过独立文件）。
- 新增 LobeHub 市场徽章和 Awesome-MCP-ZH 收录。

### 发布证据
- 独立复审：R20 PASS（a0 读路径全切换，含写回显 + 导出门 + 去重回显 + 审计日志 + 文件副作用门 + 混合索引门）。
- 完整套件：1385 个测试通过。治理专项：215 个测试。
- eval-gate：n/a（无检索算法变更）。

## [3.33.2] - 2026-05-28

一批由独立代码审查发现并修复的正确性 / 安全问题——这是首个完整通过全部三道关卡的版本：「自审 + 独立审查 + 评估关卡」。

### 修复
- **混合检索召回保证**：启用混合检索时，RRF 重排序 + 截断可能把关键词命中的条目挤出 top-N。现在关键词结果（score ≥ 阈值的 top-`limit`）始终予以保留，再通过 RRF 回填，确保混合检索的召回率 ≥ 关键词检索的召回率。
- **安装 `[vector]` 后索引未重建**：最初在没有向量后端的情况下只构建了 FTS 索引；安装 `[vector]` 依赖后，之前不会触发重建，语义信号始终缺失。现在「向量后端可用性」已成为索引新鲜度指纹的一部分，当启用向量但向量表缺失时会强制重建。
- **pre-commit 密钥扫描 `--staged` 漏报**：之前读取的是工作区文件内容，因此如果一个含密钥的文件被 `git add` 后，工作区被清理且未重新 add，实际被提交的密钥就会被漏掉。`--staged` 现在扫描暂存区的 blob（`git show :path`）。
- **pre-commit 白名单 `--staged`**：`.publishallow` 现在从暂存区读取，未暂存的本地改动不再影响提交决策（hook 标记 v2→v3）。

### 安全 / 加固
- **发布工作流加固**：`publish.yml` 移除了 `workflow_dispatch`（一个可从未受保护分支手动触发的绕过面），并在发布前验证发布 commit 是 `origin/main` 的祖先。同时建议在 GitHub 仓库的 Environment 设置中添加部署分支限制。

### 发布证据
- 三道关卡全部通过：自审 + 独立复审（round-2，commit dcd8621，全部 6 项确认已修复）+ round11 评估关卡 PASS；完整套件 1022 个测试通过。

## [3.33.1] - 2026-05-28

混合检索补丁：一个在代码审查中发现的索引新鲜度修复。

### 修复
- **更换嵌入模型后索引未重建**：当 `ENGRAM_EMBED_MODEL` 变更（或默认模型升级）但知识内容保持不变时，之前的索引新鲜度指纹只统计内容、不统计模型，因此不会触发重建——旧维度的向量表残留，向量信号被静默禁用（KNN 维度不匹配 → 被吞掉 → 返回空结果），直到内容变化或手动运行 `engram reindex` 为止。现在嵌入模型已成为指纹的一部分，更换模型即触发重建。
- 非向量索引不再写入 `embed_model` 标记，避免误报维度漂移标志。

## [3.33.0] - 2026-05-28

混合检索现已正式可用，需手动开启，默认行为不变。

### 新增
- **混合检索（需手动开启）**：在既有关键词检索之上，融合 FTS5 全文检索与可选的语义向量层，通过 Reciprocal Rank Fusion（k=60）合并排名。通过 `ENGRAM_SEARCH=hybrid` 启用；**默认仍为关键词检索，行为完全不变**。
  - 语义层通过 `pip install piia-engram[vector]` 安装（sqlite-vec + FastEmbed），默认模型为 **BAAI/bge-small-zh-v1.5**（中文优先，可通过 `ENGRAM_EMBED_MODEL` 覆盖；更换模型会自动重建向量，且维度变化时不报错）。
  - 索引是可重建的 SQLite 文件，**JSON 仍是唯一可信源**（删除索引即可从 JSON 完整重建），支持惰性重建（仅当内容指纹变化时重建）+ 增量向量嵌入。
  - FTS5 现在执行 CJK 二元分词，中文不再被当作单个 token。
  - 新增 `engram reindex` 命令用于手动重建索引。

### 验证
- A/B 评估关卡（关键词 vs 混合）通过：中文集零召回回退（recall@5 1.00→1.00，MRR 在容差内），且**跨语言召回（英文查询 → 中文知识）从 0.50 提升到 0.875**——这是关键词检索在结构上无法做到的。

### 发布证据
- 完整回归套件 1005 个测试通过。

## [3.32.0] - 2026-05-28

发布工作流加固的后续：将发布前的安全检查提前一步。

### 变更
- **pre-commit hook 现在也运行发布白名单检查**：由 `python scripts/install_git_hooks.py` 安装的 pre-commit hook，除密钥扫描外，还会验证所有暂存内容都在 `.publishallow` 白名单之内——新增一个未登记的被跟踪文件现在会在提交时被拦截，而不必等到 CI。（可用 `git commit --no-verify` 临时绕过。）

### 安全 / 加固
- **密钥扫描器新增多行扫描**：之前只逐行匹配，因此跨行换行的内部叙述（例如在 docstring 内被换行符分隔）会被漏掉；现在对 `.py` / `.md` 等文本文件额外执行整文件扫描，只报告真正跨行的命中，且不与逐行结果重复。

### 发布证据
- 完整回归套件通过。

## [3.31.0] - 2026-05-28

跨工具自动续接完善 + 知识层级管理 + 发布工作流加固。

### 新增
- **跨工具会话续接**：Cursor / Codex / Windsurf 的指令片段现在都提示 AI 在会话开始时调用 `get_resume_brief` 以续接上一轮工作，与 Claude Code 的 SessionStart hook 行为一致。新增对 Windsurf 的支持。
- **可选的 pre-commit 密钥关卡**：通过 `python scripts/install_git_hooks.py` 安装后，每次提交前自动扫描暂存区的敏感内容（可用 `--no-verify` 临时绕过）。

### 变更
- **`update_knowledge` 支持调整层级**：一条知识可在 `staging` / `verified` / `archived` 之间直接移动，无需「归档旧条目 + 新增一条」的两步操作；层级变更会写入审计日志。
- **PostCompact hook 职责收窄**：命令 hook 现在只把压缩摘要归档到日志，而语义提取（lesson/decision）统一由 agent hook 处理，消除重复写入。
- **doctor 检测过期指令片段**：能识别缺少跨工具续接指令的旧片段，并在 `--fix` 时刷新。
- **README 改用官方 Glama 质量徽章**（动态评分，替换手写徽章）。

### 安全 / 加固
- 发布守卫的具体路径模式移至本地 `.guardignore`（不入库），公开工作流只保留通用类别。
- 整合了对比文档中的存储规模说明，避免反复强调上限。
- 收紧发布内容控制：从黑名单升级为默认拒绝的发布白名单（`.publishallow` + CI 验证），并引入公开 / 内部双轨 CHANGELOG。
- 密钥扫描器新增内部信息泄露模式检测（审查代号、模型代号等）。

### 发布证据
- 完整回归套件通过。

## [3.30.1] - 2026-05-27

修复 `engram doctor --fix` 无法升级过期 hook 的问题。

### 修复

- `engram doctor --fix` 现在能正确升级遗留的 Claude Code hook 配置（例如将指向 `scripts/*.py` 脚本路径的旧式写法升级为当前的 `python -m piia_engram.hooks.*` 形式）。此前 doctor 的严格匹配检查报告「缺失」，但 `--fix` 的幂等跳过逻辑认为它「已注册」而跳过——导致用户陷入「doctor 说缺失、--fix 修不了」的循环。
- hook 注册器新增 `force_rewrite` 参数：默认 `False` 保留向后兼容的幂等行为；`doctor --fix` 显式传入 `True` 以覆盖匹配但内容过期的 hook。同一事件下无关的用户自定义 hook 不受影响。

### 变更

- `doctor --fix` 输出从「Could not register」改为更准确的「already up to date」（当 hook 完全匹配当前规范时）。

### 发布证据

- 完整 pytest：933/933 通过（新增 3 个 force_rewrite 测试，覆盖：过期升级、无操作时不写盘、共存 hook 不被误删）。
- Dogfooding 自验证：本机一个过期的 PreCompact hook（旧 `.py` 脚本路径）已被 `doctor --fix` 自动升级为 `-m` 形式。

## [3.30.0] - 2026-05-27

跨会话 / 跨工具续接 + 完整的崩溃恢复机制上线。

### 新增
- **定时心跳快照**：默认每 5 分钟保存一次会话状态（可通过 `ENGRAM_HEARTBEAT_INTERVAL` 环境变量调整），减少长会话崩溃时的数据丢失。
- **`get_resume_brief` MCP 工具**（Tier-1 核心）：返回身份卡 + 项目快照 + 每日日志 + 近期 lesson/decision 的合并简报，默认 1500-token 预算。
- **`get_daily_log` MCP 工具**（Tier-1 核心）：读取某个项目的人类可读逐日时间线。
- **每日日志层**：`~/.engram/projects/<hash>/daily/YYYY-MM-DD.md`，用 event_type 区分 session/lesson/decision/compact/checkpoint。
- **PreCompact hook**：在 Claude Code 压缩对话前触发，触发阈值低于 Stop hook（5 vs 10 轮），防止长会话被压缩时丢失状态。
- **PostCompact hook（`auto_absorb_compact.py`）**：在 Claude Code 压缩对话后触发，从压缩后的 transcript 中提取摘要写入每日日志（event_type=`compact`），并尽力调用 `extract_session_insights` 自动提取 staging 知识。超过 3000 字符的摘要会被自动截断。
- **SessionStart hook**：在新会话开始时，通过 `hookSpecificOutput.additionalContext` 协议将简报注入首轮系统提示，让用户零操作即获得续接上下文。
- **审计日志默认开启**：在启动时检测异常退出。
- **Doctor 4-hook 检查**：完整覆盖 Stop / PreCompact / SessionStart / PostCompact，`engram doctor --fix` 可自动注册缺失项。
- **Doctor 云同步目录检测**：识别 ENGRAM_DIR 是否位于 iCloud / Dropbox / OneDrive / Google Drive / NFS / SMB 挂载点并发出 WARN（这些目录中的并发写入可能导致锁文件或 JSONL 不一致）。
- **MCP 工具总数**：从 v3.29.4 的 61 增加到 65（Tier-1：16 / Tier-2：49）。

### 变更
- 通用 hook 注册器被抽取为内部基础设施，被全部四个 Claude Code hook 复用。
- doctor 的 hook 检查引入严格匹配模式，区分「任一标记命中即可」与「所有标记必须命中」。
- README / README.zh-CN 同步工具数量与 Tier-1 表格，并新增远程部署章节。
- 发布前密钥检查现已正式成为发布流程中有文档记录的一步。

### 修复
- 优化了 `save_agent_context` 跨进程合并中的 nonce 比较，避免因磁盘上 nonce 为空而导致的错误合并。
- 优化了 `_quote_for_shell` 的跨 shell 兼容性：无 shell 敏感字符时不加引号，正确处理含空格路径的引号，兼容 cmd.exe 和 PowerShell。
- 空 `project_folder` 的每日日志路径计算现在与 project_id 哈希一致。
- 在最终自动保存路径周围加锁，避免与心跳线程的边界竞态。
- 心跳函数的文档现在与其返回值语义一致。
- 多处文案 / 措辞改进（续接简报措辞更中性，对比类文档更可证伪）。

### 发布证据
- 完整 pytest：930/930 通过。

## [3.29.4] - 2026-05-27

一个由跨工具 / 跨会话审计驱动的优化版本。所有多轮回归均通过。

### 新增
- **`doctor` MCP 工具**：用户排障入口，覆盖 8 项检查（identity_completeness、health_score、stale_knowledge、near_duplicates、decision_conflicts、knowledge_volume、quick_context_freshness、identity_provenance）。默认包含在核心层。
- **字段级溯源**：profile 现在为每个字段记录 `_provenance: {by, at}`，连同 `_last_updated_by`，更便于跨工具追踪「是谁改了我的偏好」。
- **`update_identity` MCP 新增 `source_tool` 参数**：传入后会在 profile 中记录一条来源条目。
- **类型感知的过期衰减**：`STALE_DECAY_MULTIPLIERS` 按 domain 调整过期阈值（`user_preference=3.0`、`architecture=2.0`、`workflow=1.0`、`debug=0.5`），避免长期偏好被误判为过期。
- **跨工具使用指南**：新增 `docs/cross-tool-guide.md`，涵盖配置、自动恢复、多工具共存以及 doctor 排障流程。
- **回归守卫测试**：`tests/test_optimizations_v3294.py` 锁定 6 项关键回归（description 重写、三工具共存、decision 无自引用、lesson 无自引用、doctor 核心）。

### 变更
- **三级 Lesson/Decision 去重**（duplicate / related / pass）：
  - `SIMILARITY_DUPLICATE_THRESHOLD` 从 0.85 提高到 0.95，避免「补充案例」被误判为重复。
  - 引入 `_SUPPLEMENT_MARKERS`（包含 `补充/案例/反例/边界/edge case` 等），即使相似度高也允许走 related 路径。
  - 0.55 ≤ sim < 0.95 的条目被双向写入 `related_ids`，并附带 `_dedup_note`。
- **Decision ID 生成**：ID 种子现在包含 `choice`，避免「同一问题、不同选项」产生相同 ID。
- **字段级 description 合并**：多个工具写入的标记可以共存；重写某个已有标记不会丢失其他工具的写入。
- **`get_lessons` / `get_decisions` 默认不再更新 access_count**：身份卡等读取路径不再产生副作用。
- **`related_ids` 自引用守卫**：lesson / decision 关联时跳过自身 ID，避免 `related_ids: [self]`。

### 修复
- `doctor` 调用了不存在的 `knowledge_overview` 方法 → 改为 `get_knowledge_overview()`。
- 重写某个已有的 description 标记会覆盖其他工具的标记。
- 一条 decision 的 `related_ids` 对同一问题不同 choice 显示了自引用。

### 发布证据
- 所有多轮回归测试均通过。

## [3.29.0] - 2026-05-24

AI 指令自动注入、hooks 适配器、激活漏斗、对比文档。

### 新增
- **AI 指令自动注入**：`engram setup` 现在将指令片段注入每个工具的原生配置文件（`CLAUDE.md`、`.cursorrules`/`.mdc`、`AGENTS.md`），让 AI 主动调用 Engram，而不仅依赖 MCP server 指令
- **Claude Code Stop hook 自动注册**：`engram setup` 在 Claude Code 的 `settings.json` 中注册会话自动保存 hook；`engram doctor --fix` 可修复
- **Stop hook 增强**：`auto_save_on_stop.py` 现在对有实质内容的会话（10+ 条消息）调用 `wrap_up_session()`，将 lesson/decision/playbook 草稿提取到 staging
- `engram doctor` 检查 Claude Code Stop hook 的注册状态
- `_inject_instruction_snippet()` / `_remove_instruction_snippet()` —— 基于标记的幂等更新的程序化注入
- Setup 问题的 Issue 模板（`.github/ISSUE_TEMPLATE/setup_problem.md`），用于激活漏斗反馈
- Issue 模板选择器配置（`.github/ISSUE_TEMPLATE/config.yml`），带 Discussions 与 Security 链接
- `setup_report.jsonl` —— 本地 setup 结果跟踪，用于激活漏斗分析
- 20 个新测试：指令注入（10）、setup 报告（6）、hook 注册（4）
- `docs/comparison.md` 以 3 类竞品定位重写

### 变更
- MCP server 指令重写：结构化的「WHEN TO CALL」格式，含 5 个明确触发点
- README 标语更新：「AI can suggest memories. You decide what becomes true.」
- `docs/comparison.md` 以 3 类结构重写（agent memory / project memory / personal identity）
- `engram doctor` 现在调用 `_configure_utf8_stdio()` 以修复 Windows GBK 控制台的中文显示
- Doctor 段落标题改用 ASCII 安全字符，替代制表符 Unicode

## [3.28.1] - 2026-05-24

自动项目快照与会话中检查点。

### 新增
- MCP server 退出时自动生成项目快照 —— 收集版本、模块数、测试数、MCP 工具数
- `_collect_project_info()` 辅助函数，用于基于文件系统的项目指标
- Stop Hook（`auto_save_on_stop.py`）同时更新项目快照

### 修复
- 测试隔离：`isolated_engram` fixture 现在重置 `_session`，防止 atexit 数据泄漏到真实的 `~/.engram/`

## [3.28.0] - 2026-05-23

会话自动跟踪与执行计划修复。

### 新增
- 通过 `_SessionTracker` 实现 MCP server 会话自动跟踪 —— 记录会话期间的所有工具调用
- `atexit` 自动保存：在 MCP server 关闭时持久化会话上下文（工具列表、调用次数、时长）
- Claude Code Stop Hook 脚本（`scripts/auto_save_on_stop.py`）—— 对话结束时保存会话元数据
- 三层会话保护：AI 手动保存（高质量）→ MCP atexit（中）→ Stop Hook（基础）

### 修复
- `prepare_playbook_execution` 现在在核心层自动保存执行计划（此前仅在 MCP 层保存，导致通过 Python API 调用时数据丢失）
- 移除 MCP 层中冗余的 `save_execution_plan` 调用（现由核心层处理）

## [3.27.1] - 2026-05-23

### 修复
- 遥测的 opt-in 现在是正常 setup 向导流程的一部分，不再隐藏在 `--advanced` 之后
- 身份卡内容质量：限制 domains、过滤配置指令、清理 XML 残留

## [3.27.0] - 2026-05-23

执行跟踪、统计 i18n、steps 格式兼容。

### 新增
- Playbook 执行跟踪：`prepare_playbook_execution` → `update_execution_step` → `get_execution_status`
- 带 `t(zh, en)` 的 i18n 模块，用于统计中的双语输出

### 修复
- 在 playbook 参数提取、合并和执行中处理字符串格式的 steps

## [3.26.0] - 2026-05-23

Playbook 生命周期、双语 UX、知识智能。

### 新增
- Playbook 自动提取改进
- 工具登记表作为 Tier-1 知识类型

## [3.25.0] - 2026-05-23

### 变更
- Playbook 自动提取 P0 改进
- 提升 MCP Registry server.json 版本

## [3.24.0] - 2026-05-23

第 2 阶段远程遥测，带 Cloudflare Worker 仪表板。

### 新增
- 通过 Cloudflare Worker + D1 实现的 opt-in 远程匿名使用统计
- 可视化遥测仪表板（中文，密码保护），含 PyPI 下载统计
- 周期性遥测刷新（每 10 次工具调用），防止退出时数据丢失
- `atexit` 处理器作为 MCP server 关闭时的兜底刷新
- `ToolCallTracker.flush()` 上的 `force` 参数，可绕过每日速率限制
- 远程同意：`engram telemetry remote on/off/status` CLI 命令
- 18 个新遥测测试（远程配置、发送器、payload 字段）

### 变更
- `wrap_up_session` 现在强制刷新遥测（此前若当天已刷新则跳过）
- 遥测 payload 包含 `os_platform`、`python_version`、`tools_tier` 字段

## [3.23.0] - 2026-05-23

新知识类型：**Playbook** —— 以独立文件存储的结构化操作流程，便于未来分享。

### 新增
- Playbook 知识类型：带触发关键词的多步骤操作流程
- 独立文件存储（`~/.engram/playbooks/<id>.json`），带轻量索引
- 基于触发词的检索：用关键词锚点实现即时召回（例如搜索「发布 registry」即可找到发布流程）
- MCP 工具：`add_playbook`（Tier-1）、`get_playbooks`、`get_playbook`
- `search_knowledge` 扩展支持 `scope="playbooks"`
- 触发词精确匹配评分加成（每次命中权重 5.0），实现高精度检索
- `export_all` / `import_all` 中的 Playbook 支持，用于备份与迁移
- `update_knowledge` / `archive_knowledge` / `_find_item_by_id` 中的 Playbook 支持
- `evaluate_tiers` 中的 Playbook 层级提升
- 覆盖完整 playbook 生命周期的 15 个新测试

### 变更
- `FIELD_WEIGHTS` 扩展，新增 `triggers`（4.0）和 `description`（2.0）
- `_score_item` 现在处理列表类型字段（向后兼容）
- `_TERM_ALIASES` 扩充了 playbook/publish 词汇

## [3.22.2] - 2026-05-23

搜索发现与转化优化版本。

### 变更
- README 以痛点语言重写，面向 GEO/SEO/AIEO 搜索发现
- 新增按客户端划分的配置块（Claude Code、Cursor、Codex、Claude Desktop、Windsurf）
- FAQ 以搜索优化的问答重写，便于 AI 引用
- 中文 README 与英文版同步
- pyproject.toml 的 description 与 keywords 为搜索发现更新
- MCP Registry 描述更新为「persistent memory」表述

## [3.22.1] - 2026-05-23

MCP Registry 分发版本。

### 新增
- 官方 MCP Registry `server.json`（`.mcp/server.json`）
- README 中的 `mcp-name` 标签，用于 PyPI 所有权验证
- CODE_OF_CONDUCT.md（Contributor Covenant v2.0）

### 变更
- Smithery 列表已发布并设为公开

## [3.22.0] - 2026-05-23

Doctor 升级与上手打磨版本。

### 新增
- **`engram doctor` 功能性检查**：配置健康扫描后，doctor 现在会验证核心库导入、Engram 初始化、身份 profile、quick_context.md 以及 MCP 工具注册
- **Setup 完成后的验证指引**：setup 结束后给出清晰的下一步说明

### 变更
- CI 工作流启用 Node.js 24（`FORCE_JAVASCRIPT_ACTIONS_TO_NODE24=true`），消除 GitHub 弃用警告
- 清理共享指令：删除 30 行过期的版本历史，将 Tier-1 工具列表更新为 13 个工具

### 修复
- 修正 CHANGELOG v3.21.0 的工具数（原为 43→46，现为 45→48）

## [3.21.0] - 2026-05-23

Agent 上下文自动保存版本 —— 恢复丢失的 AI 对话。

### 新增
- **Agent 上下文自动保存**：办公软件式的 AI 会话上下文自动保存。在关键检查点（任务开始、里程碑、方向变更）静默记录工作状态；在工具重启或会话断开后可按需恢复
- **`save_agent_context` MCP 工具**：按工具保存或追加上下文检查点，带 session ID 以支持多检查点会话
- **`get_recent_context` MCP 工具**：在上下文丢失（工具重启、会话断开）后检索最近的会话上下文
- **`list_agent_sessions` MCP 工具**：浏览所有工具中可用的会话记录（仅元数据）
- **`ContextStoreMixin`**（contexts.py）：新 mixin，在 `~/.engram/contexts/{tool}/` 中按工具进行会话文件存储
- 存储：仅追加的 markdown 文件，永不自动过期或自动删除
- 14 个新测试，覆盖上下文保存、追加、恢复、列举和工具隔离
- 全部 3 个上下文工具加入 Tier-1（始终可用）

### 变更
- MCP Tier-1 工具增加：10 → 13（新增 save_agent_context、get_recent_context、list_agent_sessions）
- MCP 工具数增加：45 → 48
- 目录结构：init 时在 `~/.engram/` 下新增 `contexts/`

## [3.20.0] - 2026-05-23

知识健康评分与智能去重版本。

### 新增
- **知识健康评分**：`get_knowledge_overview(section="health")` 现在返回 0–100 的综合 `health_score`，含四维分解：新鲜度（30 天内已复核的占比）、质量（verified 与 staging 之比）、覆盖度（通过香农熵衡量的 domain 多样性）、整洁度（无重复/无归档候选）
- **`suggest_merges` MCP 工具**：对全知识库扫描相似度高于阈值（默认 0.45）的近重复条目。返回可执行的合并命令 —— 每条建议包含 primary/secondary ID、摘要、相似度分数以及一条可直接调用的 `merge_knowledge()` 命令
- 健康评分各维度与 suggest_merges 功能的测试

### 变更
- README 更新，描述健康评分维度与 `suggest_merges` 工具
- MCP 工具数增加：19 读 + 17 写 + 1 web + 4 导入/导出 + 2 工作流 = 43 个工具

## [3.19.0] - 2026-05-23

冷启动优化版本 —— 解决「装了却从未使用」的缺口。

### 新增
- **环境自动探测**：`engram setup` 现在自动检测姓名、邮箱（来自 git config）、技术栈（来自项目文件）、语言偏好（来自提交历史）和提交风格
- **种子知识模板**：Setup 根据检测到的技术栈注入最佳实践 lesson（Python、TypeScript、Go、Rust、Java + 通用），标记为 `staging` 层
- **引导式空状态响应**：在空 Engram 上调用 `get_user_context` 现在返回 5 步 AI 上手指南，而非裸的「no context」消息
- **在 setup 向导结束时自动刷新 `quick_context.md`** —— 所有 AI 工具可立即读取
- **分发监控脚本**（`scripts/metrics.py`）：跟踪 GitHub 流量、PyPI 下载、引荐来源以及本地使用信号
- 4 个新测试，覆盖冷启动函数（探测、种子模板、去重、空目录）

### 变更
- **README 中支持工具表扩展到 13 项**（原为 6 项）：4 个已验证 + 7 个预期可用 + OpenClaw + ChatGPT 兜底
- **「Status」列改名为「Confidence」**，表述更清晰
- Setup 菜单选项现在根据探测到的环境信号预先排序

## [3.18.0] - 2026-05-23

仓库改名、安全加固与 doctor 升级版本。

### 变更
- **GitHub 仓库改名** `Patdolitse/engram` → `Patdolitse/piia-engram`（避免与 Gentleman-Programming/engram 3.7k stars 撞名）
- **模块改名完成**，覆盖所有文件：`engram_core` → `piia_engram`（保留带 `DeprecationWarning` 的向后兼容垫片）
- **`engram doctor` 扩展到 11 个 AI 工具**（原为 6 个）：Claude Code、Cursor、Claude Desktop、Codex + 7 个社区支持（Windsurf、Copilot、Cline、Roo Code、Amazon Q、Augment、Zed）
- **Doctor 输出现在显示 verified 与 community 层级** —— 清晰标注团队已测试 vs 未测试的工具
- **社交预览图更新**为 piia-engram 品牌

### 安全
- **从 git 中移除 20 个被跟踪的结果/数据文件**（基准测试输出、含 LLM payload 的评估日志）
- **清除 4 个硬编码的个人路径**（Windows 用户名），来自报告与文档
- **.gitignore 加固** —— 新增 `.env.*`、`*.pem`、`*.key`、`credentials*`、`secrets*`，以及更广的评估结果模式
- **CI 工作流收紧** —— 在 ci.yml 和 publish.yml 上显式设置 `permissions: contents: read`

### 测试
- **674 通过**，0 失败
- 改名后验证：10/10 项检查 PASS（旧导入、URL、包元数据、CLI 入口点、doctor 覆盖、向后兼容）

## [3.17.0] - 2026-05-23

质量与可靠性版本：657 个测试，96% 覆盖率（所有模块 ≥90%），跨平台 CI 修复，以及达成 43/43 PASS 的 Round 10 检索质量基准。

### 新增
- **冷启动 setup 精简** —— 简化首次运行体验，带引导式 setup 流程
- **Round 10 检索/注入质量基准** —— 7 维、43 个用例的测试套件；在外部 LLM 评判下全部 43 个 PASS

### 修复
- **CI 稳定性** —— 安全的波浪号展开（不在路径字面量的 `~` 上用 `os.path.expanduser`）、测试鉴权加固、作业矩阵从 12→6 以加快反馈
- **跨平台路径解析** —— `_sanitize_project()` 使用 `PureWindowsPath`，使 Windows 路径在所有平台都能正确解析

### 测试
- **657 通过**（从 v3.16.0 的 490 提升；新增 +167）
- 总覆盖率：**83% → 96%**（+13pp）；所有模块 ≥90%
- 关键模块覆盖率：storage 100%、core 95%、reconcile 98%、mcp_server 99%、setup_wizard 93%、reports_identity 100%、stats 100%

### 基准
- Round 10：检索质量 7 维 43/43 PASS（相关性、完整性、噪声、格式、延迟、边界情况、注入安全）

## [3.16.0] - 2026-05-22

代码质量版本：拆分了最后一个单体模块，将 mcp_server 覆盖率提升到生产级，并进行了第三方里程碑评估。

### 变更
- **`reports.py` 拆分为 5 个模块**（1103 行 → 每文件最多 520 行）：
  - `reports.py`（22 行）—— 组合 4 个子 mixin 的薄壳
  - `reports_rarity.py`（85 行）—— `RarityMixin`：质量分类 + `RARITY_TIERS`
  - `reports_review.py`（520 行）—— `ReviewMixin`：HTML 复核页、promote/archive
  - `reports_identity.py`（97 行）—— `IdentityCardMixin`：Markdown 身份卡导出
  - `reports_analytics.py`（310 行）—— `AnalyticsMixin`：健康报告、过期检测、digest、统计
- 公共 API 不变 —— `from piia_engram.reports import ReportsMixin` 仍然可用
- `architecture.md` 更新到 v3.16.0，含新模块图与两级 mixin 图
- README 的「By the numbers」更新到 v3.16.0 统计（490 个测试，83% 覆盖率）
- CONTRIBUTING 测试基线更新：490+ 个测试，83%+ 覆盖率

### 测试
- **490 通过**（从 v3.15.1 的 437 提升；新增 +53）
- 新增 `tests/test_mcp_coverage.py`（53 个测试）—— 覆盖写工具、搜索、复核/合并、身份更新、导入/导出、工作流快捷方式以及全部 7 个 MCP 资源
- `mcp_server.py` 覆盖率：**58% → 86%**（+28pp）
- 总覆盖率：**78% → 83%**（+5pp）

### 评估
- 外部 3-pass 里程碑评估：架构 8.0（+0.5）、安全 8.0（+0.5）、总体 7.53
- v3.14.3 的 5/5 建议已验证修复
- 关键反馈：architecture.md 和 CONTRIBUTING.md 滞后（现已修复）

## [3.15.1] - 2026-05-22

### 修复
- **GBK 控制台安全**：setup 向导中的身份卡预览现在使用 `_safe_print()`，以避免在 Windows 中文控制台上出现 `UnicodeEncodeError`（剥离不支持的 emoji，保留 CJK 文本）

### 改进
- **README**：新增 PyPI 下载徽章、「30 秒」快速开始表述、setup 第 5-6 步（隐私 + 身份卡预览）、将「By the numbers」更新到 v3.15.0 统计（437 个测试）、新增 CLI 命令参考章节
- **README.zh-CN.md**：同步所有英文 README 改进
- **CONTRIBUTING 基线**：394+ → 437+ 个测试

## [3.15.0] - 2026-05-22

聚焦隐私的功能版本：opt-in 匿名使用统计、reconcile 授权关卡、setup 向导隐私步骤。通过跨 AI 咨询设计（综合 4 项独立 AI 评估）。

### 新增
- **匿名使用统计（第 1 阶段：仅本地日志）** —— `telemetry.py` 模块
  - 默认关闭；在 `engram setup` 第 5 步或通过 `engram telemetry on` 选择开启
  - 仅收集 4 个字段：工具调用分布（成功/错误计数）、知识条目总数、engram 版本、每日匿名 ID
  - 每日 ID 通过 `HMAC(local_uuid, date)` 生成 —— 无法跨天关联
  - Payload 校验器拒绝 >200 字符或含自然语言模式的字符串（不可能泄露内容）
  - 所有数据存储在本地 `~/.engram/telemetry.log`（JSONL，人类可读）
  - **无网络请求** —— 第 2 阶段以 30 天 + 5 名用户分享日志为前置条件
  - CLI：`engram telemetry status|preview|on|off`
  - 环境变量覆盖：`ENGRAM_TELEMETRY=0|1`
- **Reconcile 授权关卡** —— `reconcile.py`
  - `reconcile_memories()` 和 `reconcile_ai_configs()` 现在需要显式授权
  - 通过 `ENGRAM_RECONCILE` 环境变量或 `telemetry_config.json` 偏好控制
  - 默认：已授权（对现有用户向后兼容）
  - 新用户在 setup 期间显式选择
- **Setup 向导第 5 步：隐私偏好**
  - [1] 跨工具记忆同步授权（默认：是）
  - [2] 匿名使用统计（默认：**否**）
  - 数字选择 UI（无自由文本输入）
- **ToolCallTracker 接入 MCP server** —— 10 个 Tier-1 工具被插桩成功/错误跟踪；在 `wrap_up_session` 期间自动刷新
- 内部遥测规划笔记（分阶段推出 + 决策关卡标准）

### 变更
- `README.md` / `README.zh-CN.md`：更新「0 网络调用」说法以反映 opt-in 统计；FAQ 重写
- `SECURITY.md`：从「无遥测」更新为描述 opt-in 匿名统计，含 preview/off 说明
- `docs/comparison.md`：将「无可关闭的遥测」说法更正为描述 opt-in 模型

### 测试
- **424 通过**（从 v3.14.4 的 394 提升；新增 +30）
- 新增 `tests/test_telemetry.py`（30 个测试）：配置持久化、环境覆盖、每日 ID 属性、payload 校验（长度/语言/嵌套）、build_payload 关卡、本地日志追加、preview、ToolCallTracker 生命周期、opt-out 安全
- CONTRIBUTING 基线提升：394+ → **424+ 个测试**

## [3.14.4] - 2026-05-22

由 v3.14.3 里程碑评估驱动的补丁。处理了两个高严重度发现；完整回归上下文已内部记录。

### 安全
- **`crypto.py`：`DecryptionError` + `strict=True` 模式**。默认的 `decrypt()` 在失败时仍返回原始密文（向后兼容的警告 + 透传），但新调用方现在可选择 `decrypt(value, strict=True)` / `decrypt_fields(..., strict=True)` 以改为抛出 `DecryptionError`。使用 `raise from None` 以避免泄露关于哪个阶段失败的时序预言机信息（b64 / 密钥派生 / AEAD tag）。
- 默认行为为任何可能已依赖它的调用方保留向后兼容，但 docstring 现在明确警告：「callers that don't validate the prefix after this call may treat ciphertext as plaintext — prefer strict=True in new code.」

### 修复
- **README MCP 工具数不一致**。README 的「By the numbers」声称 45 个工具，而别处说 43 个；实际数量为 **43**（`grep -c '^@mcp.tool' src/piia_engram/mcp_server.py`）。所有文档现已统一为 43：
  - `README.md` 和 `README.zh-CN.md` 的量化章节 + 对比表
  - `docs/comparison.md`
  - `docs/architecture.md`（3 处引用）
  - 内部覆盖率 + 评估笔记（带明确的勘误说明）

### 测试
- **394 通过**（从 v3.14.2 的 386 提升；v3.14.3 仅文档）
- `tests/test_crypto.py` 中新增 `TestDecryptionStrict` 类（8 个测试）：错误密钥抛出、坏 payload 抛出、截断 payload 抛出、strict 模式下无前缀透传、正常路径往返、默认模式不变、`__cause__` 为 None（无时序泄露）、`decrypt_fields(strict=True)` 抛出且不改动输入 dict
- CONTRIBUTING 基线提升：386+ → **394+ 个测试**

### 文档
- v3.13.2 → v3.14.3 的里程碑评估收口（外部多轮审查）
  - 架构评分：5.4 → 7.50（+2.10，最大变动）
  - 总体：6.9 → 7.90（+1.00）
  - 自评校准偏差从 +1.7（安全盲点）收窄到 −0.5（现在略偏保守）
  - v3.13.2 的 15/21 个问题标记为 `fixed`，5 个 `partial`，1 个 `unverified`，0 个 `regression`
  - 为 v3.15.0 提取的路线图项：拆分 reports.py（1103 行）、明确 Mixin 依赖、新增 SSE 集成测试、mock LLM 提取

## [3.14.3] - 2026-05-22

### 文档
- 新增 `docs/architecture.md` —— 30 秒心智模型图、完整模块图（v3.14.1 重构后）、三条规范数据流（冷启动 / 捕获 / 复核）、存储布局、MCP 面、约定、「在哪里添加东西」矩阵
- 新增 `docs/comparison.md` —— 与 Letta、Mem0、Cline memories、Claude Code memory 的事实性并排对比；明确的「何时该选别人」章节；身份层 vs 记忆层的架构表述
- README 升级：对比表扩展到 5 个竞品，维度更清晰（用途、本地性、加密、知识层级、冲突检测）；新增「By the numbers」章节，含 v3.14.2 量化说法（45 个 MCP 工具、386 个测试、78% 覆盖率、PBKDF2 600k、< 100ms 冷启动、核心 0 网络调用）；中英双语
- README FAQ：解释 `piia-engram` 这个 PyPI 名称与「Engram」产品品牌的关系（英文 + 中文）

### 测试
- 不变 —— 386 通过（本版本无代码改动）

## [3.14.2] - 2026-05-22

### 测试
- **386 通过**（从 v3.14.1 的 329 提升，新增 +57）
- 新增 `tests/test_mcp_tools.py`（37 个测试）—— 直接覆盖 MCP 工具封装：身份读取、知识读写、搜索、上下文、错误捕获、Tier-1 过滤、路径校验
- 新增 `tests/test_review_page_xss.py`（10 个测试）—— 验证 `_esc` 转义可防止复核 HTML 页中的 HTML / 属性注入（lesson 摘要、decision 标题、domain 标签、profile 字段、source_tool、与号、CJK 透传）
- 扩展 `tests/test_crypto.py`（+10 个测试，现为 19）—— v1↔v2 混合字段解密、v1→v2 重加密升级、Unicode（emoji/CJK/RTL/组合字符）、坏 base64 / 截断 payload / 未知前缀透传、非字符串字段跳过、迭代次数固定、默认前缀为 v2 契约

### 安全
- **路径校验**：`mcp_server.py` 中新增 `_validate_path` 辅助函数，拒绝用户提供路径中的 NUL 字节。应用于 `import_engram`、`export_engram`、`save_project_snapshot`。Engram 仍是本地优先（不是沙箱），但空字节处理现在符合 OWASP 对跨越信任边界路径的指引。

### 文档
- 发布首个测试覆盖率基线，并在内部记录剩余缺口
- 新增 `.coveragerc` —— 固定源根与排除规则，使未来运行可复现
- CONTRIBUTING 基线提升：329+ 个测试 → 386+ 个测试，要求 78%+ 覆盖率

## [3.14.1] - 2026-05-22

### 重构
- **`core.py` 拆分**：4277 → 1083 行（-74.7%），通过 mixin 模式抽取为 7 个模块。公共 API 不变 —— 所有来自 `piia_engram.core` 的导入通过 re-export 继续可用。
  - `storage.py`（224）—— 常量 + I/O 原语（`_read_json`、`_write_json`、`_engram_root` 等）
  - `retrieval.py`（639）—— `RetrievalMixin`：搜索、评分、分词、批量操作、冲突检测
  - `context.py`（688）—— `ContextMixin`：`generate_context`、摄取 + 独立的 `extract_knowledge` / `ingest_extraction`
  - `reconcile.py`（425）—— `ReconcileMixin`：外部 AI 记忆 + 配置文件同步
  - `reports.py`（1103）—— `ReportsMixin`：复核 HTML、身份卡、健康、统计、知识 digest
  - `compat.py`（318）—— OpenClaw / OCA 迁移函数
  - `core.py`（1083）—— `Engram(RetrievalMixin, ContextMixin, ReconcileMixin, ReportsMixin)` 门面

### 安全
- **PBKDF2 迭代次数：100,000 → 600,000**（OWASP 2023+ 推荐下限）。新加密使用 `enc:v2:` 前缀。
- **向后兼容**：`enc:v1:` 密文（遗留 100k 迭代）继续可解密。旧数据在该字段下次写入时重加密为 v2。

### 修复
- **Schema 版本比较**：`_migrate_v1_to_v2` 使用了字典序字符串比较（`"10.0" < "2.0"`）。现在通过 `_parse_schema_version` 解析为元组。

### 变更
- **`print(file=sys.stderr)` → `logging`**，覆盖所有 piia_engram 模块（audit、compat、context、crypto、mcp_server、setup_wizard、stats、storage）。每个模块获得 `logger = logging.getLogger(__name__)`。库的输出现在尊重宿主应用的 logging 配置。

### 测试
- **329 通过**（从 v3.14.0 的 328 提升）
- 新增：`test_v1_ciphertext_still_decrypts` —— 验证 PBKDF2 升级后对遗留 v1 密文的前向解密

## [3.14.0] - 2026-05-22

### 破坏性变更
- **加密快速失败**：当设置了 `ENGRAM_SECRET` 但缺少 `cryptography` 包时，`EncryptionEngine` 现在抛出 `RuntimeError`。此前它会静默禁用加密，存在明文存储风险。

### 安全
- **时序攻击修复**：SSE token 比较从 `==` 改为 `secrets.compare_digest`
- **SECURITY.md 更正**：「Fernet」→「AES-256-GCM」以匹配实际实现
- **SSE 加固**：`0.0.0.0` 绑定会发出 HTTPS 警告；新增 `ENGRAM_CORS_ORIGINS` 环境变量用于跨域限制
- **sys 导入修复**：`core.py` 缺少顶层 `import sys` —— 错误处理器本会抛出 `NameError` 而非记录日志

### 修复
- `_apply_tool_tier` docstring 更正（核心是默认值，而非全部）
- 移除 mcp_server.py 启动同步块中冗余的 `import sys as _sys`
- README：「100% local」→「local-first」（如实说明 `read_web_content` 的网络路径）
- README：「automatically」→「one tool call away」（知识继承需要显式调用）
- README：过期知识天数 90 → 30（匹配 `STALE_KNOWLEDGE_DAYS` 常量）
- README FAQ：安装路径统一为 `pip install piia-engram && engram setup`
- README：新增带 JSON 片段的 `ENGRAM_TOOLS=all` 配置示例
- README：在 SSE 安全说明中新增 `ENGRAM_CORS_ORIGINS`
- 所有修复同时应用于英文和中文 README

### 测试
- 328 通过（从 v3.13.2 的 327 提升）
- 新增：`test_secret_without_crypto_raises` —— 验证缺少 cryptography 时的快速失败

### 文档
- v3.13.2 里程碑评估收口（内部记录）

## [3.13.2] - 2026-05-22

### 测试
- **327 通过**（从 v3.13.1 的 281 提升）—— 46 个新测试，覆盖关键算法缺口
- 新增：7 个 `_score_item` 测试（字段权重、访问加成、多词覆盖、CJK 查询）
- 新增：4 个 `search_knowledge` 测试（排序、CJK 搜索、别名展开、阈值过滤）
- 新增：4 个 `_detect_decision_conflicts` 测试（相同/不同 domain、重叠 domain）
- 新增：4 个 `_detect_lesson_conflicts` 测试（否定/肯定标记、CJK、domain 分离）
- 新增：7 个 `generate_context` 测试（空 profile、token 预算、冲突章节、章节包含）
- 新增：8 个 `ingest_notes` 测试（decision/lesson 触发、短行跳过、去重、CJK 触发）
- 新增：4 个 `_infer_domain` 测试（单/多匹配、兜底行为）
- 新增：4 个 `_bigram_similarity` 测试（完全相同、空、部分、完全不同）
- 新增：2 个 `evaluate_tiers` + 1 个驱逐测试（staging 优先驱逐策略）

## [3.13.1] - 2026-05-22

### 修复
- **CJK 行分类**：中文行（例如「我是全栈开发者」）在规则文件导入时被错误跳过，因为最小长度阈值（8 字符）未考虑 CJK 字符密度。现在对 CJK 文本使用 4 字符阈值。
- **规则目录通配**：`reconcile_ai_configs` 现在能正确从目录式配置（例如 `~/.cursor/rules/*.mdc`）导入规则文件，而非静默跳过。
- **过期知识显示**：剩余的 3 处硬编码「30 天」字符串现在一致地使用 `STALE_KNOWLEDGE_DAYS` 常量。

### 测试
- 281 通过（从 v3.13.0 的 258 提升）
- 新增：22 个参数化 `_classify_line` 测试，覆盖 CJK、用户身份、项目规则、跳过和歧义情况
- 新增：2 个 `_scan_rule_files` 测试（项目检测 + 微小文件跳过）
- 新增：`reconcile_ai_configs` 目录通配测试

## [3.13.0] - 2026-05-22

### 破坏性变更
- **默认工具集改为 Tier-1 Core（10 个工具）**。此前默认加载全部 43 个工具。在你的 MCP 配置 `env` 中设置 `ENGRAM_TOOLS=all` 以恢复完整集。若你的配置未指定 `ENGRAM_TOOLS`，`engram doctor` 会显示一条信息提示。

### 变更
- **Tier-1 工具集修订**：新增 `wrap_up_session`（会话生命周期）和 `update_identity`（profile 更新）；移除 `extract_session_insights` 和 `export_engram`（移至 Tier-2）
- **快速开始简化**：`pip install piia-engram && engram setup` 即完整流程；手动 MCP JSON 配置移入可折叠章节
- README 工具表重新组织：Tier-1 作为主表，Tier-2 放入可折叠的 `<details>` 章节

### 改进
- 当配置缺少 `ENGRAM_TOOLS` 设置时，`engram doctor` 显示信息提示
- 抽取 `MAX_KNOWLEDGE_ENTRIES` 常量（此前在 11 处硬编码为 `200`）

## [3.12.3] - 2026-05-22

### 修复
- **JSON 损坏日志**：`_read_json()` 现在在解析失败时向 stderr 发出警告，而非静默返回空数据
- 最后 3 个静默异常块（stats.py、crypto.py）现在记录到 stderr —— 所有源文件**零静默异常**

### 改进
- 抽取 `SEARCH_RELEVANCE_THRESHOLD`、`STALE_KNOWLEDGE_DAYS` 和 `MAX_KNOWLEDGE_ENTRIES` 为模块常量（此前共在 17 处硬编码）
- CI 工作流：新增 pip 缓存以加快运行
- README 工具表现在列出全部 43 个工具（此前缺少 `apply_review` 和 `request_outline_review`）
- 用正确的导入替换 `__import__('sys')` 技巧

### 测试
- 258 通过（从 v3.12.2 的 242 提升）
- 新增：12 个 staging/review/rarity 工作流测试（classify_rarity、evaluate_tiers、apply_review、promote_knowledge）
- 新增：3 个 export_all/import_all 错误处理测试

## [3.12.2] - 2026-05-22

### 新增
- **搜索别名展开**：16 个新 CJK/英文别名对（js→javascript、db→数据库、部署→deploy、前端→frontend 等）
- **CJK 三元组别名查找**：3 字符中文词（例如「数据库」）现在能在搜索时正确展开为英文别名

### 改进
- 移除冗余的 `test.yml` 工作流 —— `ci.yml` 已覆盖 3 OS × 4 Python 版本

### 测试
- 242 通过（从 v3.12.1 的 224 提升）
- 新增：16 个 `export_to_openclaw`、`import_from_openclaw`、`migrate_from_oca_memory`、`increment_domain_usage` 测试
- 新增：2 个别名展开测试（缩写 + 跨语言搜索）

## [3.12.1] - 2026-05-22

### 修复
- **搜索排序**：多词查询现在通过覆盖加成正确地优先匹配更多查询词的条目（D6-RANK-01 基准修复）

### 改进
- pyproject.toml 中的 SPDX license 格式（消除 setuptools 弃用警告）
- pytest `pythonpath` 配置替换所有测试文件中的 `sys.path.insert` 技巧

### 测试
- Round 10 基准：43/43（100%），从 40/43 提升

## [3.12.0] - 2026-05-22

### 改进
- 冷启动空状态指引：可执行的下一步（update_identity / engram setup），而非裸警告
- 所有静默的 `except Exception: pass` 块现在记录到 stderr 以便调试
- Python 3.13 加入 CI 测试矩阵和 PyPI classifiers

### 测试
- 212 通过（从 v3.11.2 的 193 提升）
- 新增：`test_stats.py` —— 11 个测试，覆盖 stats 模块（API mock）
- 新增：3 个 `engram doctor` 测试（健康配置、遗留名称、无效路径）
- 新增：5 个边界情况测试（token 预算、CJK 冲突、配置大小限制）

### 文档
- 双语 issue 模板（bug 报告 + 功能请求）
- 带安全检查清单的双语 PR 模板
- 将 9 个独立的 RELEASE_NOTES 文件合并到 CHANGELOG.md
- 复核工具的双语 docstring

## [3.11.2] - 2026-05-22

### 安全
- `export_identity_card()` 现在尊重 `trust_boundaries.restricted_fields`
- `get_profile` MCP 工具默认改为 `safe=True`
- `engram://identity/profile` 资源端点现在返回安全（已过滤）的 profile
- 在 `update_profile`、`update_preferences`、`update_trust_boundaries`、`update_quality_standards` 上进行字段白名单校验
- `reconcile_memories` 跳过 > 10 KB 的文件；`reconcile_ai_configs` 跳过 > 50 KB 的文件
- 每次 reconcile 运行后写入审计日志

### 测试
- 193 通过（7 个新安全测试）

## [3.11.1] - 2026-05-22

### 变更
- 为 PyPI 提升版本（3.11.0 文件名已被占用）

## [3.11.0] - 2026-05-22

### 新增
- **知识冲突检测** —— `generate_context()` 对矛盾的 decision（同 domain + 相似问题 + 不同 choice）和矛盾的 lesson（情感不对称）发出警告
- **Token 预算控制** —— `generate_context(max_tokens=N)` 优先丢弃低优先级章节；11 个章节按优先级排序
- **Staging 待办提醒** —— `wrap_up_session` 和 `generate_context()` 提示未复核的自动导入条目
- **简化的 rarity 系统** —— 3+1 层（legendary/epic/rare + staging 灰色）；截断时 staging 优先驱逐
- **自动同步** —— `reconcile_memories()` + `reconcile_ai_configs()` 从 Claude Code memory、CLAUDE.md、.cursorrules 等导入
- **交互式复核页** —— 基于浏览器的知识复核，带 domain 分组、rarity 徽章、保留/归档切换
- SECURITY.md —— 双语漏洞报告政策
- NOTICE —— Apache 2.0 归属文件

### 修复
- **P0**：截断现在优先驱逐 staging 条目（永不丢弃 verified 知识）
- **P1**：移除 staging 自动提升；提升仅通过 `evaluate_tiers()`
- **P1**：XSS —— 所有用户可控的 HTML 字段通过 `_esc()` 转义，包括 domain 分组标题
- **P1**：归档假成功 —— `apply_review` 正确检查 `result.get("error")`
- **P1**：Frontmatter 解析 —— 内容正文中的 `---` 不再切换 frontmatter 模式
- **P1**：嵌套项目路径 —— 贪婪递归的 `_decode_claude_project_name()`
- **P2**：复核页 `access_count` 污染 —— `generate_review_page()` 使用 `_update_access=False`

### 测试
- 186 通过；Round 10 基准 7 维 43/43

## [3.10.1] - 2026-05-19

### 修复
- 上下文质量热修复：lesson 分配、domain 清理、空 profile 指引

## [3.10.0] - 2026-05-18

### 新增
- 双语 MCP 工具描述（中文 + 英文）
- 带编号菜单选择的双语 setup 向导
- 用于远程部署的 SSE 传输模式
- 基于 token 的鉴权中间件

### 测试
- Round 9 生命周期验证：T1 10/10，T2 20/20

## [3.9.0] - 2026-05-15

### 新增
- 带智能扫描 + 拆分导入的 10 分钟惊喜上手
- setup 期间自动检测既有 AI 工具配置

## [3.8.1] - 2026-05-13

### 修复
- AI 上下文注入不再污染过期检测

## [3.8.0] - 2026-05-12

### 新增
- 知识生命周期工具：`review_knowledge`、`get_stale_knowledge`
- `get_decisions` 和 `add_decision` 上的 domain 参数
- 多标签 domain 支持（逗号分隔）

### 测试
- Round 7：domain 软化 T1 15/15，T2 19/20
- Round 8：decisions domain T1 8/8，T2 20/20

## [3.7.0] - 2026-05-09

### 新增
- 优化的工具描述与工作流快捷方式（39 个工具）
- Round 6 全覆盖基准：39 个工具，88 个场景，98.9% 准确率

## [3.6.0] - 2026-05-07

### 修复
- 在冷启动上下文与身份卡中包含 decisions

## [3.5.1] - 2026-05-05

### 新增
- 上手种子知识、MCP 工具分层、收窄 ICP

## [3.5.0] - 2026-05-03

### 新增
- 将定位锐化为 AI 身份层

## [3.4.0] - 2026-04-30

### 新增
- 个人知识卡（PKC）导出与身份卡改进

## [3.3.0] - 2026-04-27

### 新增
- 所有读/写操作的审计日志

## [3.2.0] - 2026-04-24

### 新增
- 对敏感 profile 字段的静态加密（AES-256-GCM）

## [3.1.0] - 2026-04-21

### 新增
- 信任边界与受限字段

## [3.0.0] - 2026-04-18

### 变更
- 重大架构重写：MCP 原生、模块化核心引擎
- 知识以结构化 JSON 存储（lessons + decisions）

## [2.9.0] - 2026-04-15

### 新增
- 加权多词搜索 + `find_similar_knowledge`

## [2.6.0] - 2026-04-12

### 新增
- 加权搜索评分

## [2.5.0] - 2026-04-09

### 新增
- 批量知识导入 + 笔记摄取

## [2.4.0] - 2026-04-06

### 新增
- 双向知识链接

## [2.3.0] - 2026-04-03

### 新增
- 知识质量：老化、digest、报告导出

## [2.2.0] - 2026-03-31

### 新增
- 原子写入、文件锁、restricted_fields 强制执行

## [2.1.0] - 2026-03-28

### 新增
- 知识搜索、生命周期管理、健康报告

## [2.0.0] - 2026-03-25

### 新增
- 首次发布：带 profile、工作风格、lessons、decisions 的 AI 身份层
- 带 stdio 传输的 MCP server
- Apache 2.0 许可证
