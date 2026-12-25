"""Deterministic role envelopes over the production Engine and real local Git."""
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from loommode.codex.errors import ErrorCategory, LoomModeError
from loommode.host.canonical import _watch_text
from loommode.tools.git import GitRuntime
from loommode.workflow.errors import WorkflowError
from loommode.workflow.transitions import Node
from tests.test_no_dev_change import NoChangeScene
from tests.workflow_support import PASS_EVIDENCE, mediation, response


class HostOperationRecoveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_sparse_probe_is_read_only_and_never_widens_the_checkout(self):
        scene = NoChangeScene(self.root)
        repo = scene.repo
        subprocess.run(["git", "sparse-checkout", "set", "--no-cone", "/test_calc.py"], cwd=repo, check=True)
        (repo / "calc.py").write_text("changed outside sparse scope\n", encoding="utf-8")
        runtime = GitRuntime(repo, stageable=("calc.py", "not-created.py"), commit_messages=())
        before = scene.git_facts()
        probe = runtime.stage_readiness(["calc.py"])
        self.assertEqual(probe, {"ready": False, "reason": "SPARSE_PATH_EXCLUDED", "paths": ["calc.py"]})
        self.assertEqual(runtime.stage_readiness(["not-created.py"])["reason"], "SPARSE_PATH_EXCLUDED")
        self.assertEqual(scene.git_facts(), before)

    def test_real_index_lock_preserves_acceptance_then_rechecks_and_commits_once(self):
        scene = NoChangeScene(self.root, native=True, mixed=True)
        scene.advance(Node.COMMIT_AUTHORIZATION)
        engine = scene.engine
        before = scene.git_facts()
        accepted = engine.state.acceptance_ref
        lock = scene.repo / ".git/index.lock"
        with lock.open("xb") as stream:
            stream.write(b"owned A13 fixture")
        try:
            engine.step()
            self.assertEqual(engine.state.current_node, Node.DECISION_MEDIATION)
            self.assertEqual(engine.state.acceptance_ref, accepted)
            self.assertEqual(scene.git_facts(), before)
            self.assertEqual(scene.projection().capture().view["issues"], [])
            finding = scene.artifacts.read_json(engine.state.decision_handoff_ref)
            failure = scene.artifacts.read_json(finding["original_result_ref"])
            self.assertEqual((failure["reason"], failure["effects"]), ("INDEX_BUSY", "NOT_APPLIED"))
        finally:
            lock.unlink()

        decision = mediation("RETAIN_INTERNAL", handoff="Promoter review unchanged results and request a fresh probe.")
        decision["mediation"].update(handoff_ref=engine.state.decision_handoff_ref, notice=None)
        promoter = response(Node.PROMOTER_RESULT_REVIEW, "TASK_ACCEPTED", evidence=PASS_EVIDENCE)
        scene.adapter.script[:0] = [(Node.DECISION_MEDIATION, decision), (Node.PROMOTER_RESULT_REVIEW, promoter)]
        engine.step()
        self.assertEqual(engine.state.current_node, Node.PROMOTER_RESULT_REVIEW)
        engine.step()
        self.assertEqual(engine.state.current_node, Node.COMMIT_AUTHORIZATION)
        self.assertEqual(engine.state.acceptance_ref, accepted)
        scene.advance(Node.TASK_COMPLETE)
        self.assertEqual(int(scene.git_facts()["count"]), int(before["count"]) + 1)
        self.assertEqual(scene.checkpoint()["origin"], "HOST_COMMIT_RECEIPT")
        engine.step()
        self.assertEqual(engine.state.current_node, Node.TASK_SELECTION)

    def test_unconfirmed_stage_effect_has_read_only_decision_and_no_replay(self):
        scene = NoChangeScene(self.root, native=True, mixed=True)
        scene.advance(Node.EXECUTOR_LOCAL_COMMIT)
        engine = scene.engine
        before = scene.git_facts()
        error = LoomModeError(ErrorCategory.TOOL_EXECUTION_ERROR, "injected uncertain stage result")
        with patch.object(scene.runtime().git, "stage", side_effect=error) as stage:
            engine.step()
            self.assertEqual(stage.call_count, 1)
        self.assertEqual(engine.state.current_node, Node.DECISION_MEDIATION)
        finding = scene.artifacts.read_json(engine.state.decision_handoff_ref)
        self.assertEqual(finding["category"], "TRUE_UNRESOLVED_BLOCKER")
        self.assertEqual(scene.projection().capture().view["issues"], [])
        self.assertEqual(scene.artifacts.read_json(finding["original_result_ref"])["effects"], "UNCONFIRMED")
        decision = mediation("SAFE_STOP")
        decision["mediation"]["handoff_ref"] = engine.state.decision_handoff_ref
        scene.adapter.script.insert(0, (Node.DECISION_MEDIATION, decision))
        engine.step()
        self.assertEqual(engine.state.current_node, Node.HUMAN_BLOCK)
        self.assertEqual(scene.git_facts(), before)
        self.assertFalse(engine.state.task_checkpoint_refs)
        with self.assertRaisesRegex(WorkflowError, "cannot clear unconfirmed checkpoint effects"):
            engine.owner_event("RESOLVE_HUMAN_BLOCK", direction="Try again", evidence_refs=["owner"])

    def test_executor_followup_direction_waits_for_saved_report_review(self):
        scene = NoChangeScene(self.root, native=True, mixed=True)
        scene.advance(Node.EXECUTOR_IMPLEMENT)
        engine = scene.engine
        _, report = scene.adapter.script[0]
        report["escalation"] = {
            "category": "PLAN_ADJUSTMENT", "origin_role": "Executor",
            "origin_activity": Node.EXECUTOR_IMPLEMENT.value, "stage_id": engine.state.stage_id,
            "task_id": engine.state.task_id, "evidence_refs": [engine.state.formal_constraint_ref],
            "reason": "Organize the remaining work after review of this validated result.",
            "requested_treatment": "FOLLOWUP_DECOMPOSITION",
        }
        engine.step()
        saved_report = engine.state.latest_execution_report_ref
        self.assertIsNotNone(saved_report)
        self.assertEqual(engine.state.current_node, Node.DECISION_MEDIATION)
        decision = mediation("FOLLOWUP_DECOMPOSITION", handoff="Review and checkpoint, then select follow-up.")
        decision["mediation"].update(handoff_ref=engine.state.decision_handoff_ref, notice=None)
        scene.adapter.script.insert(0, (Node.DECISION_MEDIATION, decision))
        engine.step()
        self.assertEqual(engine.state.current_node, Node.PROMOTER_RESULT_REVIEW)
        self.assertEqual(engine.state.latest_execution_report_ref, saved_report)
        self.assertIsNone(engine.state.acceptance_ref)
        direction = engine.state.mediation_result_ref
        scene.advance(Node.TASK_COMPLETE)
        engine.step()
        self.assertEqual(engine.state.current_node, Node.TASK_SELECTION)
        self.assertEqual(engine._pending_task_direction(engine.state), direction)

    def knowledge_scene(self):
        scene = NoChangeScene(self.root, native=True, mixed=True)
        scene.advance(Node.STAGE_KNOWLEDGE)
        return scene

    def knowledge_reply(self, scene):
        from tests.workflow_support import fill_governance_result
        return fill_governance_result(Node.STAGE_KNOWLEDGE,
            response(Node.STAGE_KNOWLEDGE, 'KNOWLEDGE_READY', evidence=PASS_EVIDENCE),
            scene.engine.state.as_dict())

    def test_knowledge_io_obstruction_returns_to_exact_node_with_original_obligations(self):
        scene = self.knowledge_scene()
        engine = scene.engine
        before = engine.state
        checkpoints = dict(before.task_checkpoint_refs)
        git = scene.git_facts()
        original_read = engine._knowledge_read
        failed = False

        def unavailable_once(reference):
            nonlocal failed
            if not failed:
                failed = True
                path = Path(reference.split('#sha256=')[0])
                data = path.read_bytes()
                path.unlink()
                try:
                    return original_read(reference)
                finally:
                    path.write_bytes(data)
            return original_read(reference)

        with patch.object(engine, '_knowledge_read', side_effect=unavailable_once):
            engine.step()
        self.assertEqual(engine.state.current_node, Node.DECISION_MEDIATION)
        finding = scene.artifacts.read_json(engine.state.decision_handoff_ref)
        receipt = scene.artifacts.read_json(finding['original_result_ref'])
        self.assertEqual(receipt['operation'], 'KNOWLEDGE_EVIDENCE_READ')
        self.assertEqual(receipt['effects'], 'NOT_APPLIED')
        self.assertEqual(finding['resume_node'], Node.STAGE_KNOWLEDGE)
        self.assertEqual(receipt['checkpoint_refs'], checkpoints)
        self.assertEqual(receipt['stage_acceptance_ref'], before.stage_acceptance_ref)
        decision = mediation('RETAIN_INTERNAL', handoff='Resume the original Knowledge after the evidence read succeeds.')
        decision['mediation'].update(handoff_ref=engine.state.decision_handoff_ref, notice=None)
        import copy
        changed = copy.deepcopy(engine.state)
        changed.stage_plan_ref = 'changed-plan'
        with self.assertRaisesRegex(WorkflowError, 'provenance or obligations changed'):
            engine._mediate(changed, decision)
        from loommode.workflow.errors import HostOperationBlocked, OutputProblem
        with patch.object(engine, '_knowledge_read', side_effect=HostOperationBlocked(
                'KNOWLEDGE_EVIDENCE_READ', 'still unavailable', 'NOT_APPLIED')):
            with self.assertRaisesRegex(OutputProblem, 'still unavailable'):
                engine._check_handoff(Node.DECISION_MEDIATION, decision, engine.state)
        scene.adapter.script[:0] = [
            (Node.DECISION_MEDIATION, decision),
            (Node.STAGE_KNOWLEDGE, response(Node.STAGE_KNOWLEDGE, 'KNOWLEDGE_READY', evidence=PASS_EVIDENCE))]
        engine.step()
        self.assertEqual(engine.state.current_node, Node.STAGE_KNOWLEDGE)
        engine.step()
        self.assertEqual(engine.state.current_node, Node.STAGE_CLOSE_SYNC)
        self.assertEqual(engine.state.acceptance_ref, before.acceptance_ref)
        self.assertEqual(engine.state.latest_execution_report_ref, before.latest_execution_report_ref)
        self.assertEqual(engine.state.task_checkpoint_refs, checkpoints)
        self.assertEqual(scene.git_facts(), git)

    def test_persistently_missing_knowledge_source_still_reaches_read_only_decision(self):
        import json
        scene = self.knowledge_scene()
        engine = scene.engine
        reference = engine.state.stage_plan_ref
        path = Path(reference.split('#sha256=')[0])
        data = path.read_bytes()
        original = engine._knowledge_read
        removed = False

        def unavailable(source):
            nonlocal removed
            if not removed:
                path.unlink()
                removed = True
            return original(source)

        try:
            with patch.object(engine, '_knowledge_read', side_effect=unavailable):
                engine.step()
            self.assertEqual(engine.state.current_node, Node.DECISION_MEDIATION)
            materials = engine._materials(engine.state, Node.DECISION_MEDIATION)
            self.assertNotIn(reference, materials)
            self.assertEqual(json.loads(materials['HOST_UNAVAILABLE_KNOWLEDGE_SOURCE'])['reference'], reference)
            stop = mediation('SAFE_STOP')
            stop['mediation']['handoff_ref'] = engine.state.decision_handoff_ref
            scene.adapter.script.insert(0, (Node.DECISION_MEDIATION, stop))
            engine.step()
            self.assertEqual(engine.state.current_node, Node.HUMAN_BLOCK)
        finally:
            path.write_bytes(data)

    def test_knowledge_unknown_effects_cannot_resume(self):
        from loommode.workflow.errors import HostOperationBlocked
        scene = self.knowledge_scene()
        engine = scene.engine
        failure = HostOperationBlocked('KNOWLEDGE_EVIDENCE_READ', 'unknown', 'UNCONFIRMED',
            facts={'reference': engine.state.stage_plan_ref})
        with patch.object(engine, '_knowledge_read', side_effect=failure):
            engine.step()
        finding = scene.artifacts.read_json(engine.state.decision_handoff_ref)
        self.assertEqual(finding['category'], 'TRUE_UNRESOLVED_BLOCKER')
        decision = mediation('RETAIN_INTERNAL', handoff='Attempt unsafe continuation')
        decision['mediation'].update(handoff_ref=engine.state.decision_handoff_ref, notice=None)
        with self.assertRaisesRegex(WorkflowError, 'protected finding'):
            engine._mediate(engine.state, decision)
        stop = mediation('SAFE_STOP')
        stop['mediation']['handoff_ref'] = engine.state.decision_handoff_ref
        scene.adapter.script.insert(0, (Node.DECISION_MEDIATION, stop))
        engine.step()
        self.assertEqual(engine.state.current_node, Node.HUMAN_BLOCK)

    def test_knowledge_short_assessment_and_empty_residuals_reach_real_close_sync(self):
        scene = self.knowledge_scene()
        reply = self.knowledge_reply(scene)
        reply['knowledge'].update(approved_plan_summary='Plan met.', outcomes='Passed.',
            acceptance_distinctions='Owner: no.', residuals=[])
        for row in reply['knowledge']['chain']:
            row.update(reason='Verify.', outcome='Passed.', repairs_followups='None.')
        scene.adapter.script[0] = (Node.STAGE_KNOWLEDGE, reply)
        scene.engine.step()
        self.assertEqual(scene.engine.state.current_node, Node.STAGE_CLOSE_SYNC)
        text = scene.artifacts.read(scene.engine.state.stage_knowledge_ref)
        self.assertIn('No residuals declared in this assessment.', text)
        self.assertIn('Owner: no.', text)

    def test_knowledge_integrity_guards_remain_distinct_from_short_text(self):
        import copy
        from loommode.workflow.errors import OutputProblem
        scene = self.knowledge_scene()
        engine = scene.engine
        valid = self.knowledge_reply(scene)
        cases = []
        for field in ('goal', 'plan_ref', 'acceptance_ref'):
            bad = copy.deepcopy(valid)
            bad['knowledge'][field] = 'wrong'
            cases.append(bad)
        bad = copy.deepcopy(valid)
        bad['knowledge']['chain'] *= 2
        cases.append(bad)
        bad = copy.deepcopy(valid)
        bad['knowledge']['chain'][0]['checkpoint_ref'] = 'wrong'
        cases.append(bad)
        bad = copy.deepcopy(valid)
        bad['knowledge']['evidence_refs'].append('unregistered')
        cases.append(bad)
        bad = copy.deepcopy(valid)
        bad['evidence']['goals_met'] = False
        cases.append(bad)
        for bad in cases:
            with self.subTest(bad=bad['knowledge']):
                with self.assertRaises(OutputProblem):
                    engine._check_handoff(Node.STAGE_KNOWLEDGE, bad, engine.state)
        engine.state.stage_issues = {'issue': {'revision': 1, 'status': 'OPEN'}}
        engine.state.issue_triage = [{'issue_id': 'issue', 'revision': 1,
            'disposition': 'MUST_FIX_BEFORE_STAGE_CLOSE', 'reason': 'Unresolved fixture defect'}]
        with self.assertRaisesRegex(WorkflowError, 'unresolved must-fix'):
            engine._check_handoff(Node.STAGE_KNOWLEDGE, valid, engine.state)
        path = Path(engine.state.stage_plan_ref.split('#sha256=')[0])
        original = path.read_bytes()
        try:
            path.write_bytes(original + b'changed digest')
            from loommode.workflow.errors import HostOperationBlocked
            with self.assertRaises(WorkflowError) as caught:
                engine._knowledge_read(engine.state.stage_plan_ref)
            self.assertNotIsInstance(caught.exception, HostOperationBlocked)
        finally:
            path.write_bytes(original)

    def test_normal_delegation_consumes_durably_beyond_former_business_defaults(self):
        scene = NoChangeScene(self.root, native=True)
        scene.advance(Node.PROMOTER_RESULT_REVIEW)
        engine = scene.engine
        state = engine.state
        for kind in ('repair', 'treatment', 'decision_flow'):
            self.assertIsNone(engine._allowance_totals(state)['capacity'][kind])
            for ordinal in range(1, 5):
                self.assertTrue(engine._allowance_available(state, kind))
                ref = engine._consume_allowance(state, kind, {'directive': 'bounded fixture work'})
                self.assertEqual(scene.artifacts.read_json(ref)['ordinal'], ordinal)
            self.assertEqual(engine._allowance_totals(state)[kind], 4)
        # Unbounded business counts never permit unchanged-Final implementation replay.
        with self.assertRaisesRegex(WorkflowError, 'requires an actual Task repair'):
            engine._consume_allowance(state, 'implementation',
                {'intent_ref': state.formal_task_intent_ref, 'final_ref': state.formal_constraint_ref})

    def test_normal_decision_rereview_has_no_default_count_stop(self):
        scene = NoChangeScene(self.root, native=True)
        scene.advance(Node.PROMOTER_RESULT_REVIEW)
        engine = scene.engine
        state = engine.state
        state.decision_re_review_used = True
        reply = response(Node.PROMOTER_DECISION_ACCEPTANCE, 'REQUEST_DECISION_RE_REVIEW')
        self.assertEqual(engine._guard_route(state, Node.PROMOTER_DECISION_ACCEPTANCE, reply),
                         Node.DECISION_RE_REVIEW)
        with patch.object(engine, '_managed_selected', return_value=True):
            self.assertEqual(engine._guard_route(state, Node.PROMOTER_DECISION_ACCEPTANCE, reply),
                             Node.DECISION_MEDIATION)

    def test_managed_and_frozen_delegation_keep_finite_capacity(self):
        scene = NoChangeScene(self.root, native=True)
        scene.advance(Node.PROMOTER_RESULT_REVIEW)
        engine = scene.engine
        for managed, workflow in ((True, 'NORMAL'), (False, 'FAST')):
            with self.subTest(managed=managed, workflow=workflow):
                engine.state.workflow_path = workflow
                with patch.object(engine, '_managed_selected', return_value=managed):
                    totals = engine._allowance_totals(engine.state)
                    self.assertEqual(totals['capacity'], {
                        'implementation': 3, 'repair': 1, 'treatment': 1, 'decision_flow': 1})
        totals = {'repair': 1, 'capacity': {'repair': 1}}
        with patch.object(engine, '_allowance_totals', return_value=totals), \
             patch.object(engine, '_new_repair_basis', return_value=None):
            self.assertFalse(engine._allowance_available(engine.state, 'repair'))

    def test_watch_does_not_guess_individual_role_during_multi_role_consolidation(self):
        facts = {"node": "ROLE_MEMORY_CONSOLIDATION", "managed_run": {
            "phase": "RUNNING", "run_id": "fixture", "update_cursor": 4, "runtime_alive": True,
            "in_flight": {"worker_alive": True}}}
        self.assertIn("ROLE_MEMORY_CONSOLIDATION role=- worker=alive host=alive", _watch_text({"facts": facts}))
        facts["node"] = "DECISION_MEDIATION"
        self.assertIn("DECISION_MEDIATION role=Decision", _watch_text({"facts": facts}))
