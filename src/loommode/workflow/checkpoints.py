"""Verification of the saved no-commit proof and its original Result Gate."""
import hashlib
import json
from pathlib import Path
from typing import Any

from loommode.roles.contracts import INTENT_SCHEMA, result_schema, validate
from loommode.tools.git import require_no_commit_evidence
from .errors import WorkflowError
from .governance import ScopeGrant
from .transitions import Node
from .state import unique_json_object
from .failure_evidence import valid_failure_receipt


def task_closure_history(artifacts, used_task_ids, artifact_refs, checkpoint_refs, relationships):
    """Derive closure obligations from saved facts; never erase or replace history."""
    if len(set(used_task_ids)) != len(used_task_ids) or not set(checkpoint_refs) <= set(used_task_ids):
        raise WorkflowError('attempt/checkpoint identities disagree')
    entries = []
    for kind in ('TASK_INTENT', 'FINAL_TASK_CONSTRAINT', 'EXECUTION_REPORT', 'ACCEPTANCE',
                 'REPORT_RESULT', 'DECISION', 'IMPLEMENTATION_PLAN', 'HOST_TASK_FAILURE'):
        for ref in artifact_refs.get(kind, []):
            owners = []
            for owner in used_task_ids:
                try:
                    artifacts.assert_task_reference(ref, 'DECISION' if kind in {'REPORT_RESULT', 'HOST_TASK_FAILURE'} else kind, owner)
                    owners.append(owner)
                except WorkflowError:
                    pass
            if not owners:
                continue  # Stage-owned evidence is not a Task disposition.
            if len(owners) != 1:
                raise WorkflowError('ambiguous Task history owner')
            content = artifacts.read(ref)
            value = None
            if kind not in {'FINAL_TASK_CONSTRAINT', 'EXECUTION_REPORT'}:
                try:
                    def reject_constant(value):
                        raise WorkflowError('non-finite Task history JSON')
                    value = json.loads(content, object_pairs_hook=unique_json_object, parse_constant=reject_constant)
                except json.JSONDecodeError as exc:
                    if kind in {'TASK_INTENT', 'ACCEPTANCE', 'REPORT_RESULT', 'HOST_TASK_FAILURE'}:
                        raise WorkflowError('mandatory Task history JSON is invalid') from exc
            entries.append((kind, ref, owners[0], content, value))
    rows = {}
    supersessions = {}
    actions = {'IMPLEMENTATION_PLAN_READY': Node.PROMOTER_IMPLEMENTATION_PLAN,
               'MEDIATION_READY': Node.DECISION_MEDIATION, 'DECISION_READY': Node.DECISION_REVIEW,
               'NEW_BASIS_APPROVED': Node.DECISION_REVIEW}
    for kind, ref, owner, content, value in entries:
        if not isinstance(value, dict) or value.get('origin') != 'TASK_SUPERSESSION':
            continue
        if (kind not in {'DECISION', 'IMPLEMENTATION_PLAN'} or set(value) !=
                {'origin', 'task_id', 'successor_task_id', 'evidence_refs', 'covered_dev_paths', 'reason'}
                or value['task_id'] not in used_task_ids or not isinstance(value['reason'], str)
                or not value['reason'].strip() or not isinstance(value['evidence_refs'], list)
                or not isinstance(value['covered_dev_paths'], list)
                or not value['evidence_refs']
                or any(not isinstance(item, str) or not item for item in value['evidence_refs'])
                or any(not isinstance(path, str) or not path for path in value['covered_dev_paths'])
                or len(set(value['evidence_refs'])) != len(value['evidence_refs'])
                or len(set(value['covered_dev_paths'])) != len(value['covered_dev_paths'])):
            raise WorkflowError('invalid explicit Task supersession')
        producers = []
        for receipt_kind, receipt_ref, receipt_owner, _, reply in entries:
            if (receipt_kind != 'DECISION' or receipt_ref in artifact_refs.get('DECISION_PLAN', [])
                    or receipt_owner != owner or not isinstance(reply, dict) or reply.get('action') not in actions):
                continue
            validate(reply, result_schema(actions[reply['action']]))
            if any(a['kind'] == kind and a['content'] == content for a in reply['artifacts']):
                producers.append(receipt_ref)
        if len(producers) != 1 or value['task_id'] in supersessions:
            raise WorkflowError('supersession lacks one saved Planner/Decision producer')
        supersessions[value['task_id']] = (ref, producers[0], value)
    for task in used_task_ids:
        own = [entry for entry in entries if entry[2] == task]
        intents = [entry for entry in own if entry[0] == 'TASK_INTENT']
        acceptances, failures = [], []
        for kind, ref, _, _, value in own:
            if kind == 'ACCEPTANCE':
                validate(value, result_schema(Node.PROMOTER_RESULT_REVIEW))
                if value['action'] != 'TASK_ACCEPTED' or not value['evidence'] or not all(value['evidence'].values()):
                    raise WorkflowError('invalid saved Task acceptance')
                acceptances.append(ref)
            elif kind == 'REPORT_RESULT':
                validate(value, result_schema(Node.EXECUTOR_IMPLEMENT))
                if value['action'] in {'HUMAN_REQUIRED', 'OWNER_REQUIRED'} or (value['evidence'] and not all(value['evidence'].values())):
                    failures.append(ref)
            elif kind == 'HOST_TASK_FAILURE':
                if not valid_failure_receipt(value, task=task, activities={node.value for node in Node}):
                    raise WorkflowError('invalid saved Host Task failure')
                failures.append(ref)
        if len(intents) > 1 or (not intents and not failures):
            raise WorkflowError('Task attempt lacks original Intent or explicit preparation failure')
        intent = intents[0][4] if intents else None
        if intent:
            validate(intent, INTENT_SCHEMA)
            if intent['task_id'] != task or intent['relationship'] != relationships.get(task):
                raise WorkflowError('Task history Intent/relationship mismatch')
        checkpoint = checkpoint_refs.get(task)
        if checkpoint and (not acceptances or not any(entry[0] == 'FINAL_TASK_CONSTRAINT' for entry in own)
                           or not any(entry[0] == 'EXECUTION_REPORT' for entry in own)):
            raise WorkflowError('checkpoint lacks original accepted Task facts')
        rows[task] = {'intent_ref': intents[0][1] if intents else None, 'acceptance_refs': acceptances,
                      'failure_refs': failures, 'checkpoint_ref': checkpoint,
                      'relationship': relationships.get(task), 'supersession_ref': None,
                      'successor_task_id': None, 'closure_required': bool(acceptances) or not failures,
                      'disposition': 'CHECKPOINTED' if checkpoint else 'ACCEPTED_UNCHECKPOINTED' if acceptances else
                                     'FAILED_OR_REJECTED' if failures else 'UNRESOLVED_ATTEMPT',
                      'evidence_refs': list(dict.fromkeys(entry[1] for entry in own if entry[0] in
                          {'TASK_INTENT', 'FINAL_TASK_CONSTRAINT', 'EXECUTION_REPORT', 'ACCEPTANCE', 'REPORT_RESULT'} or entry[1] in failures))}
        if checkpoint:
            rows[task]['closure_required'] = True
    for task, row in rows.items():
        if row['checkpoint_ref']:
            continue
        successors = [child for child, child_row in rows.items() if child_row['checkpoint_ref']
                      and child_row['relationship'] and child_row['relationship']['parent_task_id'] == task
                      and child_row['relationship']['parent_ref'] in row['evidence_refs']]
        if task in supersessions:
            ref, producer_ref, value = supersessions[task]
            child = value['successor_task_id']
            if child not in successors:
                raise WorkflowError('supersession successor is not actually closed with a typed parent')
            required = set(row['evidence_refs']) | {ref}
            child_intent = next(entry[4] for entry in entries if entry[0] == 'TASK_INTENT' and entry[2] == child)
            if not required <= set(child_intent['authority_refs']) or not set(row['evidence_refs']) <= set(value['evidence_refs']):
                raise WorkflowError('supersession omits predecessor facts or successor input coverage')
            proof = artifacts.read_json(rows[child]['checkpoint_ref'])
            paths = value['covered_dev_paths']
            if paths and (proof.get('origin') != 'HOST_COMMIT_RECEIPT' or
                          not set(paths) <= set(proof['receipt']['staged_files'])):
                raise WorkflowError('superseded Dev paths are not covered by successor commit')
            row.update(closure_required=False, disposition='SUPERSEDED', supersession_ref=ref, successor_task_id=child)
            row['evidence_refs'] += [ref, producer_ref, rows[child]['checkpoint_ref']]
        elif not row['acceptance_refs'] and row['failure_refs'] and successors:
            # A failed execution with unknown Dev effects needs explicit coverage,
            # not merely the existence of a later successful Task.
            unknown = any(entry[0] == 'REPORT_RESULT' or (entry[0] == 'HOST_TASK_FAILURE'
                          and entry[4]['may_have_dev_effects']) for entry in entries if entry[1] in row['failure_refs'])
            child_intent = next(entry[4] for entry in entries if entry[0] == 'TASK_INTENT' and entry[2] == successors[0])
            covered_inputs = set(row['evidence_refs']) <= set(child_intent['authority_refs'])
            row.update(closure_required=unknown or not covered_inputs, successor_task_id=successors[0])
        else:
            row['closure_required'] = True
    _resolve_bounded_followups(artifacts, rows, entries, artifact_refs)
    return rows


def _resolve_bounded_followups(artifacts, rows, entries, refs):
    """Connect a bounded, incomplete attempt to its verified successor checkpoint."""
    outputs = {}
    for ref in refs.get('HOST_REPORT_OUTPUT_BINDING', []):
        binding = artifacts.read_json(ref)
        if binding.get('origin') == 'HOST_REPORT_OUTPUT_BINDING':
            outputs[binding['report_result_ref']] = binding['role_output_ref']
    decisions = {}
    for ref in refs.get('DECISION_MEDIATION_RESULT', []):
        result = artifacts.read_json(ref)
        decision = result.get('mediation') or {}
        if result.get('action') == 'MEDIATION_READY' and decision.get('outcome') == 'FOLLOWUP_DECOMPOSITION':
            decisions[decision['handoff_ref']] = ref
    directions = {}
    for ref in refs.get('DECISION_HANDOFF', []):
        finding = artifacts.read_json(ref)
        if (ref in decisions and finding.get('origin') == 'HOST_INTERNAL_ESCALATION'
                and finding.get('origin_activity') == 'EXECUTOR_IMPLEMENT'
                and finding.get('category') == 'INTERNAL_FINDING' and finding.get('permissions_expanded') is False):
            directions[finding['original_result_ref']] = decisions[ref]

    intents = {owner: value for kind, _, owner, _, value in entries if kind == 'TASK_INTENT'}
    checkpoints = {task: row['checkpoint_ref'] for task, row in rows.items() if row['checkpoint_ref']}
    # Task IDs arrive in selection order. Resolve the chain from its checkpoint
    # back toward incomplete work, with each edge requiring its own Decision.
    for child, child_row in reversed(rows.items()):
        relation = child_row['relationship']
        if child not in checkpoints or not relation or relation.get('kind') != 'FOLLOWUP':
            continue
        parent = relation['parent_task_id']
        row = rows.get(parent)
        if not row or row['acceptance_refs'] or not row['closure_required'] or len(row['failure_refs']) != 1:
            continue
        failed = row['failure_refs'][0]
        output_ref = outputs.get(failed)
        decision_ref = directions.get(failed)
        if not output_ref or not decision_ref or relation['parent_ref'] not in row['evidence_refs']:
            continue
        if not {decision_ref, relation['parent_ref']} <= set(intents[child]['authority_refs']):
            continue
        artifacts.assert_task_reference(relation['parent_ref'], 'EXECUTION_REPORT', parent)
        artifacts.assert_task_reference(output_ref, 'DECISION', parent)
        output = artifacts.read_json(output_ref)
        if ((output.get('origin'), output.get('activity'), output.get('task_id')) !=
                ('HOST_ROLE_OUTPUT', 'EXECUTOR_IMPLEMENT', parent)
                or output.get('result') != artifacts.read_json(failed)):
            continue
        touched = _bounded_execution_paths(output, row['intent_ref'])
        if touched is None:
            continue
        checkpoint = checkpoints[child]
        proof = artifacts.read_json(checkpoint)
        receipt = proof.get('receipt') or {}
        if (proof.get('origin') != 'HOST_COMMIT_RECEIPT' or receipt.get('final_status') != ''
                or not touched <= set(receipt.get('staged_files', []))):
            continue
        row.update(closure_required=False, disposition='RESOLVED_BY_FOLLOWUP', successor_task_id=child)
        row['evidence_refs'] += [decision_ref, output_ref, checkpoint]
        checkpoints[parent] = checkpoint


def _bounded_execution_paths(output, intent_ref):
    invocation = output.get('invocation') or {}
    evidence = invocation.get('host_execution_evidence') or {}
    if evidence.get('origin') != 'HOST_EXECUTOR_EXECUTION_EVIDENCE':
        return None
    binding = evidence.get('binding') or {}
    if binding.get('intent_ref') != intent_ref or binding.get('task_id') != output['task_id']:
        return None
    try:
        policy = json.loads(evidence['policy_json'], object_pairs_hook=unique_json_object)
    except (KeyError, TypeError, ValueError):
        return None
    if (policy.get('binding') != binding or policy.get('native_shell_available_for_implementation') is not False
            or policy.get('executor_only_replace_file') is not True):
        return None
    receipt = evidence.get('adapter_receipt') or {}
    if (receipt.get('success') is not True or receipt.get('terminal_status') != 'completed'
            or not isinstance(receipt.get('tool_audit'), list)):
        return None
    fixed = invocation.get('host_native_fixed_tests') or {}
    tests = fixed.get('tests', {})
    readonly = {'list_files', 'read_file', 'read_arxiv', 'search_public_math', 'read_lean_source',
                'git_status', 'git_diff'}
    touched = set()
    for call in receipt['tool_audit']:
        action, target = call.get('operation'), call.get('target')
        if call.get('workspace') != policy.get('workspace'):
            return None
        if call.get('result') != 'success':
            if call.get('effects') == 'NOT_APPLIED':
                continue
            return None
        if action == 'replace_file' and target in policy.get('writable_paths', []) and target in binding.get('scope', []):
            touched.add(target)
        elif action == 'run_test':
            result = tests.get(target, {}).get('result', {})
            termination = result.get('termination') or {}
            if (fixed.get('binding') != binding or result.get('passed') is not True
                    or termination.get('unknown_side_effect') is not False
                    or termination.get('tree_terminated_confirmed') is not True):
                return None
        elif action not in readonly:
            return None
    return touched


def verify_saved_no_commit(artifacts: Any, evidence: dict[str, Any], *, project: str, stage_id: str,
                           task_id: str, workspace: Path, authority: dict[str, str]) -> None:
    """Read-only historical verification; this cannot authorize/replay a Task."""
    require_no_commit_evidence(evidence)
    binding = evidence["binding"]
    if ((binding["project"], binding["stage_id"], binding["task_id"]) != (project, stage_id, task_id)
            or binding["workspace"] != str(workspace.resolve())):
        raise WorkflowError("saved no-commit identity/workspace mismatch")
    stage_ref = binding["stage_input_ref"]
    if (stage_ref not in authority or hashlib.sha256(authority[stage_ref].encode("utf-8")).hexdigest()
            != binding["stage_input_sha256"]):
        raise WorkflowError("saved no-commit Stage authority changed or is unavailable")
    fields = {"intent_ref": "TASK_INTENT", "final_ref": "FINAL_TASK_CONSTRAINT", "report_ref": "EXECUTION_REPORT",
              "acceptance_ref": "ACCEPTANCE", "report_result_ref": "DECISION"}
    refs = binding["required_artifact_refs"]
    required = {binding[key] for key in fields}
    for key, kind in fields.items():
        ref = binding[key]
        if ref not in refs:
            raise WorkflowError("saved no-commit omitted a required formal reference")
        artifacts.assert_task_reference(ref, kind, task_id)
        artifacts.read(ref)
    intent = artifacts.read_json(binding["intent_ref"])
    validate(intent, INTENT_SCHEMA)
    if intent["task_id"] != task_id or intent["scope"] != binding["scope"]:
        raise WorkflowError("saved no-commit Intent/scope mismatch")
    if evidence['schema_version'] == 2:
        proof = evidence['policy']['verification_checkpoint']
        grant = ScopeGrant.from_authority(proof['grant_ref'], authority.get(proof['grant_ref']))
        relation = intent['relationship'] or {}
        parent = relation.get('parent_task_id')
        if (grant.authority_sha256 != proof['grant_sha256'] or grant.project != project
                or grant.workspace != binding['workspace'] or not parent or relation.get('kind') != 'FOLLOWUP'
                or not grant.contains(parent, stage=stage_id, relationship_check=False)
                or not grant.contains(task_id, stage=stage_id, relationship_check=False)
                or relation.get('parent_ref') != proof['predecessor_report_ref']
                or relation['parent_ref'] not in intent['authority_refs']):
            raise WorkflowError('saved verification checkpoint lacks the actual parent and granted followup')
        artifacts.assert_task_reference(relation['parent_ref'], 'EXECUTION_REPORT', parent)
        artifacts.read(relation['parent_ref'])
        predecessor = proof['predecessor_checkpoint_ref']
        artifacts.assert_task_reference(predecessor, 'DECISION', parent)
        record = artifacts.read_json(predecessor)
        if record.get('task_id') != parent or record.get('origin') not in {'HOST_COMMIT_RECEIPT', 'HOST_NO_DEV_CHANGE'}:
            raise WorkflowError('saved verification checkpoint lacks actual predecessor checkpoint')
    acceptance = artifacts.read_json(binding["acceptance_ref"])
    report = artifacts.read_json(binding["report_result_ref"])
    for value, node, action in ((acceptance, Node.PROMOTER_RESULT_REVIEW, "TASK_ACCEPTED"),
                                (report, Node.EXECUTOR_IMPLEMENT, "REPORT_READY")):
        validate(value, result_schema(node))
        if value["action"] != action or not value["evidence"] or not all(value["evidence"].values()):
            raise WorkflowError("saved no-commit Result Gate is incomplete")
    if sum(a["kind"] == "EXECUTION_REPORT" for a in report["artifacts"]) != 1:
        raise WorkflowError("saved no-commit requires one Execution Report")
    for artifact in report["artifacts"]:
        candidates = []
        for ref in refs:
            try:
                artifacts.assert_task_reference(ref, artifact["kind"], task_id)
            except WorkflowError:
                continue
            if artifacts.read(ref) == artifact["content"]:
                candidates.append(ref)
        if len(candidates) != 1 or (artifact["kind"] == "EXECUTION_REPORT" and candidates[0] != binding["report_ref"]):
            raise WorkflowError("saved no-commit required artifact cannot be verified")
        required.add(candidates[0])
    if required != set(refs):
        raise WorkflowError("saved no-commit has unknown required artifact references")
