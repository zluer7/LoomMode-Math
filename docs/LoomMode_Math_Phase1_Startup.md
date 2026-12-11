# LoomMode-Math 第一阶段启动与接续

## User inputs

提供独立工作目录、权威数学题面及其版本、期望成果和有效授权。成果可指定为方法评估、书面证明、计算证书或 Lean 形式化。题面版本、允许依赖或授权有实质缺项时，应集中澄清。当前 2.0.0 的受管单任务路线还要求操作者准备明确的可写路径、固定测试和任务收束条件。Owner 指定的资源限时按授权原件转录。 [受管单任务指南](MANAGED_TASK.md)

## Trusted defaults

第一阶段产品应从可信本机配置派生安装位置、Python 与 Codex 路径、角色绑定、目录映射和可机械推导的技术参数。实际授权决定工作区、允许的操作、资源和有效期。运行前核对当前工具版本、Codex 登录以及配套组件。完整工作包提供工具、配置和角色，独立 wheel 提供 Python 包。构建记录中的 Python 与打包工具版本用于追溯原构建。 [快速开始](QUICK_START.md) · [构建记录](../BUILD.md)

## Managed result

先核对实际产物、原固定测试结果和执行报告，再查 Promoter Result Gate 及 `TASK_ACCEPTED` 回执。记录应注明证据来自实际受管运行、直接本地核验、历史结果、静态预检或合成检查。安装、导入和静态预检可验证各自的工具或配置事实。认证和 app-server 协议兼容性需要实际运行证据，数学成果和阶段验收各有独立要求。 [项目说明](../README.md) · [受管单任务指南](MANAGED_TASK.md)

## 启动已有委托

把完整目标、原题、独立工作目录、资源边界及保留给 Owner 的重大事项一次交给受信操作者。阶段计划、任务拆分、普通技术选择与授权内纠正由团队在现有合法路由内办理。准备人员据已有本机配置和真实授权装配 Product 绑定并保存预检，使用普通 Windows 独立终端运行 `serve`，在另一个终端以同一绑定和实际 endpoint 查询状态。

单次人工试用使用 `automatic=false` 并按原 2.0.0 指南逐次 `advance`。具有整体委托的 Product 可用 `automatic=true`，按实际绑定选择 `current_stage`、`major_phase` 或 `explicit_bounded_scope`。普通调度直接接续。明确的 Owner 审阅窗口按照原件执行。符合本地 Git 授权并通过实际 Result Gate 和固定检查后，Host 才能保存相应检查点。 [受管单任务指南](MANAGED_TASK.md)

## Codex 统一协调入口

用户提供独立的新项目目录、冻结命题和真实整体授权。书面证明是下列入口的默认交付。若用户要求 Lean、外部计算、网络检索或其他特殊成果，继续使用相应的原装配入口和实际授权。

协调者保留实际授权原件。基本字段为 `stage_id`、原件路径与摘要 `owner_source`、时区明确的 `authorized_at_utc` 和本地检查点真实允许时的 `local_commit_authorized: true`。普通委托省略 `valid_until_utc`、`limits`、`review_seconds` 和 `acceptance_seconds`。仅转录 Owner 明确指定的有效期、限额或配对审阅窗口。现有订阅的实际使用许可由 Caller 在实际派发处核验。

一次环境准备后，从可信本地配置复用 Python 文件定位和 SHA-256，以及现有 `codex` 安装配置。技术配置为 `{"python":{"path":"...","sha256":"..."},"codex":{...}}`，后者与 `agent_test_setup.py` 原 schema 相同。

```powershell
python -B tools/loommode_coordinate.py prepare --directory PROJECT_DIRECTORY --problem PROBLEM.md --authorization APPROVED_INTAKE.json --profile TRUSTED_PROFILE.json
python -B tools/loommode_coordinate.py control --binding BINDING_JSON --op preflight
python -B tools/loommode_coordinate.py control --binding BINDING_JSON --op serve
```

最后一条在普通 Windows 独立持久终端执行。查询实际修订号，以已显示授权范围和原 `--frame` 发出自动 START。普通阶段通知从 `control --op status` 的 `facts.owner_notice` 读取，无需送达登记。只在 Owner 明确委托的审阅窗口中，按实际通知使用 `notice` 观察与原窗口登记入口。撤销和反对沿用 Canonical Owner 请求。

换对话时交接原绑定与实际 endpoint，仍用同一入口查询、暂停、恢复和正常结束。核对受管接受、检查点、Stage Record 和最终通知后交付。归档实际运行的这些回执和原结果。结构固定测试只验证题面字节和基本交付结构，数学正确性以适用独立审查及具体证明为依据。

## Product 检查点试用

使用已经准备好的 Product 绑定，在普通 Windows 独立终端运行 `serve`。从另一终端对原 endpoint 调用 `--op status`，先看输出的 `summary`，再从 `facts` 核对当前任务、最近已接受报告、固定测试和 Writer。正常运行只操作这份绑定与 endpoint。 [数学研究与验收](Math_Research_Workflow_zh.md)

启用 `checkpoint_restart` 的绑定可在手动委托、已验收并完成检查点后的空闲 `TASK_SELECTION` 执行 `--op checkpoint-close`。保存原返回的 `closed_checkpoint.run_id` 和 `closed_checkpoint.sha256`，确认 Writer 已释放及原终端退出。再用同一绑定在普通独立终端运行 `--op serve --restart-from RUN_ID SHA256`。核对 `canonical_entry.restarted_from`、原 Task 检查点和相同工件。新进程的同一原阶段可从 Task 选择继续，额度和日期以原 Caller 授权为准。

普通任务问题优先沿当前角色、Promoter 和必要 Decision 的原路由处理。`HUMAN_BLOCK` 或托管 `STOPPED` 的后续动作取决于真实阻断原因和已具备的接续入口。状态为 `FAILED` 或效果未知时保留原 State、正式报告和账本。通过原 endpoint 的 `--op diagnostic` 了解 Worker 及 Writer，再按实际条件使用既有 `safe-close`。该路径只收束当前 Host 资源，业务接续仍须经实际检查点和原授权验证。

以 `automatic:true` 启动后，使用同一入口的 `--op pause` 等待已提交工作收束。`PAUSE_PENDING` 表示仍在等待 Worker，`PAUSED` 表示本次普通推进已停在加入边界。Writer 仍由原 Host 持有。Owner 明确设置且已经生效的软窗口继续计时。`--op resume` 校验原绑定后恢复同一委托的正常暂停。遇到保护性停止，使用原诊断和适用的正式处置入口。需要立即反对或止停时，使用原有 Owner 反对或紧急暂停入口。

已授权文件无法通过原生启动入口修改时，可信配置可选 `codex.bounded_host_file_edits`。原生 shell 保持关闭，已有 Host 回调按当前 Task 的路径和原 Writer 校验精确替换，固定测试与本地 Git 门禁沿用原入口。在具备现有父级接续授权、固定测试、此 Host 模式及适用检查点权限的场景，可选 `followup_verification_checkpoint` 组织只查证的后继。该后继核对原报告和检查点，关闭文件替换与模型 Git 路径，在验证真实固定测试前后没有变化后提交 Host 无变更回执。

## Product 连续 Stage 试用

同一项目连续运行时，首次 bootstrap 可引用一个已有的 `MAJOR_PHASE` 或 `EXPLICIT_BOUNDED_SCOPE` Grant。Grant 声明有序 Stage 身份，各 Stage 的实际计划和任务由本次受管流程产生。首 Stage 的 `phase` 配置字段包含 `authority_ref`、当前 setup 请求的文件摘要 `request` 及有序 `successors`。每个后继项含 `config` 与 `request` 两个 `{path, sha256}` 文件引用。每个 Stage 出具自己的普通 bootstrap 和原始 Caller 绑定，并与同一授权原件和订阅路由一致。Owner 明确设置的限时及额度由同一账本核验。

在原公开工厂固定 `CONFIG_PATH`、`CONFIG_SHA256` 和 `PHASE_CALLER_PIN`。由普通 Windows 独立终端启动一份绑定，用已显示的授权范围、原授权引用与摘要发起相应的 `major_phase` 或 `explicit_bounded_scope`。所有 Stage 共用原 Writer、Adapter、Registry 和 `phase-accounting` 账本。阶段切换核对正式阶段记录、实际权限和任何明确设置的审阅窗口。

对于明确设置的人工审阅窗口，实际转交通知并写入原有本地 capture 选择文件后，可在当前绑定与 endpoint 上执行 `--op verify-caller-relay`。该入口调用同一 Host 验证器，返回真实引用和当前窗口状态，耗用零模型回合。软审阅仍按原 deadline 到期。单 Stage 的文件名为 `notice-relay-selection.json`。

已有各 Stage 的获准 `SETUP.json` 时，可沿用 `agent_test_setup.py --phase-request` 生成同一套公开工厂和绑定。输入 origin 为 `LOOMMODE_PHASE_SETUP_REQUEST`，包含父授权引用 `scope_grant_ref` 及有序 `stages` 文件摘要列表。沿用原 `--activate`、`--owner-source-sha256` 和全新 `--target`。生成配置时不启动模型。

Owner 明确要求阶段审阅窗口时，同一 Phase 可在 `review_policy_ref` 引用适用于全部 Stage 的同一初始授权材料。原件包含 `origin: OWNER_PHASE_SOFT_WINDOWS`、`scope_grant_ref`、`scope_grant_sha256`、正整数 `review_seconds` 和 `acceptance_seconds`。Host 比对该原件和当前父 Grant，以实际等待时长发布通知及回执。缺少这个输入时，普通计划批准和正式阶段收束直接接续。明确反对和其他硬门禁各自按原流程处理。

此配置支持同一 Host 的正常 Stage 转交。Phase 装配在原 Writer 下创建一个共享问题台账，并用实际父 Grant 绑定维护权限。只读配置检查不创建台账。Decision 接收 Host 报告的分流能力，后继 Stage 通过原分流回执核验台账版本。

Owner 明确委托开放目标时，可在 `MAJOR_PHASE` 原授权中填写 `"open_ended": true`。初始 Stage 槽按连续顺序登记。最后一个预绑定 Stage 的普通任务文件范围、固定测试和检索许可同时作为可复用的后继模板。每次收尾由 Decision 依据实际成果给出 `CONTINUE` 或 `GOAL_MET`。初始槽用完而目标仍开放时，Host 在同一 Writer、Client、原授权和会计链上装配下一顺序 Stage，并提供上一 Stage 的正式结算、报告与检查点。由 Promoter 在新 Stage 内组织任务。显式有限范围保持其声明的 Stage 边界。`checkpoint_restart` 继续由单 Stage 入口承担。实际跨 Stage 重启和启用新审阅时长的受管运行仍需各自的实机验证。

## 正常任务接续内部 Decision 指令

当确有进一步证据或实质工作要做，Decision 可发出内部 `FOLLOWUP_DECOMPOSITION` 指令，Promoter 用普通 Task 和前向编号落实。应引用实际 Decision 回执。检查点完成后，Host 向 Decision 提供原命令、报告和检查点，Decision 裁决下一步。

当 Owner 明确授权同一 Stage 内的多个本地检查点，setup 的 Stage policy 可提供唯一 Git 消息模板 `[{task_id}] Record research checkpoint`。首次正式 Task 使用实际 ID，后继使用 Promoter 选定的新 ID 及在 Stage 授权内的文件子集。固定测试、Writer、报告验证和 Git 检查点保持原门禁。已冻结授权或精确任务范围只在本来的范围内生效。 [治理补充](LoomMode_Delegation_Governance_Supplement_v001.md)
