"""Actual Runtime/Engine/Git handoffs, scripted replies and zero model fees."""
import copy
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from loommode.codex.adapter import AdapterTurnResult
from loommode.codex.errors import ErrorCategory, ErrorRecord
from loommode.roles.contracts import parse_result
from loommode.tools.runtime import ToolPhase, ToolProfile
from loommode.workflow.errors import OutputProblem, ReadOnlyHandoffUnavailable, WorkflowError
from loommode.workflow.managed_cli import parse_completed_cli_result, cli_argv
from loommode.workflow.transitions import Node
from tests.fake_workflow_adapter import FakeWorkflowAdapter
from tests.test_no_dev_change import NoChangeScene
from tests.workflow_support import response, PASS_EVIDENCE, fill_governance_result, mediation


class ReplyAdapter(FakeWorkflowAdapter):
    """Simulate completed AI text, using real bounded tools only on implementation."""
    replies = None

    def run_turn(self, **kwargs):
        node = Node(kwargs['prompt'].split('\nACTIVITY: ')[1].split('\n', 1)[0])
        correcting = self.registry.get(kwargs['thread_id']).activity_metadata.get('purpose') == 'REPORT_CORRECTION'
        validator = kwargs['result_validator']
        def read(original):
            texts = (self.replies or {}).get(node, [])
            return validator(texts.pop(0) if texts else original)
        try:
            if correcting:
                runtime = self.runtimes[kwargs['thread_id']]
                assert runtime.profile == ToolProfile.READ_ONLY_REVIEW
                assert not runtime.policy.writable_paths and not runtime.policy.test_specs
                self.prompts.append(kwargs)
                expected, result = self.script.pop(0)
                assert expected == node
                return AdapterTurnResult(True, kwargs['thread_id'], 'report-only', 'completed',
                    read(json.dumps(result)), [], (), 0, None, ('turn/completed',))
            return super().run_turn(**{**kwargs, 'result_validator': read})
        except WorkflowError as error:
            return AdapterTurnResult(False, kwargs['thread_id'], 'completed-bad-output', 'completed', None,
                [], (), 0, ErrorRecord(ErrorCategory.STRUCTURED_OUTPUT_ERROR, str(error)), ('turn/completed',))


class HandoffCorrectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='loommode-a5-')
        self.root = Path(self.temp.name)
        self.scenes = []

    def tearDown(self):
        evidence = os.environ.get('LOOMMODE_A5_TEST_EVIDENCE')
        if evidence:
            snapshots = []
            for scene in self.scenes:
                state = scene.engine.state
                refs = {ref for values in state.artifact_refs.values() for ref in values}
                snapshots.append({'state': state.as_dict(), 'artifacts': {ref: scene.artifacts.read(ref) for ref in refs},
                    'git_before': scene.before, 'git_after': scene.git_facts(),
                    'calls': [{'activity': item['prompt'].split('\nACTIVITY: ')[1].split('\n', 1)[0],
                               'context': item['thread_id'], 'profile': item['tool_profile'].value}
                              for item in scene.adapter.prompts],
                    'tool_audits': {ref: [a.as_dict() for a in runtime.audit_since(0)]
                                    for ref, runtime in scene.adapter.runtimes.items()}})
            target = Path(evidence) / (self._testMethodName + '.json')
            target.write_text(json.dumps({'kind': 'NO_FEE_SCRIPTED_ROLE_REAL_ENGINE_GIT_PROOF',
                'test': self.id(), 'snapshots': snapshots}, indent=2), encoding='utf-8')
        self.temp.cleanup()

    def scene(self):
        scene = NoChangeScene(self.root, adapter_type=ReplyAdapter, mixed=True)
        scene.adapter.replies = {}
        self.scenes.append(scene)
        scene.advance(Node.EXECUTOR_IMPLEMENT)
        return scene

    def report(self):
        return response(Node.EXECUTOR_IMPLEMENT, 'REPORT_READY', evidence=PASS_EVIDENCE)

    def test_normal_repair_records_confirmed_content_without_default_count_stop(self):
        from hashlib import sha256
        from types import SimpleNamespace

        scene = self.scene()
        scene.advance(Node.PROMOTER_RESULT_REVIEW)
        engine = scene.engine
        state = engine.state
        path = engine.executor.stage_policy.workspace / 'calc.py'
        scope = ['calc.py']
        audit = {'tool': 'loommode_replace_file', 'result': 'success', 'target': scope[0],
                 'evidence': {'after_sha256': sha256(path.read_bytes()).hexdigest()}}
        captured = {'binding': {'scope': scope}, 'adapter_receipt': {'terminal_status': 'completed', 'tool_audit': [audit]}}
        engine.executor._execution_evidence[state.task_id] = captured
        engine.executor.adapter.config = SimpleNamespace(bounded_host_file_edits=True)
        with patch.object(engine, '_execution_material', return_value={'evidence': captured}):
            first = engine._consume_allowance(state, 'repair', {'action': 'TASK_REPAIR', 'handoff': 'First correction'})
            self.assertTrue(engine._allowance_available(state, 'repair'))
            old = path.read_bytes()
            path.write_bytes(old + b'\n# Confirmed second content.\n')
            with self.assertRaisesRegex(WorkflowError, 'confirmed tool effect'):
                engine._consume_allowance(state, 'repair', {'action': 'TASK_REPAIR', 'handoff': 'Unconfirmed correction'})
            audit['evidence']['after_sha256'] = sha256(path.read_bytes()).hexdigest()
            second = engine._consume_allowance(state, 'repair', {'action': 'TASK_REPAIR', 'handoff': 'Distinct correction'})
            self.assertNotEqual(scene.artifacts.read_json(first)['source']['confirmed_content'],
                                scene.artifacts.read_json(second)['source']['confirmed_content'])
            self.assertTrue(engine._allowance_available(state, 'repair'))
            self.assertEqual(engine._allowance_totals(state)['repair'], 2)

    def test_decision_keeps_outstanding_original_result_review_before_followup(self):
        scene = self.scene()
        scene.advance(Node.PROMOTER_RESULT_REVIEW)
        engine = scene.engine
        state = engine.state
        finding = engine.artifacts.save('DECISION', json.dumps({
            'resume_node': Node.PROMOTER_RESULT_REVIEW.value, 'requested_treatment': 'FOLLOWUP_DECOMPOSITION',
            'category': 'INTERNAL_FINDING', 'evidence_refs': [],
        }))
        state.decision_handoff_ref = finding
        decision = mediation('FOLLOWUP_DECOMPOSITION', handoff='Close the original review before any selection.')
        decision['mediation'].update(handoff_ref=finding, notice=None)
        if state.task_id not in engine._unclosed_tasks(state):
            self.fail('The fixture must still require closure of its original Task')
        with self.assertRaisesRegex(OutputProblem, 'original result review still has outstanding obligations'):
            engine._check_handoff(Node.DECISION_MEDIATION, decision, state)
        decision['mediation']['outcome'] = 'RETAIN_INTERNAL'
        engine._check_handoff(Node.DECISION_MEDIATION, decision, state)
        self.assertEqual(engine._mediate(state, decision), Node.PROMOTER_RESULT_REVIEW)
        self.assertIsNone(state.acceptance_ref)

    def test_unavailable_read_only_review_retains_result_and_resumes_after_decision(self):
        scene = self.scene()
        node = Node.PROMOTER_RESULT_REVIEW
        scene.advance(node)
        engine = scene.engine
        report_ref = engine.state.latest_execution_report_ref
        git_before = scene.git_facts()

        failure = ReadOnlyHandoffUnavailable('known-review', {'terminal_status': 'failed'}, {'first_turn_id': 'old-review'})
        with patch.object(engine.roles, 'invoke', side_effect=failure):
            engine.step()
        self.assertEqual(engine.state.current_node, Node.DECISION_MEDIATION)
        finding_ref = engine.state.decision_handoff_ref
        finding = scene.artifacts.read_json(finding_ref)
        self.assertEqual(finding['origin_activity'], node)
        self.assertEqual(finding['category'], 'INTERNAL_FINDING')
        self.assertTrue(scene.artifacts.read_json(finding['evidence_refs'][0])['invocation']['host_read_only_unavailable'])

        judgment = mediation('RETAIN_INTERNAL', handoff='Resume review using the unchanged saved result and tool evidence.')
        judgment['mediation'].update(handoff_ref=finding_ref, notice=None)
        scene.adapter.script.insert(0, (Node.DECISION_MEDIATION, judgment))
        engine.step()
        self.assertEqual(engine.state.current_node, node)
        self.assertEqual(engine.state.latest_execution_report_ref, report_ref)
        self.assertIn(engine.state.mediation_result_ref, engine._materials(engine.state, node))
        self.assertEqual(scene.git_facts(), git_before)
        engine.step()
        self.assertIsNotNone(engine.state.acceptance_ref)
        self.assertEqual(scene.git_facts(), git_before)

    def test_selection_supplies_original_retained_mediation_for_current_task(self):
        engine = self.scene().engine
        state = engine.state

        def save_direction(task_id, reason):
            finding = engine.artifacts.save('DECISION', json.dumps({
                'stage_id': state.stage_id,
                'task_id': task_id,
                'reason': reason,
            }))
            direction = engine.artifacts.save('DECISION', json.dumps({
                'mediation': {'handoff_ref': finding},
            }))
            return finding, direction

        unrelated = save_direction('FX-A1-A99', 'An unrelated Task finding.')
        original = save_direction(state.task_id, 'Permit a normal proof follow-up.')
        latest = save_direction(state.task_id, 'Keep the original limits and resume selection.')
        state.artifact_refs['DECISION_MEDIATION_RESULT'] = [unrelated[1], original[1], latest[1]]
        state.mediation_result_ref = latest[1]

        materials = engine._materials(state, Node.TASK_SELECTION)
        for ref in (*original, *latest):
            self.assertEqual(materials[ref], engine.artifacts.read(ref))
        self.assertNotIn(unrelated[1], materials)

    def test_decision_acceptance_can_review_completed_effects_without_reimplementation(self):
        scene = self.scene()
        scene.advance(Node.PROMOTER_RESULT_REVIEW)
        engine = scene.engine
        state = engine.state
        node = Node.PROMOTER_DECISION_ACCEPTANCE
        state.current_node = node.value
        state.decision_treatment_used = True
        git_before = scene.git_facts()

        attempt = response(node, 'DECISION_ACCEPTED')
        with self.assertRaisesRegex(OutputProblem, 'unchanged Final cannot authorize'):
            engine._check_handoff(node, attempt, state)
        self.assertEqual(engine._guard_route(state, node, attempt), Node.DECISION_MEDIATION)

        review = response(node, 'REQUEST_INDEPENDENT_REVIEW')
        engine._check_handoff(node, review, state)
        self.assertEqual(engine._guard_route(state, node, review), Node.INDEPENDENT_REVIEW)
        self.assertTrue(state.independent_review_used)
        self.assertIsNone(state.acceptance_ref)
        self.assertEqual(scene.git_facts(), git_before)
        with self.assertRaisesRegex(OutputProblem, 'unused review path'):
            engine._check_handoff(node, review, state)

    def test_host_records_empty_stage_triage_without_reopening_task(self):
        scene = self.scene()
        node = Node.STAGE_ISSUE_TRIAGE
        scene.advance(node)
        git_before = scene.git_facts()
        checkpoint_refs = dict(scene.engine.state.task_checkpoint_refs)
        scene.adapter.replies[node] = [json.dumps(response(node, 'TRIAGE_READY', artifacts=[]))]

        scene.advance(Node.STAGE_MACHINE_CLOSE)

        state = scene.engine.state
        self.assertFalse(state.stage_issues)
        self.assertEqual(state.issue_triage, [])
        self.assertEqual(state.task_checkpoint_refs, checkpoint_refs)
        self.assertEqual(scene.git_facts(), git_before)
        calls = [item['prompt'] for item in scene.adapter.prompts if f'\nACTIVITY: {node.value}\n' in item['prompt']]
        self.assertEqual(len(calls), 1)
        self.assertIn('Host can record the mechanical empty fact', calls[0])
        outputs = [scene.artifacts.read_json(ref) for ref in state.artifact_refs['ROLE_OUTPUT']]
        original = next(output for output in outputs if output.get('activity') == 'STAGE_ISSUE_TRIAGE')
        self.assertEqual(original['result']['artifacts'], [])
        receipts = [scene.artifacts.read_json(ref) for ref in state.artifact_refs['DECISION_PLAN']
                    if 'HOST_EMPTY_STAGE_ISSUE_TRIAGE' in scene.artifacts.read(ref)]
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0]['acceptance_ref'], state.stage_acceptance_ref)
        self.assertEqual(receipts[0]['issue_count'], 0)
        self.assertFalse(any(key.endswith(node.value) for key in state.mediation_counts))

    def test_stage_knowledge_corrects_goal_and_citations_with_original_refs(self):
        scene = self.scene()
        node = Node.STAGE_KNOWLEDGE
        scene.advance(node)
        state = scene.engine.state
        approved = scene.artifacts.read_json(state.stage_plan_ref)
        materials = scene.engine._materials(state, node)
        binding = json.loads(materials['HOST_STAGE_KNOWLEDGE_INPUT'])
        self.assertEqual(binding['goal'], approved['goal'])
        self.assertEqual(binding['task_checkpoints'], state.task_checkpoint_refs)
        self.assertIn(state.stage_input_ref, binding['evidence_refs'])
        self.assertNotIn('approved-resources', binding['evidence_refs'])
        valid = fill_governance_result(node, response(node, 'KNOWLEDGE_READY', evidence=PASS_EVIDENCE), state.as_dict())
        valid['knowledge']['goal'] = approved['goal']
        invalid = copy.deepcopy(valid)
        invalid['knowledge']['goal'] += ' in different words'
        invalid['knowledge']['evidence_refs'].append('approved-resources')
        scene.adapter.replies[node] = [json.dumps(invalid)]
        scene.adapter.script.insert(1, (node, valid))

        scene.advance(Node.STAGE_CLOSE_SYNC)

        updated = scene.engine.state
        text = scene.artifacts.read(updated.stage_knowledge_ref)
        self.assertIn(approved['goal'], text)
        self.assertNotIn('in different words', text)
        self.assertEqual(updated.task_checkpoint_refs, state.task_checkpoint_refs)
        self.assertFalse(updated.owner_accepted)
        self.assertEqual([count for key, count in updated.mediation_counts.items() if key.endswith(node.value)], [1])

    def test_host_binds_unsupplied_knowledge_identity_from_accepted_stage(self):
        scene = self.scene()
        node = Node.STAGE_KNOWLEDGE
        scene.advance(node)
        before = scene.engine.state
        reply = fill_governance_result(node, response(node, 'KNOWLEDGE_READY', evidence=PASS_EVIDENCE),
                                       before.as_dict())
        for key in ('stage_id', 'goal', 'plan_ref', 'acceptance_ref'):
            reply['knowledge'][key] = None
        for item in reply['knowledge']['chain']:
            for key in ('series_id', 'checkpoint_ref', 'disposition'):
                item[key] = None
        scene.adapter.replies[node] = [json.dumps(reply)]
        scene.advance(Node.STAGE_CLOSE_SYNC)

        final = scene.engine.state
        self.assertIn(scene.artifacts.read_json(before.stage_plan_ref)['goal'],
                      scene.artifacts.read(final.stage_knowledge_ref))
        self.assertEqual(final.task_checkpoint_refs, before.task_checkpoint_refs)
        self.assertFalse(any(key.endswith(node.value) for key in final.mediation_counts))
        outputs = [scene.artifacts.read_json(ref) for ref in final.artifact_refs['ROLE_OUTPUT']]
        original = next(output for output in outputs if output.get('activity') == node.value)
        self.assertIsNone(original['result']['knowledge']['goal'])

    def test_host_knowledge_binding_does_not_break_rejected_output_correction(self):
        scene = self.scene()
        node = Node.STAGE_KNOWLEDGE
        scene.advance(node)
        state = scene.engine.state
        valid = fill_governance_result(node, response(node, 'KNOWLEDGE_READY', evidence=PASS_EVIDENCE),
                                       state.as_dict())
        for key in ('stage_id', 'goal', 'plan_ref', 'acceptance_ref'):
            valid['knowledge'][key] = None
        valid['knowledge']['residuals'] = []
        invalid = copy.deepcopy(valid)
        invalid['knowledge']['evidence_refs'] = ['unregistered-evidence']
        scene.adapter.replies[node] = [json.dumps(invalid)]
        scene.adapter.script.insert(1, (node, valid))

        scene.advance(Node.STAGE_CLOSE_SYNC)

        final = scene.engine.state
        self.assertIsNotNone(final.stage_knowledge_ref)
        self.assertEqual(final.task_checkpoint_refs, state.task_checkpoint_refs)
        self.assertEqual([count for key, count in final.mediation_counts.items() if key.endswith(node.value)], [1])

    def finding(self, node, treatment='REPORT_CORRECTION'):
        return response(node, 'HUMAN_REQUIRED', artifacts=[], escalation={
            'origin_role': 'Executor' if node == Node.INDEPENDENT_REVIEW else 'Promoter',
            'origin_activity': node.value, 'stage_id': 'FX-A1', 'task_id': 'FX-A1-A0',
            'category': 'INTERNAL_FINDING', 'reason': 'Original report lacks explanation of the fixed test result.',
            'evidence_refs': ['owner'], 'requested_treatment': treatment})

    def test_normal_and_wrapped_real_cricket_reply_reach_actual_result_gate_checkpoint(self):
        fixture = json.loads((Path(__file__).parent / 'fixtures/cricket132_completed_reply.json').read_text(encoding='utf-8'))
        parsed, _ = parse_completed_cli_result(fixture['raw'].encode(), fixture['events'])
        self.assertEqual(parsed['action'], 'REPORT_READY')
        scene = self.scene()
        scene.adapter.replies[Node.EXECUTOR_IMPLEMENT] = [fixture['raw']]
        scene.advance(Node.TASK_COMPLETE)
        state = scene.engine.state
        self.assertTrue(state.acceptance_ref)
        self.assertEqual(state.commit_receipt['staged_files'], ['calc.py'])
        raw = [scene.artifacts.read_json(ref) for ref in state.artifact_refs['ROLE_OUTPUT']]
        self.assertTrue(any((item['invocation'] or {}).get('raw_output') == fixture['raw'] for item in raw))
        self.assertFalse(any(key.startswith('report-correction') for key in state.mediation_counts))

    def test_missing_report_corrects_once_without_reexecuting_code_or_tests(self):
        scene = self.scene()
        bad = self.report(); bad['artifacts'] = []
        scene.adapter.replies[Node.EXECUTOR_IMPLEMENT] = [json.dumps(bad)]
        scene.adapter.script.insert(1, (Node.EXECUTOR_IMPLEMENT, self.report()))
        scene.engine.step()
        self.assertEqual(scene.engine.state.current_node, Node.EXECUTOR_REPORT_READY)
        writer = scene.adapter.runtimes[scene.executor.main_context]
        audit = writer.audit_since(0)
        self.assertEqual(sum(item.tool == 'loommode_replace_file' for item in audit), 1)
        self.assertEqual(sum(item.tool == 'loommode_run_test' for item in audit), 1)
        self.assertEqual(writer.phase, ToolPhase.SUSPENDED)
        self.assertEqual(scene.engine.state.mediation_counts['report-correction|FX-A1-A0|EXECUTOR_IMPLEMENT'], 1)
        scene.advance(Node.TASK_COMPLETE)

    def test_prose_only_then_failed_correction_automatically_runs_decision_no_replay(self):
        scene = self.scene()
        scene.adapter.replies[Node.EXECUTOR_IMPLEMENT] = ['Code changed; tests passed; missing control.', 'Still missing control.']
        scene.adapter.script.insert(1, (Node.EXECUTOR_IMPLEMENT, self.report()))
        decision = mediation('RETAIN_INTERNAL', handoff=json.dumps(self.report()))
        decision['mediation']['notice'] = None
        scene.adapter.script.insert(2, (Node.DECISION_MEDIATION, decision))
        scene.engine.step()
        self.assertEqual(scene.engine.state.current_node, Node.DECISION_MEDIATION)
        scene.engine.step()
        self.assertEqual(scene.engine.state.current_node, Node.EXECUTOR_IMPLEMENT)
        before = len(scene.adapter.prompts)
        scene.engine.step()
        self.assertEqual(len(scene.adapter.prompts), before)
        self.assertEqual(scene.engine.state.current_node, Node.EXECUTOR_REPORT_READY)
        self.assertEqual(len(scene.engine.state.artifact_refs['HOST_ALLOWANCE_CONSUMPTION']), 1)
        self.assertFalse(scene.engine.state.waiting_human)
        self.assertFalse(any(scene.artifacts.read_json(ref).get('origin') == 'DECISION_OWNER_NOTICE'
            for ref in scene.engine.state.artifact_refs.get('DECISION_NOTICE', [])))
        scene.advance(Node.TASK_COMPLETE)

    def test_downstream_material_gap_returns_to_original_executor_report_only(self):
        scene = self.scene(); scene.advance(Node.PROMOTER_RESULT_REVIEW)
        original = scene.engine.state.latest_execution_report_ref
        scene.adapter.script[:0] = [(Node.PROMOTER_RESULT_REVIEW, self.finding(Node.PROMOTER_RESULT_REVIEW)),
                                   (Node.EXECUTOR_IMPLEMENT, self.report())]
        scene.engine.step()
        self.assertEqual(scene.engine.state.current_node, Node.COMMIT_AUTHORIZATION)
        self.assertNotEqual(scene.engine.state.latest_execution_report_ref, original)
        scene.artifacts.read(original)
        writer = scene.adapter.runtimes[scene.executor.main_context]
        self.assertEqual(sum(a.tool == 'loommode_run_test' for a in writer.audit_since(0)), 1)
        scene.advance(Node.TASK_COMPLETE)

    def test_repeated_downstream_gap_and_conflict_reach_decision_without_owner_notice(self):
        for repeated in (False, True):
            with self.subTest(repeated=repeated):
                self.root = Path(self.temp.name) / str(repeated)
                scene = self.scene(); scene.advance(Node.PROMOTER_RESULT_REVIEW)
                finding = self.finding(Node.PROMOTER_RESULT_REVIEW, 'REPORT_CORRECTION' if repeated else 'RETAIN_INTERNAL')
                prefix = [(Node.PROMOTER_RESULT_REVIEW, finding)]
                if repeated:
                    prefix += [(Node.EXECUTOR_IMPLEMENT, self.report()), (Node.PROMOTER_RESULT_REVIEW, copy.deepcopy(finding))]
                decision = mediation('RETAIN_INTERNAL', handoff=json.dumps(response(Node.PROMOTER_RESULT_REVIEW, 'TASK_ACCEPTED', evidence=PASS_EVIDENCE)))
                decision['mediation']['notice'] = None
                prefix += [(Node.DECISION_MEDIATION, decision)]
                scene.adapter.script[:0] = prefix
                scene.engine.step(); self.assertEqual(scene.engine.state.current_node, Node.DECISION_MEDIATION)
                scene.engine.step()
                self.assertFalse(scene.engine.state.waiting_human)
                self.assertFalse(any(scene.artifacts.read_json(ref).get('origin') == 'DECISION_OWNER_NOTICE'
                    for ref in scene.engine.state.artifact_refs.get('DECISION_NOTICE', [])))
                if repeated:
                    self.assertNotEqual(scene.engine.state.role_context_refs['Promoter'], scene.engine.state.executor_context_ref)
                    scene.adapter.script.pop(0)  # Interpreted control needs no model turn.
                scene.advance(Node.TASK_COMPLETE)

    def test_fresh_review_correction_preserves_masked_state_and_read_only_context(self):
        scene = self.scene(); scene.advance(Node.PROMOTER_RESULT_REVIEW)
        scene.adapter.script[:0] = [
            (Node.PROMOTER_RESULT_REVIEW, response(Node.PROMOTER_RESULT_REVIEW, 'REQUEST_INDEPENDENT_REVIEW')),
            (Node.INDEPENDENT_REVIEW, response(Node.INDEPENDENT_REVIEW, 'REVIEW_READY')),
            (Node.INDEPENDENT_REVIEW, response(Node.INDEPENDENT_REVIEW, 'REVIEW_READY'))]
        scene.adapter.replies[Node.INDEPENDENT_REVIEW] = ['Review done; missing control.']
        scene.engine.step(); scene.engine.step()
        correction = scene.adapter.prompts[-1]['prompt']
        state = json.loads(correction.split('\nCURRENT STATE: ')[1].split('\nEXPLICIT MATERIAL')[0])
        for field in ('last_result', 'latest_execution_report_ref', 'executor_context_ref', 'acceptance_ref'):
            self.assertIsNone(state[field], field)
        self.assertEqual(state['artifact_refs'], {})
        self.assertEqual(scene.engine.state.active_review_context_ref, scene.executor.latest_review)
        self.assertTrue(scene.executor.review_has_report)
        scene.advance(Node.TASK_COMPLETE)

    def test_unknown_effects_save_failure_without_correction_or_decision(self):
        scene = self.scene()
        with patch.object(scene.executor, 'invoke', side_effect=WorkflowError('unknown side effects')):
            with self.assertRaises(WorkflowError):
                scene.engine.step()
        self.assertEqual(scene.engine.state.current_node, Node.FAILED)
        self.assertEqual(scene.engine.state.in_flight_activity, Node.EXECUTOR_IMPLEMENT)
        self.assertFalse(any(k.startswith('report-correction') for k in scene.engine.state.mediation_counts))

    def test_dynamic_fact_reference_gets_one_read_only_correction_before_decision(self):
        scene = self.scene(); scene.advance(Node.PROMOTER_RESULT_REVIEW)
        node = Node.PROMOTER_RESULT_REVIEW
        bad = self.finding(node, 'SAFE_STOP')
        bad['escalation']['evidence_refs'] = ['HOST_MANAGED_FIXED_TESTS']
        corrected = copy.deepcopy(bad)
        corrected['escalation']['evidence_refs'] = [scene.engine.state.latest_execution_report_ref, 'owner']
        scene.adapter.script[:0] = [(node, bad), (node, corrected)]
        before = scene.git_facts()
        scene.engine.step()
        state = scene.engine.state
        self.assertEqual(state.current_node, Node.DECISION_MEDIATION)
        handoff = scene.artifacts.read_json(state.decision_handoff_ref)
        self.assertEqual(handoff['evidence_refs'], corrected['escalation']['evidence_refs'])
        self.assertNotIn('HOST_MANAGED_FIXED_TESTS', scene.engine.authority)
        self.assertEqual(state.mediation_counts['report-correction|FX-A1-A0|PROMOTER_RESULT_REVIEW'], 1)
        self.assertEqual(scene.git_facts(), before)
        self.assertIsNone(state.acceptance_ref)
        self.assertIsNone(state.commit_receipt)
        self.assertEqual(sum('\nACTIVITY: PROMOTER_RESULT_REVIEW\n' in p['prompt'] for p in scene.adapter.prompts), 2)

    def test_repeated_unknown_evidence_stays_bounded_and_cannot_authorize_work(self):
        scene = self.scene(); scene.advance(Node.PROMOTER_RESULT_REVIEW)
        node = Node.PROMOTER_RESULT_REVIEW
        bad = self.finding(node, 'SAFE_STOP')
        bad['escalation']['evidence_refs'] = ['HOST_MANAGED_FIXED_TESTS']
        scene.adapter.script[:0] = [(node, bad), (node, copy.deepcopy(bad)),
                                    (Node.DECISION_MEDIATION, mediation('SAFE_STOP'))]
        scene.engine.step()
        self.assertEqual(scene.engine.state.current_node, Node.DECISION_MEDIATION)
        handoff = scene.artifacts.read_json(scene.engine.state.decision_handoff_ref)
        self.assertNotIn('HOST_MANAGED_FIXED_TESTS', handoff['evidence_refs'])
        scene.engine.step()
        self.assertEqual(scene.engine.state.current_node, Node.HUMAN_BLOCK)
        self.assertIsNone(scene.engine.state.acceptance_ref)
        self.assertIsNone(scene.engine.state.commit_receipt)
        self.assertIsNone(scene.executor.checkpoint_binding)

    def test_decision_itself_gets_one_read_only_format_correction(self):
        scene = self.scene(); scene.advance(Node.PROMOTER_RESULT_REVIEW)
        scene.adapter.script.insert(0, (Node.PROMOTER_RESULT_REVIEW, self.finding(Node.PROMOTER_RESULT_REVIEW, 'RETAIN_INTERNAL')))
        scene.engine.step()
        decision = mediation('RETAIN_INTERNAL')
        decision['mediation'].update(handoff_ref=scene.engine.state.decision_handoff_ref, notice=None)
        scene.adapter.script[:0] = [(Node.DECISION_MEDIATION, copy.deepcopy(decision)), (Node.DECISION_MEDIATION, decision)]
        scene.adapter.replies[Node.DECISION_MEDIATION] = ['Decision reached; missing control.']
        scene.engine.step()
        self.assertEqual(scene.engine.state.current_node, Node.PROMOTER_RESULT_REVIEW)
        key = f'report-correction|FX-A1-A0|DECISION_MEDIATION|{scene.engine.state.decision_handoff_ref}'
        self.assertEqual(scene.engine.state.mediation_counts[key], 1)
        scene.advance(Node.TASK_COMPLETE)

    def test_stage_review_rejection_uses_the_fresh_read_only_correction(self):
        scene = NoChangeScene(self.root, adapter_type=ReplyAdapter, mixed=True)
        self.scenes.append(scene)
        node = Node.STAGE_REVIEW
        scene.advance(node)
        acceptable = copy.deepcopy(scene.adapter.script[0][1])
        scene.adapter.script.insert(1, (node, acceptable))
        scene.adapter.replies = {node: ['Stage review is missing the structured result']}
        scene.engine.step()
        self.assertEqual(scene.engine.state.current_node, Node.STAGE_PLANNING)
        self.assertIsNone(scene.engine.state.formal_task_intent_ref)
        calls = [item for item in scene.adapter.prompts if f'\nACTIVITY: {node.value}\n' in item['prompt']]
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(call['tool_profile'] == ToolProfile.READ_ONLY_REVIEW for call in calls))
        self.assertNotEqual(calls[0]['thread_id'], calls[1]['thread_id'])

    def test_rejected_normal_decision_handoff_is_resolved_without_redispatch(self):
        scene = self.scene()
        node = Node.STAGE_MACHINE_CLOSE
        scene.advance(node)
        before = dict(scene.engine.state.task_checkpoint_refs)
        normal = response(node, 'MACHINE_CLOSE_READY')
        scene.adapter.script.insert(1, (node, copy.deepcopy(normal)))
        scene.adapter.replies[node] = ['missing result', 'still missing']
        scene.engine.step()
        state = scene.engine.state
        self.assertEqual(state.current_node, Node.DECISION_MEDIATION)
        finding = scene.artifacts.read_json(state.decision_handoff_ref)
        self.assertEqual(finding['requested_treatment'], 'HANDOFF_CORRECTION')
        self.assertFalse(state.in_flight_activity)
        self.assertEqual(state.task_checkpoint_refs, before)

        resolution = mediation('RETAIN_INTERNAL', handoff=json.dumps(normal))
        resolution['mediation'].update(handoff_ref=state.decision_handoff_ref, notice=None)
        scene.adapter.script.insert(0, (Node.DECISION_MEDIATION, resolution))
        scene.engine.step()
        self.assertEqual(scene.engine.state.current_node, node)
        calls = len(scene.adapter.prompts)
        scene.engine.step()
        self.assertEqual(scene.engine.state.current_node, Node.STAGE_KNOWLEDGE)
        self.assertEqual(len(scene.adapter.prompts), calls)
        self.assertEqual(scene.engine.state.task_checkpoint_refs, before)

    def test_failed_mediation_retains_original_finding_without_recursive_dispatch(self):
        scene = self.scene()
        node = Node.STAGE_MACHINE_CLOSE
        scene.advance(node)
        normal = response(node, 'MACHINE_CLOSE_READY')
        scene.adapter.script.insert(1, (node, copy.deepcopy(normal)))
        scene.adapter.replies[node] = ['missing result', 'still missing']
        scene.engine.step()
        original = scene.engine.state.decision_handoff_ref
        wrong = mediation('RETAIN_INTERNAL', handoff='repeat the same unvalidated control')
        wrong['mediation'].update(handoff_ref=original, notice=None)
        scene.adapter.script[:0] = [(Node.DECISION_MEDIATION, copy.deepcopy(wrong)), (Node.DECISION_MEDIATION, wrong)]
        scene.engine.step()
        state = scene.engine.state
        self.assertEqual(state.current_node, Node.HUMAN_BLOCK)
        self.assertIsNone(state.in_flight_activity)
        self.assertEqual(state.decision_handoff_ref, original)
        self.assertIsNone(state.mediation_result_ref)
        self.assertEqual(scene.artifacts.read_json(state.last_result['result_ref'])['activity'],
                         Node.DECISION_MEDIATION.value)

    def test_ambiguous_controls_and_duplicate_keys_are_not_accepted(self):
        report = self.report()
        for text in (json.dumps(report) * 2, '{bad' + json.dumps(report),
                     json.dumps({'data': [report]}) + json.dumps(report), '[' + json.dumps(report) + ']',
                     json.dumps(report).replace('"action":', '"action":"REPORT_READY","action":', 1)):
            with self.subTest(text=text[:40]), self.assertRaises(WorkflowError):
                parse_result(text, Node.EXECUTOR_IMPLEMENT)

    def test_decision_cannot_replay_implementation_through_other_mediation_outcomes(self):
        for outcome in ('OWNER_ATTENTION', 'REGISTER_ISSUE', 'PLANNER_ADJUSTMENT'):
            with self.subTest(outcome=outcome):
                self.root = Path(self.temp.name) / outcome
                scene = self.scene()
                scene.adapter.replies[Node.EXECUTOR_IMPLEMENT] = ['missing', 'still missing']
                scene.adapter.script.insert(1, (Node.EXECUTOR_IMPLEMENT, self.report()))
                scene.adapter.script.insert(2, (Node.DECISION_MEDIATION, mediation(outcome)))
                scene.engine.step()
                with self.assertRaises(WorkflowError):
                    scene.engine.step()
                self.assertEqual(scene.engine.state.current_node, Node.FAILED)


if __name__ == '__main__':
    unittest.main()
