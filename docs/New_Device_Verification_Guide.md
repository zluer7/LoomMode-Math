# LoomMode-Math 新设备独立验证

在一台此前未配置本项目的普通 Windows 设备上，用 [GitHub Release `v1.0.1-rc.1`](https://github.com/zluer7/LoomMode-Math/releases/tag/v1.0.1-rc.1) 的产品 ZIP、外部 SHA-256 和交付清单完成验收。使用自己的 Windows 用户会话、实际已登录的 Codex 订阅、本机 Python 和 Git。所有项目输入和权限均在新设备建立。先离线安装，再领取本次运行授权。[快速安装](QUICK_START.md)

## 建议题面

将以下题面原样保存为 UTF-8 `problem.md` 并记录其 SHA-256。

> 对任意整数 $n\ge 2$ 及任意实数向量 $x=(x_1,\ldots,x_n)$，令 $\bar x=n^{-1}\sum_{i=1}^n x_i$。求使 $\sum_{i=1}^n(x_i-\bar x)^2\le C_n\sum_{i=1}^{n-1}(x_{i+1}-x_i)^2$ 对所有 $x$ 成立的最小常数 $C_n$，并完整刻画等号。证明须处理两端边界和 $n=2$。允许使用有限维实对称矩阵谱定理和初等三角恒等式。若用外部图谱结论，说明确切来源、编号惯例、假设及其与本题归一化的关系。说明 $n\to\infty$ 时常数的主阶与一个有限差分用途。

这是有限差分稳定性中的尖锐 Poincaré 不等式。请在本轮委托中要求书面证明、可追溯来源，以及根任务结算后一次由 Promoter 根据实际报告派生的只读核验。后继应复核等号条件和端点，引用原报告及原检查点。无需预列后继编号或提供解法。

## 组合场景装配

1. 按 [用户指南](User_Guide_zh.md) 给协调者一次真实委托。授权公开数学检索、一个根任务及其至多一个只读验证后继、固定本地检查和本地 Git 检查点。写明本次窗口、合法订阅、使用期限和额度。可在确实同意时使用 4 小时、最多 60 回合、每回合最多 300 秒、额外直接收费 0，计划和验收软窗口各 300 秒。授权应覆盖等待和人工换聊天的时间。保存原始消息和开始、截止的实际带时区值。
2. 按 [原装配步骤](Agent_Test_Install.md#3-prepare-fresh-isolated-work-only-after-later-authorization) 建立新项目的独立 Workspace、Records、Runtime 和原始输入目录，并指定一个尚不存在的绑定输出目录。下表可用 `NDV / A / A1`、Stage `NDV-A1`、根任务 `NDV-A1-A1` 和 Caller `NDV-A1-coordinator`。所有身份在同一配置中保持一致。Workspace 保存冻结题面、标为 `PENDING` 的 `proof.md` 和固定 `fixed_check.py`。检查脚本校验原题 SHA-256 及证明报告含 `## Statement`、`## Proof`、`## Scope and limitations` 且已移除 `PENDING`。用当次授权初始化本地 Git、设置本地提交身份并提交原始三文件。只给根任务写入和暂存 `proof.md` 的权限。
3. 从包内 `config/agent_test_request.example.json` 和 `config/agent_test_resource.example.json` 建立真实请求。文件引用均为 `{"path":"本机实际绝对路径","sha256":"原文件小写 SHA-256"}`。用本设备实体路径和摘要固定 Python、Codex 二进制，记录 `codex --version` 的数字版本并先核对登录和适用协议。在请求的 `codex` 加 `bounded_host_file_edits: true`。固定测试 `argv` 使用实际 Python 路径加 `-I`、`-B`、`fixed_check.py`，`cwd` 为 `.`，`timeout_seconds` 为 45。策略设 `readable` 为 `problem.md`、`proof.md`，`writable`、`stageable` 均为 `proof.md`，`commit_messages` 为 `[NDV-A1-A1] Record verified proof` 的单元素列表，`allow_no_dev_change: false`，顶层 `local_commit_authorized: true`。根任务 Stage Authority 要求正常计划、使用随包专业检索、执行固定检查、独立数学审查和阶段交付。保留实际 `owner-stage`、`approved-resources`、`resource-supplement` 引用。要求 Promoter 仅在根报告获接受且已登记检查点后按已发现的核验需要选择一个派生任务，沿用原记录与额度。
4. 从实际整体授权派生下列文件和请求引用。以下身份以本指南示例为准，路径值由协调者从新现场填写。

| 请求字段 | 固定文件内容 |
| --- | --- |
| `public_math_research` | `origin` 为 `OWNER_PUBLIC_MATH_RESEARCH`，另含 `project`、`stage_id`、`workspace`，精确匹配本次配置。 |
| `followup_scope_grant` | `origin` 为 `OWNER_SCOPE_GRANT`，`scope` 为 `STAGE`，`scope_id` 为 `NDV-A1`，`project` 为 `NDV`，`workspace` 为实际绝对路径，`major_phase` 为 `NDV-A`，`stage_ids` 为 `["NDV-A1"]`，`series_ids` 和 `task_ids` 为空数组，`relationships` 为 `{}`。另在请求顶层设 `followup_verification_checkpoint: true`。 |
| `soft_window_policy` | `origin` 为 `OWNER_STAGE_SOFT_WINDOWS`，`scope_grant_ref` 为 `owner-stage`，`scope_grant_sha256` 为 Stage Authority 的实际摘要，`review_seconds`、`acceptance_seconds` 为真实授权的整数值。 |

5. 确认实时授权后运行以下命令。`$package` 指向解压目录，`$testPython` 指向新 venv 的 Python，`$request`、`$bindingDir`、`$ownerSha` 为本次请求、全新绑定目录与 Owner 原件摘要。普通单证明可直接用 `loommode_coordinate.py prepare`。组合场景使用现有 `agent_test_setup.py` 入口装配检索和动态后继。

```powershell
& $testPython -B "$package/tools/agent_test_setup.py" --request $request --target $bindingDir --activate --owner-source-sha256 $ownerSha
$binding = Join-Path $bindingDir 'canonical-binding.json'
$coordinate = Join-Path $package 'tools/loommode_coordinate.py'
& $testPython -B $coordinate control --binding $binding --op preflight
& $testPython -B $coordinate control --binding $binding --op serve
```

保持 `serve` 所在普通 Windows 终端和设备在线。在另一个终端对同一绑定查 `status`，将实际 `revision` 放入 `{"op":"start","scope":"current_stage","expected_revision":"实测 revision","automatic":true}`，作为一条 `control --binding … --frame …` 请求传入。准备能及时观察的协调客户端，实际转达两个窗口并按真实 ID 登记。命令、查询和控制见 [启动与接续](LoomMode_Math_Phase1_Startup.md)。用户在正常推进时无需逐步发指令。

## 一次运行的通过证据

| 检查 | 记录 |
| --- | --- |
| 新设备安装与启动 | GitHub Release 的 URL、Tag、ZIP SHA-256、内清单校验、新 venv 导入、真实预检、单一前台 Host 和 START 回执。 |
| 本地自主专业检索 | 记录角色通过包内工具获得的真实 Crossref 或 arXiv 书目，以及可取得的版本化正文或官方 Lean/Mathlib 源码。记录引理的具体定位及证明消费位置。可合法获得的外部原文也可由协调者核对。分别记录摘要、全文不可得及实际读取。 |
| 多角色、动态接续与独立审查 | 保留根任务固定检查、原独审、接受和 Git 检查点；核对后继由正式选择派生、实际引用根报告与检查点、同账本累计以及只读检查点回执。核对阶段独审与最终交付。 |
| 无人值守 | 让正常推进跨过多个真实角色回合，记录起止、自动推进及预算。记录实际通知和这次特意进行的控制操作。 |
| 暂停、恢复及跨聊天 | 在阶段未完成时用 `pause` 等到 `PAUSED`。另开一个真实 Codex 聊天，携带原绑定、endpoint 和最后一条账本回执。由新聊天再次查状态、核对同一 Host 和 Writer，执行 `resume` 并收取下一次自然推进。不要重复发 START。 |
| 交付与清理 | 保存证明、独立核验、Stage Record、Owner 通知与到期或明示接受回执。正常关闭并核验 Host 退出、Writer 释放和 endpoint 移除。保留私有原件，外发时使用删敏摘要。 |

独立验收方在交付后核对常数 $C_n=[2-2\cos(\pi/n)]^{-1}$，等号向量为常向量加上 $\cos(\pi(i-\tfrac12)/n)$ 模式的任意倍数，并核对主阶 $n^2/\pi^2$。核对路径 Laplacian 的度为 1 的端点，特别检查 $n=2$。可用图谱教材交叉确认，测试时只把冻结题面交给研究角色。[Brouwer 与 Haemers，第 1.5.4 节](https://aeb.win.tue.nl/2WF02/spectra.pdf#page=19)

报告按各条记录通过、未验证或失败。若本轮未取得后继、可复用来源或新聊天接续，保存实际停点及原因。新设备验收通过后安排 Release 转正式；本轮验证使用单个项目。
