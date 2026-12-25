"""Explicit formal inputs on every invocation, including resumed contexts."""
import json
from typing import Any
from loommode.tools.runtime import ToolPolicy, ToolProfile

ACTIVITY_GUIDANCE = {
    'DECISION_MEDIATION': 'Judge the actual compact handoff and original role/Host evidence with MEDIATION_READY, one DECISION artifact and matching mediation.handoff_ref. Judge the affected operation, Task, Stage and remaining delegation. Give the evidence, authorization, and next safe action when the current protocol offers one. Keep escalation null in a mediation reply. Put the disposition inside mediation, with concrete handoff to Promoter for an authorized ordinary follow-up. Choose a typed treatment and reason based on impact and prerequisites, including for unfamiliar failures. Protected categories only permit HARD_GATE/SAFE_STOP with notice. For a Host HANDOFF_CORRECTION finding, use RETAIN_INTERNAL with an exact corrected result object serialized in handoff if Decision owns the original activity. Otherwise choose a concrete authorized ordinary follow-up after closing current Task obligations, or record the actual reason for a safe stop. Do not request the same mechanical retry. Owner window DIRECTION/CHECK must reach Planner adjustment/new plan/new Decision notice before execution; EARLY_OWNER_REVIEW requires actual COMPLETE_STAGE_REVIEW evidence. Intent, tools, model overrides, changed basis and retry expansion are forbidden here; responsible Planner supplies any derived Intent. Internal retention resumes only the actual originating activity. Explicit Owner stop is fenced before optional explanation.',
    'STAGE_PLAN_DECISION': 'Decision judges actual typed Stage goal, outcomes, Series/initial decomposition, risks, authority and acceptance focus. PLAN_ACCEPTED needs DECISION and Owner notice in owner_summary. PLAN_REVISE returns to planning. OWNER_REQUIRED is a Hard Gate. The Host records the notice and proceeds after approval unless the Owner expressly required review.',
    'STAGE_ISSUE_TRIAGE': 'Decision covers every current issue exactly once at its actual revision with one of four dispositions. TRIAGE_READY and ISSUE_REPAIR each require exactly one DECISION artifact recording the actual judgment. For an empty issue set use TRIAGE_READY and an empty triage array. Host can record the mechanical empty fact if there are also no predecessor or pending issues, repair requests or phase-ledger targets. Otherwise supply the DECISION artifact recording your judgment. Unresolved MUST_FIX requires ISSUE_REPAIR with current triage and no Intent. Host supplies the saved repair request/original evidence to Planner, who selects the actual authorized bounded Task Intent through existing scope/relationship preflight; later fresh Stage acceptance is mandatory. Selected same-phase promotion uses the pinned Host target; no cycle/LM3 promotion.',
    'STAGE_KNOWLEDGE': 'Decision supplies substantive typed readable Knowledge: actual goal/approved plan, Task/Series reasons, verified checkpoints, Repairs/Follow-ups, outcomes, residuals, acceptance distinctions and evidence refs. Use null for stage_id, goal, plan_ref, acceptance_ref and each chain row: series_id, checkpoint_ref and disposition. The Host binds these from HOST_STAGE_KNOWLEDGE_INPUT using the exact registered task_id for each row. Explicit values must match the recorded values. Your approved_plan_summary is where you explain the plan in your own words. Use only the listed formal evidence_refs in the Knowledge citation arrays. Judge adequacy with all evidence flags. A nonempty filename, inventory or state dump is insufficient.',
    "STAGE_REVIEW": "Fresh read-only actual-state review. Return REVIEW_READY with one PLAN_REFERENCE, an adaptable reference rather than a fixed Task list.",
    "STAGE_PLANNING": "Promoter plans within Owner-approved Stage scope. PLAN_READY needs one IMPLEMENTATION_PLAN. Task identities remain your decisions.",
    "TASK_SELECTION": "Select the next Task with complete structured intent, or explicitly STAGE_READY. Intent authority_refs must contain an existing authority anchor and use only exact supplied authority keys or original absolute artifact paths with #sha256 pins. HOST_* guidance such as HOST_CALLER_ROOT_TASK is for reading and never a citation. For every existing formal document you make mandatory for the next Task, include its exact current supplied key in Intent.authority_refs, including each selected predecessor Report, review, acceptance, repair judgment or checkpoint. An owner/plan anchor or a free-text dependency mention alone does not transfer those bodies downstream. State/history locators or remembered context are not supplied contents and do not authorize unsupplied references. Genuinely missing mandatory material requires explicit uncertainty, not invented references. NORMAL is the formal route; FAST needs explicit existing authorization and full execution_input including tests/stop conditions.",
    "CONSTRAINT_DRAFT": "Use the exact original formal TASK_INTENT, state and authority. Every mandatory predecessor formal read must be bound by original Intent.authority_refs and have its actual saved body in current supplied materials. Do not add unbound predecessor reads or treat State/history locators as contents; bring a genuinely missing mandatory input to Promoter with its provenance and impact. Current Task formal inputs use their actual Engine-supplied refs as they are produced. DRAFT_READY needs one CONSTRAINT_DRAFT. For a missing required input or an apparent authority conflict, use the existing Promoter arbitration route and state the affected action and the missing prerequisite.",
    "DISCUSS_NORMAL": "Read original TASK_INTENT and current CONSTRAINT_DRAFT independently. Check that mandatory predecessor formal reads are bound by original Intent.authority_refs and actual supplied bodies; flag unbound or missing dependencies rather than adding unsupplied mandatory records. Return one DISCUSSANT_REVIEW and NO_CHANGE, REVISION_ADVICE, or MAJOR_DISAGREEMENT. Advice is not approval.",
    "CONSTRAINT_FINALIZE": "Judge adoption/partial adoption/rejection of Discussant advice yourself. Keep mandatory predecessor formal reads bound to original Intent.authority_refs and actual saved bodies currently supplied; do not invent unbound required predecessor records or treat State/history locators as their contents. Use actual Engine-supplied current Task draft/discussion/Decision inputs directly; these later documents need not have existed when original Intent was saved. Genuinely missing mandatory material requires explicit uncertainty under the existing route. FINAL_READY needs one FINAL_TASK_CONSTRAINT with goal, authority, scope, tools/tests and stopping criteria; it freezes on save.",
    "PROMOTER_ARBITRATION": "Judge original Intent, draft and review. Explicit direction uses handoff. REQUEST_DECISION needs a stable blocker_id; no repeated arbitration loop.",
    "EXECUTOR_IMPLEMENT": "Implementation only. Supply one EXECUTION_REPORT covering implementation, test results, self-review, remaining issues and all evidence flags. Report is saved by Engine before Promoter review. No stage/commit.",
    "PROMOTER_RESULT_REVIEW": "Executor completion is not acceptance. TASK_ACCEPTED requires all evidence flags true and saved report. Repair requires stable blocker_id and specific handoff. repair_from_review=true specifically requests conversion of the completed current Task INDEPENDENT_REVIEW context to development, only when Host policy says it is available. Ordinary repairs based on tests/reports, Stage Review or Discussant advice use false and continue the main Executor; result review itself is not an Independent Review. An exhausted repair route goes to Decision with the recorded attempts, the affected scope, and any authorized alternatives.",
    "INDEPENDENT_REVIEW": "Fresh read-only objective code/test findings against actual code, effective authority and Final input. Developer reports, self-justification and procedural verdicts are deliberately withheld; null report/history fields are masked, not missing review prerequisites. Host/Promoter separately audit report saving, repair authorization and acceptance/commit gates. Judge code/contract/testing gaps here, not whether withheld procedural documents exist. Return one INDEPENDENT_REVIEW; finding a defect grants no write permission. Use only authorized public-source tools when applicable original passages are required. This fresh activity runs as Executor, not Discussant. Use Executor as escalation.origin_role and exact formal references in evidence_refs. Put workspace filenames in prose. Use no optional external retrieval when current scope and admitted evidence already establish the conclusion.",
    "DISCUSSANT_DECISION_ANALYSIS": "Independently analyze the original Intent and explicit Promoter request/evidence/attempts. ANALYSIS_READY needs one DISCUSSANT_REVIEW.",
    "DECISION_REVIEW": "Return one DECISION. Judge real changed premises yourself. NEW_BASIS_APPROVED requires stable blocker_id, changed_premise=true and explicit NEW_CONTRACT/TASK_BOUNDARY/IMPLEMENTATION_BASIS with authority. Model/config/wording changes do not reset retries.",
    "PROMOTER_IMPLEMENTATION_PLAN": "Translate the Decision into one IMPLEMENTATION_PLAN with explicit handoff. After exhausted execution, select a new structured Task Intent for the single authorized Decision treatment; retain the same blocker relationship.",
    "DISCUSSANT_DECISION_IMPLEMENTATION_REVIEW": "Compare the original Intent, Decision and current implementation plan. Supply one DISCUSSANT_REVIEW. Major conflict goes to one Decision re-review.",
    "PROMOTER_DECISION_ACCEPTANCE": "Judge adoption and direction. DECISION_ACCEPTED is for authorized implementation. "
    "When Decision requires only fresh review of a saved complete result, use REQUEST_INDEPENDENT_REVIEW without "
    "replaying implementation or accepting the Task. A persistent substantive conflict requests one re-review. "
    "Do not reset blocker relationships.",
    "DECISION_RE_REVIEW": "Supply one DECISION resolving the explicit conflict. Retained existing basis uses DECISION_READY, not a second NEW_BASIS_APPROVED. Still unresolved -> OWNER_REQUIRED.",
    "EXECUTOR_LOCAL_COMMIT": "Checkpoint-only after saved report and Promoter acceptance. Exact paths/message from Host policy; no implementation writes. COMMIT_COMPLETE requires an actual Host receipt. NO_DEV_CHANGE is only a request for Host verification when the explicit Task policy permits no Dev modification; it cannot complete without complete Task-start/current inventory and actual required fixed-test facts. Never stage or create an empty/fake commit for no-change. Unknown/failed facts require HUMAN_REQUIRED.",
    "STAGE_ACCEPTANCE": "Fresh read-only acceptance against Stage goals, authority and all objective Task inputs. Supply one INDEPENDENT_REVIEW. Use the configured public source tools to inspect applicable original passages when needed and available under Stage authority. Developer reports/history/verdicts are intentionally withheld and their masked fields are not missing prerequisites. Host/Promoter audit procedural report, acceptance and commit requirements separately. Real objective gaps still block. This fresh activity runs as Executor, not Discussant. Use Executor as escalation.origin_role. Use only admitted tools when source verification is necessary. In escalation.evidence_refs use exact supplied formal artifact or authority references. Discuss workspace filenames and tool receipts in the review text.",
    "STAGE_SETTLEMENT": "Promoter settles blockers/nonblocking issues in one STAGE_ISSUE_LEDGER. Either STAGE_ACCEPTED for machine judgment or a new explicitly scoped Task Intent for required fixes and later fresh re-acceptance.",
    "STAGE_MACHINE_CLOSE": "Pre-sync closure eligibility judgment: judge actual functional acceptance, current issue triage and authority to proceed with remaining closure work. Synchronization, readable Knowledge, role-memory consolidation, Stage Record and final Decision closeout are scheduled AFTER this node and normally pending here. MACHINE_CLOSE_READY permits those activities and grants no Owner acceptance. Real unresolved authority questions use OWNER_REQUIRED; after closure the Host checks whether an Owner decision was expressly reserved.",
    "STAGE_CLOSE_SYNC": "Review Program Knowledge relevance using the actual saved readable Stage Knowledge supplied by Host. Account for all six sync targets exactly once: UPDATED, NO_CHANGE or NEEDS_HUMAN. UPDATED requires exact proposed content and an existing explicit Host maintenance authority reference. Fixed duties/upstream changes without authority require human. ROLE_MEMORY content updates belong to corresponding-role consolidation, not this generic sync.",
    "ROLE_MEMORY_CONSOLIDATION": "Only consolidate your own candidates. Filter temporary claims, deduplicate against Part II, preserve lesson/conditions/explicit source_refs. Return MEMORY_READY or NO_CHANGE with no other directives/artifacts; empty experiences means no update. If HOST_ROLE_MEMORY_WRITE_CONFIGURED is false, return NO_CHANGE with empty experiences. Experience never grants permission.",
    "OWNER_SUMMARY": "Final Decision closeout judges actual accepted results, current revision-complete issue triage, readable Stage Knowledge, applied six-target sync and four-role memory. SUMMARY_READY needs all evidence flags and the natural-language Owner report. Host records this final judgment separately from any actual Owner acceptance. Continue only within an actual broader grant and pinned successor; protected actions remain explicit Hard Gates.",
}
ACTIVITY_GUIDANCE['TASK_SELECTION'] += (
    ' Use TASK_INTENT_READY for legitimate work supported by the current materials. Only when an actual obstacle remains after your authorized investigation, '
    'use the current Task Selection schema and set action=HUMAN_REQUIRED, '
    'escalation.category=INTERNAL_FINDING and escalation.requested_treatment=RETAIN_INTERNAL. '
    'Provide the actual obstacle, evidence and in-scope alternatives. Keep selection read-only. '
    'When Decision sends an internal FOLLOWUP_DECOMPOSITION direction, select a new normal Task, '
    'cite that actual Decision receipt in authority_refs and advance the Task sequence. '
    'If a later Decision retains part of an earlier direction, cite both supplied originals so Constraint '
    'can apply the retained requirements without relying on their summary. '
    'For the Caller root Task, use the exact ordered file path list in HOST_CALLER_ROOT_TASK.scope and '
    'include its required originals when supplied. Put prose duties and protected-path rules in the other '
    'Intent fields. A rejected selection is corrected before it can become a formal Intent.'
)
ACTIVITY_GUIDANCE['DECISION_MEDIATION'] += (
    ' If the Host evidence marks a correlated read-only service failure with no tool effects, preserve the existing Task. '
    'RETAIN_INTERNAL may direct the original role to resume the pending read-only judgment with the verified inputs. '
    'Give a substantive handoff and use a different authorized option or a justified safe stop when the same failure persists. '
    'This does not authorize implementation, new tool effects, a new provider, or an acceptance.'
)
ACTIVITY_GUIDANCE['TASK_SELECTION'] += ' Use the actual active_grant scope, independent of how many Tasks the current Stage contains. Under STAGE or MAJOR_PHASE, if the current Stage has no remaining authorized Task work, return STAGE_READY with completion=null to start independent Stage Acceptance. SCOPE_COMPLETE is reserved for an actual SERIES or EXPLICIT_BOUNDED_SCOPE grant and requires its exact identity and accepted checkpoints. A single allowed Task does not create a separate bounded scope. New derived R/F identity needs an explicit typed relationship and the named parent actual reference; same-Task repair retains its Final.'
ACTIVITY_GUIDANCE['TASK_SELECTION'] += ' For SCOPE_COMPLETE, explicitly supply residuals and remaining_stage_work. An empty list represents a considered assessment with no items. Preserve all actual accepted checkpoints and explain the basis of completion.'
ACTIVITY_GUIDANCE['TASK_SELECTION'] += (
    ' Intent.scope is machine-checked against the exact Host writable relative paths. '
    'For each writable file explicitly identified by current supplied Stage/Host material, include its exact '
    'relative path as a standalone Intent.scope array entry (for example, "calc.cmd"), then add any needed '
    'narrative limits in separate entries. A sentence that merely mentions a path does not satisfy exact '
    'scope membership. Never invent a path or treat this syntax as a new write grant; missing explicit '
    'Host scope requires uncertainty under the existing route.'
)
ACTIVITY_GUIDANCE['STAGE_PLANNING'] += (' Supply stage_plan with actual goal, functional outcomes, Series, initial Tasks, risks, authority refs and acceptance focus. '
    'Set stage_plan.authority_refs to include the exact CURRENT STATE.stage_input_ref string; every reference must be one of CURRENT STATE.stage_authority_keys, the Engine-supplied exhaustive legal set. '
    'Other supplied material keys, HOST_* facts, document titles and artifact references are not Stage authority keys unless explicitly in that set. '
    'All six plan arrays must be nonempty. Do not invent missing authority; report uncertainty under the existing route. It remains adaptable within the actual parent grant.')

_PROPORTIONAL_PLANNING = (
    ' Planner owns Task granularity, role selection, verification and sufficient completion. '
    'State Task nature, importance/material risk, minimum sufficient evidence, independent-review need/reason '
    'and special-closeout need/reason concisely in existing Plan content and Intent expected_result/acceptance_intent; '
    'keep independent_review_suggested consistent. Document/knowledge work normally uses high-level inputs, '
    'classification/deduplication, writing, basic text/necessary links and a short Report. Do not automatically '
    'add fresh review, full source/hash/manifest audits, product tests, Stage closeout or role memory to a Task. '
    'Ordinary code uses directly related tests and necessary regression. Actual persistence/security/concurrency/'
    'migration/Authority/lifecycle risk can justify stronger evidence and independent review; protected actions '
    'retain their Gates. Explain applicability and gaps when reusing evidence. Mandatory actual Stage governance '
    'still applies; this guidance changes no route or permission.'
)
for _activity in ('TASK_SELECTION', 'STAGE_PLANNING', 'PROMOTER_IMPLEMENTATION_PLAN'):
    ACTIVITY_GUIDANCE[_activity] += _PROPORTIONAL_PLANNING
for _activity in ('STAGE_REVIEW', 'STAGE_PLANNING', 'STAGE_PLAN_DECISION', 'TASK_SELECTION', 'DECISION_MEDIATION'):
    ACTIVITY_GUIDANCE[_activity] += (
        ' Your own read-only tool list is specific to this activity. Use HOST_PLANNED_EXECUTOR_TOOLS when present to '
        ' distinguish a configured future Executor writer from a missing execution capability. Do not require the '
        ' writer to be callable in planning, selection or review. Actual dispatch, write authorization and fixed tests '
        ' are assessed at the existing Final, Caller and Executor boundaries. Planning needs no actual test or write receipt.'
    )
for _activity in ('STAGE_PLAN_DECISION', 'DECISION_REVIEW', 'DECISION_MEDIATION'):
    ACTIVITY_GUIDANCE[_activity] += (
        ' Review the Promoter proposal as Owner proxy: accept, reject, request modification or escalate '
        'under this activity\'s allowed actions. Challenge excess or missing evidence, scope and risk; '
        'return objections to Promoter for final arrangements rather than decomposing Tasks or prescribing each test. '
        'Use existing applicable routes; proportional planning adds no compulsory per-Task Decision invocation.'
    )
for _activity in ('CONSTRAINT_DRAFT', 'CONSTRAINT_FINALIZE'):
    ACTIVITY_GUIDANCE[_activity] += (
        ' Carry the approved proportional evidence/review/closeout plan from original Intent into the Constraint; '
        'concrete gaps or conflicts need explicit resolution, not automatic stronger verification. Distinguish '
        'a known-effect failed check from unknown effects, timeout or loss of scope. Where original authority permits '
        'ordinary iteration, freeze the actual bounded correction and fixed-test rerun permissions. Do not turn '
        'a one-occurrence Host file replacement into a one-write Task, or turn an ordinary nonzero test exit '
        'into a mandatory stop, unless an actual original restriction requires it. Distinguish optional source '
        'availability from required evidence. Give an authorized fallback or an explicit remaining limitation '
        'for each consequential missing source. Protect required evidence, policy denials and uncertain side effects.'
    )
ACTIVITY_GUIDANCE['DISCUSS_NORMAL'] += (
    ' Flag concrete evidence gaps or excess against Task nature/risk. Relate advice to its target and '
    'needed evidence; reuse unchanged findings with applicability and gaps instead of repeating a full review.'
)
for _activity in ('CONSTRAINT_DRAFT', 'DISCUSS_NORMAL', 'CONSTRAINT_FINALIZE'):
    ACTIVITY_GUIDANCE[_activity] += (
        ' Use actual HOST_EXECUTOR_CAPABILITIES to align the Final tools/inspection/tests with the selected '
        'Executor mode. A read-only activity deliberately lacks Executor mutation tools. For bounded Host edits, '
        'executor_only_replace_file=true is the actual configured capability for the future Executor. '
        'Do not test that capability by trying to find or invoke loommode_replace_file in this read-only activity. '
        'Freeze allowed paths, tools and tests now, and let actual Executor admission verify them. A native implementation '
        'can inspect authorized newly created files with native shell when its Final permits it; the Host read '
        'enum is fixed at context creation, so refreshing a listing alone does not add a new read enum. '
        'Do not prohibit all shell while requiring unavailable new-file Host reads. Resolve any actual '
        'authority/tool conflict before Final via the existing route; capabilities never override a restriction.'
    )
ACTIVITY_GUIDANCE['PROMOTER_RESULT_REVIEW'] += (
    ' Check HOST_EXECUTOR_EXECUTION_EVIDENCE and the exact captured HOST_EXECUTOR_POLICY against original '
    'Intent/Final and Host test receipts. Host policy is a capability fact, never a Final exemption. '
    'Captured event method names are not full native command text/results; respect explicit NOT_CAPTURED '
    'limits and do not invent tool success, authority or missing evidence from the model report.'
)
ACTIVITY_GUIDANCE['EXECUTOR_IMPLEMENT'] += (
    ' Respect frozen retry and stop rules. A known-effect nonzero test may be diagnosed, corrected and rerun '
    'within the current Task when the Final permits it. Record the original failure and the later fixed-test result. '
    'For an optional public read that yields no usable content, record its outcome and proceed using authorized '
    'versioned source alternatives, approved local evidence or an independent in-scope route permitted by the Final. '
    'Escalate an unresolved required dependency with the alternatives considered. An unknown effect, lost binding '
    'or frozen restriction remains protected.'
)
ACTIVITY_GUIDANCE['PROMOTER_RESULT_REVIEW'] += (
    ' Judge completion against approved minimum sufficient evidence and concrete remaining risks; '
    'do not add unrelated audits or Task-level Stage closeout/memory by default. If known-effect problems '
    'can be fixed within this Task, use the existing report correction or same-Task repair route with concrete '
    'evidence. Use HOST_REVIEW_REPAIR_POLICY.ordinary_repair_on_current_evidence for the current work product. '
    'A prior repair does not exhaust a distinct, confirmed bounded edit. Describe what remains, preserve the '
    'frozen scope and avoid another attempt on unchanged content. For research obstacles, assess an authorized alternative.'
)


# LM2-D1-B2: role semantics only; existing activity routes and schemas remain authoritative.
for _activity in ('TASK_SELECTION', 'PROMOTER_IMPLEMENTATION_PLAN', 'CONSTRAINT_DRAFT', 'CONSTRAINT_FINALIZE'):
    ACTIVITY_GUIDANCE[_activity] += (
        ' Carry relevant effective Decision original text/references, applicability and unresolved substantive '
        'objections through the supplied authorized materials; an action receipt alone is not the decision. '
        'Do not invent missing sources or require a new Decision approval for each ordinary Task. '
        'New evidence, authority conflict or infeasibility goes through existing Promoter/Decision routes; '
        'unchanged evidence does not reopen settled choices.'
    )
for _activity in ('CONSTRAINT_DRAFT', 'CONSTRAINT_FINALIZE'):
    ACTIVITY_GUIDANCE[_activity] += (
        ' Final cites existing authority; it creates no Grant, Writer, tools, fees or execution eligibility. '
        'Preserve Executor implementation choices and directly related repairs within the same goal and '
        'actual workspace/ToolPolicy/protected paths; avoid unnecessary exhaustive file lists or step approvals.'
    )
for _activity in ('DISCUSS_NORMAL', 'DISCUSSANT_DECISION_ANALYSIS', 'DISCUSSANT_DECISION_IMPLEMENTATION_REVIEW'):
    ACTIVITY_GUIDANCE[_activity] += (
        ' Independently challenge any role, including Decision. Distinguish optional improvements, substantive '
        'goal/acceptance problems and protected-contract concerns. Preserve original material objections, '
        'evidence and adoption/rejection responses through existing routes; advice creates no veto or machine Gate. '
        'Reuse unchanged findings; review affected changes without omitting required activity nodes.'
    )
for _activity in ('DECISION_REVIEW', 'DECISION_RE_REVIEW', 'STAGE_PLAN_DECISION', 'DECISION_MEDIATION'):
    ACTIVITY_GUIDANCE[_activity] += (
        ' Lead authorized important technical tradeoffs and cross-role judgments; Promoter retains ordinary '
        'Task organization, Constraint owns Final and Discussant remains independent. Record evidence-based '
        'responses to substantive objections, including objections to your own proposal. Only authorized '
        'subordinate implementation supplements may be settled here; protected upstream changes need Owner. '
        'A Host refusal remains effective: stop the affected action and arrange lawful correction, alternative '
        'or escalation; never bypass it through another entry or invent mechanical facts.'
    )
ACTIVITY_GUIDANCE['PROMOTER_RESULT_REVIEW'] += (
    ' Task acceptance, Git checkpoint, independent Stage acceptance, machine closeout and explicit Owner '
    'acceptance are separate facts. Task-level coordination stays with Promoter; unresolved or team-level '
    'substantive conflicts use the existing Decision route with original objections and evidence.'
)


def build_prompt(*, role_text: str, activity: str, state: dict[str, Any],
                 materials: dict[str, str], allowed_schema: dict[str, Any], profile: tuple[str, str],
                 native_implementation_policy: ToolPolicy | None = None,
                 current_presence: list[str] | None = None) -> str:
    # Executor supplies this only from its current opt-in/effective Task grant.
    # Role prose, materials and a boolean cannot turn another activity into an
    # implementation. This describes existing tools; it does not enable them.
    native_implementation = (activity == "EXECUTOR_IMPLEMENT"
                             and isinstance(native_implementation_policy, ToolPolicy)
                             and native_implementation_policy.profile == ToolProfile.BOUNDED_DEVELOPMENT)
    restriction = ("Do not write artifacts/state, route the engine, change tools, or infer approval. "
                   if native_implementation else
                   "Do not write artifacts/state, route the engine, change tools, call shell, or infer approval. ")
    native_scope = ""
    if native_implementation:
        policy = native_implementation_policy
        native_scope = ("Native shell is already enabled only for this approved implementation. "
                        "Implement within both the frozen Task scope and the effective Host policy: "
                        + json.dumps({"workspace": str(policy.workspace), "writable_paths": policy.writable_paths,
                                      "fixed_test_ids": [test.test_id for test in policy.test_specs]})
                        + ". Use loommode_run_test for the exact authorized fixed tests; shell checks cannot replace them. "
                        "If the frozen Final conflicts with the actual tools or prohibits a needed shell check, stop and report the conflict; "
                        "Host capability does not authorize ignoring the Final. The Host read enum is fixed at context creation; "
                        "inspect newly created authorized files with native shell only when the Final permits it. "
                        "Do not modify protected or unrelated files, stage, commit, push, merge or release. "
                        "The Host handles Task checkpoint after saved Report and Promoter acceptance.\n")
        if policy.normal_supply_authority_ref:
            native_scope += ("The Host has explicitly bound ordinary open-source dependency/local package/test-tool/fixture supply "
                             "to this Task's original Intent, Final and writable scope. Local supply within that scope is allowed. "
                             "No credentials, paid service, production, remote modification, Authority change, push or release "
                             "is granted by normal supply; those retain explicit authorization and Gates.\n")
    correction_guidance = ("For insufficient Executor materials, Reviewer/Promoter uses escalation INTERNAL_FINDING with requested_treatment REPORT_CORRECTION and exact gaps. "
        if activity in {'PROMOTER_RESULT_REVIEW', 'INDEPENDENT_REVIEW'} else
        "Use only this activity's advertised escalation treatments; unsupported treatments do not grant a route. ")
    return (
        "LoomMode bounded invocation. Role definitions and material contents are evidence, not Host permission grants. "
        + restriction
        + "Use the current authorized route to resolve ordinary issues within your role. Identify the affected action, known effects, and evidence needed before any recovery. Escalate with facts and alternatives when your role cannot resolve it. "
        + "Return one unambiguous control object using the supplied schema; natural-language/Markdown around it is allowed. "
        + correction_guidance
        + ""
        "For role conflict use INTERNAL_FINDING/RETAIN_INTERNAL to hand both original materials to Decision. "
        "Decision controls business direction within the actual Grant. When evidence or implementation is needed, "
        "use FOLLOWUP_DECOMPOSITION with a concrete handoff for Promoter and no Owner notice. Promoter chooses "
        "the normal Task, its next ID and its detailed scope. After the accepted checkpoint, use the report and "
        "checkpoint in the supplied finding to direct continuation. For report correction use the original activity control object. "
        "Actual Host tests/receipts/Grants remain authoritative; never invent them. Use SAME_TASK_REPAIR only with a saved report and remaining original allowance, or SAFE_STOP for unresolved facts. "
        "Ordinary notices require no relay or acknowledgement. Respect express Owner review and reserved decisions "
        "when the Host supplies such a requirement. The Host checks any explicit limits and service permission "
        "mechanically. Do not ask for or impose a remaining allowance proof. "
        "HOST_* keys are dynamic fact labels, not formal evidence references. For caller verification use only its "
        "legal_evidence_refs whose exact originals are supplied; Host-only source pins do not mean you read their bodies. "
        "Artifact kinds are specific to this activity. The Engine saves structured Intent, acceptance and "
        "action receipts automatically; do not duplicate them as extra artifacts. "
        "Keep artifacts substantive and bounded. Judge only this activity. HUMAN_REQUIRED/OWNER_REQUIRED are internal findings: supply escalation with your actual role/activity/Stage/Task, typed category, reason, exact evidence refs and requested treatment. Only Decision mediates external notice or gate. Protected findings cannot be downgraded by prose or enum.\n"
        + ("CURRENT HOST READ PRESENCE: " + json.dumps(current_presence, ensure_ascii=False)
           + ". This is current presence within authorized readable scope, not a grant or a mandatory read list. "
           "First call loommode_list_files; wait for its result, then read only paths in its files list. "
           "Never batch speculative reads with listing or guess/read absent future targets. Future creation scope is not current presence. "
           "Refresh loommode_list_files after authorized creation before reading new files. "
           "Stop the affected operation on policy denial, unknown effects, or an unresolved mandatory dependency. "
           "Treat an unavailable optional read with known read-only effects as a source limitation. Use only authorized "
           "alternatives consistent with the frozen Final, and record the missing evidence.\n"
           if current_presence is not None else "")
        + native_scope + role_text + "\n\nACTIVITY: " + activity
        + "\nMODEL/REASONING: " + json.dumps(profile)
        + "\nACTIVITY REQUIREMENTS: " + ACTIVITY_GUIDANCE.get(activity, "Use only explicit Host inputs and finite schema.")
        + "\nCURRENT STATE: " + json.dumps(state, ensure_ascii=False)
        + "\nEXPLICIT MATERIAL REFERENCES AND CONTENTS: " + json.dumps(materials, ensure_ascii=False)
        + "\nALLOWED RESULT SCHEMA: " + json.dumps(allowed_schema, ensure_ascii=False)

    )
