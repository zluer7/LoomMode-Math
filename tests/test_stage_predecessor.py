"""Same-Host Stage handoff using real records and scripted role decisions."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import patch

from loommode.host.decision import DecisionEntry
from loommode.host.driver import DecisionHost
from loommode.host.requests import DelegationRequest
from loommode.host.supervisor import SupervisorHost
from loommode.roles.contracts import result_schema, validate
from loommode.roles.runtime import RoleRuntime
from loommode.tools.public_research import READ_TOOL
from loommode.tools.runtime import BoundedToolRuntime, ToolProfile
from loommode.workflow.artifacts import ArtifactStore
from loommode.workflow.engine import WorkflowEngine
from loommode.workflow.errors import WorkflowError
from loommode.workflow.executor import ExecutorRuntime
from loommode.workflow.governance import ScopeGrant
from loommode.workflow.state import StateStore, WorkflowState
from loommode.workflow.transitions import Node
from tests.test_caller_verification import supplied
from tests.test_no_dev_change import NoChangeScene
from tests.workflow_support import mediation, response


class StagePredecessorTests(unittest.TestCase):
    def test_normal_arbitration_fallback_uses_the_current_task_identity(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        scene = NoChangeScene(directory)
        scene.advance(Node.CONSTRAINT_FINALIZE)
        state = scene.engine.state
        result = response(Node.CONSTRAINT_FINALIZE, 'REQUEST_PROMOTER_ARBITRATION')
        self.assertIsNone(result['blocker_id'])

        changed = scene.engine._blocker(state, result)
        self.assertEqual(state.active_blocker_id, state.task_id)
        self.assertIs(scene.engine._blocker(state, result), changed)
        with self.assertRaisesRegex(WorkflowError, 'cannot be renamed'):
            scene.engine._blocker(state, {**result, 'blocker_id': 'unauthorized-reset'})

    def test_normal_implementation_uses_one_formal_repair_after_three_family_dispatches(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        scene = NoChangeScene(directory, native=True)
        scene.advance(Node.PROMOTER_RESULT_REVIEW)
        engine = scene.engine
        state = engine.state
        source = {'intent_ref': state.formal_task_intent_ref, 'final_ref': state.formal_constraint_ref}
        totals = engine._allowance_totals(state)
        self.assertEqual(totals['implementation'], 1)
        self.assertIsNone(totals['capacity']['implementation'])
        with self.assertRaisesRegex(WorkflowError, 'requires an actual Task repair'):
            engine._consume_allowance(state, 'implementation', source)

        repair = response(Node.PROMOTER_RESULT_REVIEW, 'TASK_REPAIR', handoff='Check the remaining fixed case.')
        engine._consume_allowance(state, 'repair', repair)
        repair_ref = engine._save_artifact(state, 'DECISION', json.dumps(repair))
        state.last_result = {'action': 'TASK_REPAIR', 'result_ref': repair_ref}
        cumulative = {**engine._allowance_totals(state), 'implementation': 3}
        with patch.object(engine, '_allowance_totals', return_value=cumulative):
            received = engine._consume_allowance(state, 'implementation', source)
            self.assertEqual(scene.artifacts.read_json(received)['ordinal'], 4)
            self.assertEqual(scene.artifacts.read_json(received)['source']['repair_ref'], repair_ref)
            with self.assertRaisesRegex(WorkflowError, 'one unused Host-recorded decision'):
                engine._consume_allowance(state, 'implementation', source)

    def test_final_decision_uses_verified_scope_without_resending_delegation_history(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        scene = NoChangeScene(directory)
        history = {f'receipt-{i}': 'cumulative trace ' * i for i in range(1, 400)}
        facts = {'scope': 'MAJOR_PHASE', 'continuing': True, 'steps': 399,
                 'persistence': {'verification': 'VERIFIED', 'references': list(history), 'error': None}}
        scene.engine.host_continuation_facts = lambda: (facts, history)

        def closeout_materials():
            return scene.engine._materials(scene.engine.state, Node.OWNER_SUMMARY)

        materials = closeout_materials()
        self.assertTrue(set(materials).isdisjoint(history))
        self.assertEqual(json.loads(materials['HOST_CONTINUATION_FACTS']), {
            'scope': 'MAJOR_PHASE', 'continuing': True, 'steps': 399,
            'persistence': {'verification': 'VERIFIED', 'latest_ref': 'receipt-399', 'receipt_count': 399},
        })
        self.assertEqual(facts['persistence']['references'], list(history))
        facts['persistence']['verification'] = 'UNVERIFIED'
        with self.assertRaisesRegex(WorkflowError, 'continuation evidence is unverified'):
            closeout_materials()

    def test_independent_stage_acceptance_inherits_only_configured_public_source_permission(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        scene = NoChangeScene(directory, native=True)
        original_policy = scene.executor.stage_policy
        scene.executor.stage_policy = replace(original_policy, public_math_research=True)
        node = Node.STAGE_ACCEPTANCE
        original = scene.adapter.run_turn
        available_by_node = {}

        def run_turn(**arguments):
            activity = arguments['prompt'].split('\nACTIVITY: ')[1].split('\n', 1)[0]
            runtime = scene.adapter.runtimes[arguments['thread_id']]
            available_by_node[activity] = {tool['name'] for tool in runtime.dynamic_tools()}
            return original(**arguments)

        scene.adapter.run_turn = run_turn
        scene.advance(Node.STAGE_SETTLEMENT)
        self.assertNotIn(READ_TOOL, available_by_node[Node.STAGE_REVIEW.value])
        self.assertIn(READ_TOOL, available_by_node[node.value])
        self.assertNotIn('loommode_replace_file', available_by_node[node.value])
        stage_outputs = [scene.artifacts.read_json(ref) for ref in scene.engine.state.artifact_refs['ROLE_OUTPUT']]
        self.assertTrue(any(item['activity'] == node.value and item['result']['action'] == 'REVIEW_READY'
                            for item in stage_outputs))
        scene.executor.stage_policy = original_policy
        state = scene.engine.state.as_dict()
        policy, *_ = scene.executor.preflight(node, state, scene.engine._materials(scene.engine.state, node))
        self.assertFalse(policy.public_math_research)

    def test_independent_task_review_uses_only_its_configured_public_source_permission(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        scene = NoChangeScene(directory, native=True)
        scene.advance(Node.EXECUTOR_IMPLEMENT)
        state = scene.engine.state
        task = state.task_id
        node = Node.INDEPENDENT_REVIEW
        executor = scene.executor
        executor.stage_policy = replace(executor.stage_policy, public_math_research=True)
        original = executor._task_policy(task)
        for permitted in (False, True):
            with self.subTest(permitted=permitted):
                executor.task_policies[task] = replace(original, public_math_research=permitted)
                policy, *_ = executor.preflight(node, state.as_dict(), {})
                self.assertEqual(policy.public_math_research, permitted)
                self.assertEqual(policy.profile, ToolProfile.READ_ONLY_REVIEW)
                self.assertEqual(policy.writable_paths, original.writable_paths)
                self.assertEqual(policy.stageable_paths, original.stageable_paths)
                self.assertEqual(policy.test_specs, original.test_specs)
                self.assertIsNone(policy.normal_supply_authority_ref)
                self.assertIsNone(policy.verification_checkpoint)
                runtime = BoundedToolRuntime(policy)
                for tool in ('loommode_replace_file', 'loommode_git_stage', 'loommode_git_commit'):
                    reply = runtime.handle_call({'tool': tool, 'arguments': {}})
                    self.assertFalse(reply['success'])
                    self.assertIn('denied by', reply['output']['error']['message'])

    def test_fresh_review_role_mismatch_is_a_correctable_handoff_error(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        scene = NoChangeScene(directory, native=True)
        scene.advance(Node.EXECUTOR_IMPLEMENT)
        state = scene.engine.state
        node = Node.INDEPENDENT_REVIEW
        result = response(node, 'HUMAN_REQUIRED', artifacts=[], escalation={
            'origin_role':'Discussant', 'origin_activity':node.value, 'stage_id':state.stage_id,
            'task_id':state.task_id, 'category':'INTERNAL_FINDING', 'reason':'An actual review finding',
            'evidence_refs':['owner'], 'requested_treatment':'SAFE_STOP',
        })
        from loommode.workflow.errors import OutputProblem
        with self.assertRaisesRegex(OutputProblem, 'actual role, activity, Stage and Task'):
            scene.engine._check_handoff(node, result, state)
        result['escalation']['origin_role'] = 'Executor'
        self.assertEqual(scene.engine._check_handoff(node, result, state), result)

    def test_task_selection_schema_distinguishes_current_stage_readiness_from_scope_completion(self):
        node = Node.TASK_SELECTION
        close = response(node, 'SCOPE_COMPLETE', completion={
            'scope': 'EXPLICIT_BOUNDED_SCOPE', 'scope_id': 'fixture-bounded',
            'accepted_task_ids': ['FX-A1-A0'], 'checkpoint_refs': ['saved-checkpoint'],
            'residuals': ['A remaining question for a later Stage'],
            'remaining_stage_work': ['Independent Stage Acceptance'], 'reason': 'Canonical Task was checkpointed'})
        for scope in ('STAGE', 'MAJOR_PHASE'):
            with self.subTest(scope=scope):
                schema = result_schema(node, {'active_grant': {'scope': scope}})
                with self.assertRaisesRegex(WorkflowError, 'result.action: unknown enum'):
                    validate(close, schema)
                validate(response(node, 'STAGE_READY'), schema)
        for scope in ('SERIES', 'EXPLICIT_BOUNDED_SCOPE'):
            with self.subTest(scope=scope):
                schema = result_schema(node, {'active_grant': {'scope': scope}})
                validate({**close, 'completion': {**close['completion'], 'scope': scope}}, schema)
        series = result_schema(node, {'active_grant': {'scope': 'SERIES'}})
        with self.assertRaisesRegex(WorkflowError, 'result.action: unknown enum'):
            validate(response(node, 'STAGE_READY'), series)

    def test_bounded_completion_accepts_empty_assessments_with_exact_checkpoint(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        scene = NoChangeScene(directory, native=True)
        scene.advance(Node.COMMIT_AUTHORIZATION)
        scene.advance(Node.TASK_SELECTION)
        engine = scene.engine
        state = engine.state
        task = state.task_id
        engine.authority['owner-bounded'] = json.dumps({
            'origin': 'OWNER_SCOPE_GRANT', 'scope': 'EXPLICIT_BOUNDED_SCOPE', 'scope_id': 'FX-bounded',
            'project': state.project, 'workspace': str(scene.repo), 'major_phase': 'FX-A',
            'stage_ids': [state.stage_id], 'series_ids': [], 'task_ids': [task], 'relationships': {},
        })
        engine.scope_grants['owner-bounded'] = ScopeGrant.from_authority('owner-bounded', engine.authority['owner-bounded'])
        engine.select_grant('EXPLICIT_BOUNDED_SCOPE', reference='owner-bounded', scope_id='FX-bounded')
        close = response(Node.TASK_SELECTION, 'SCOPE_COMPLETE', completion={
            'scope': 'EXPLICIT_BOUNDED_SCOPE', 'scope_id': 'FX-bounded', 'accepted_task_ids': [task],
            'checkpoint_refs': ['wrong-reference'], 'residuals': [], 'remaining_stage_work': [],
            'reason': 'The sole delegated Task was verified and checkpointed',
        })
        with self.assertRaisesRegex(WorkflowError, 'lacks actual accepted checkpoint chain'):
            engine._guard_route(state, Node.TASK_SELECTION, close)
        close['completion']['checkpoint_refs'] = [state.task_checkpoint_refs[task]]
        self.assertEqual(engine._guard_route(state, Node.TASK_SELECTION, close), Node.COMPLETED)
        self.assertEqual(state.scope_completion, close['completion'])

    def test_ordinary_pause_drains_worker_and_resumes_same_automatic_delegation(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        scene = NoChangeScene(directory, native=True)
        entry = DecisionEntry(scene.projection(), scene.engine.roles)
        decision = DecisionHost(entry, scene.engine, allow_progress=True, allow_owner_events=True)
        supervisor = SupervisorHost(decision)
        entered, finish = Event(), Event()
        original = scene.adapter.run_turn

        def run_turn(**kwargs):
            if '\nACTIVITY: STAGE_REVIEW\n' in kwargs['prompt']:
                entered.set()
                if not finish.wait(20):
                    raise AssertionError('test did not release its synthetic Stage reviewer')
            return original(**kwargs)

        scene.adapter.run_turn = run_turn
        self.addCleanup(supervisor.close)
        self.addCleanup(finish.set)
        supervisor.start(DelegationRequest.from_snapshot(entry.query(), 'current_stage'), automatic=True)
        self.assertTrue(entered.wait(10))
        start = supervisor.pause()
        self.assertEqual(start['status'], 'PAUSE_PENDING')
        self.assertEqual(start['facts']['managed_run']['operator_pause'], 'PENDING_JOIN')
        lease = scene.engine._workspace_writer_lease
        finish.set()
        paused = supervisor.wait_for_idle(15)
        facts = paused['facts']['managed_run']
        self.assertEqual((facts['operator_pause'], facts['phase']), ('JOINED', 'PAUSED'))
        self.assertEqual(paused['facts']['node'], 'STAGE_PLANNING')
        self.assertTrue(facts['last_operation']['worker_joined'])
        with self.assertRaisesRegex(WorkflowError, 'paused'):
            supervisor.submit(supervisor.event())
        resume = supervisor.resume()
        self.assertIsNone(resume['facts']['managed_run']['operator_pause'])
        self.assertIs(scene.engine._workspace_writer_lease, lease)
        self.assertTrue(lease.held)
        end_time = time.monotonic() + 30
        while time.monotonic() < end_time and not scene.engine.state.stage_plan_ref:
            cursor = supervisor.status()['facts']['managed_run']['update_cursor']
            supervisor.wait_for_update(cursor, timeout=1)
        self.assertTrue(scene.engine.state.stage_plan_ref)
        self.assertEqual(supervisor.run_id, facts['run_id'])
        self.assertEqual(sum('\nACTIVITY: STAGE_REVIEW\n' in row['prompt'] for row in scene.adapter.prompts), 1)

    def test_internal_direction_uses_normal_task_and_returns_checkpoint_to_decision(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        scene = NoChangeScene(directory, native=True)
        engine = scene.engine
        engine.soft_window_policy = None
        index = next(i for i, row in enumerate(scene.adapter.script) if row[0] == Node.TASK_SELECTION)
        original_selection = scene.adapter.script[index][1]
        signal = response(Node.TASK_SELECTION, 'HUMAN_REQUIRED', artifacts=[], escalation={
            'origin_role': 'Promoter', 'origin_activity': 'TASK_SELECTION', 'stage_id': 'FX-A1',
            'task_id': None, 'category': 'INTERNAL_FINDING', 'reason': 'Compute independent arithmetic evidence.',
            'evidence_refs': ['owner'], 'requested_treatment': 'RETAIN_INTERNAL',
        })
        direction = mediation('FOLLOWUP_DECOMPOSITION', handoff='Organize a normal Task to obtain the evidence.')
        direction['mediation']['notice'] = None
        scene.adapter.script[index:index] = [(Node.TASK_SELECTION, signal), (Node.DECISION_MEDIATION, direction)]
        complete = next(i for i, row in enumerate(scene.adapter.script) if i > index + 2 and row[0] == Node.TASK_SELECTION)
        decision = mediation('RETAIN_INTERNAL', handoff='Use the independently verified result and continue.')
        decision['mediation']['notice'] = None
        scene.adapter.script.insert(complete, (Node.DECISION_MEDIATION, decision))
        original = scene.adapter.run_turn

        def run_turn(**kwargs):
            if scene.adapter.script and scene.adapter.script[0][1] is original_selection:
                original_selection['intent']['authority_refs'].append(engine.state.mediation_result_ref)
            return original(**kwargs)

        scene.adapter.run_turn = run_turn
        scene.advance(Node.TASK_COMPLETE)
        # Exercise the same callback when a prior Decision acted on an Executor
        # finding, as in the real F5X incomplete-task continuation.
        trigger_ref = engine.state.decision_handoff_ref
        read_json = scene.artifacts.read_json
        executor_finding = {**read_json(trigger_ref), 'origin_role': 'Executor',
                            'origin_activity': 'EXECUTOR_IMPLEMENT', 'resume_node': 'EXECUTOR_IMPLEMENT'}

        def read_trigger(ref):
            return executor_finding if ref == trigger_ref else read_json(ref)

        with patch.object(scene.artifacts, 'read_json', side_effect=read_trigger):
            scene.advance(Node.DECISION_MEDIATION)
        scene.advance(Node.COMPLETED)
        handoffs = [scene.artifacts.read_json(ref) for ref in engine.state.artifact_refs['DECISION_HANDOFF']]
        self.assertEqual(handoffs[-1]['origin_role'], 'Promoter')
        self.assertEqual(handoffs[-1]['origin_activity'], 'TASK_SELECTION')
        self.assertEqual(handoffs[-1]['origin_activity'], handoffs[-1]['resume_node'])
        self.assertIn(trigger_ref, handoffs[-1]['evidence_refs'])
        self.assertFalse(handoffs[-1]['permissions_expanded'])
        checkpoint = engine.state.task_checkpoint_refs[engine.state.task_id]
        self.assertEqual(len(handoffs), 2)
        self.assertIn(checkpoint, handoffs[-1]['evidence_refs'])
        self.assertIn(engine.state.latest_execution_report_ref, handoffs[-1]['evidence_refs'])
        self.assertEqual(engine.state.soft_window_events, [])
        self.assertFalse(engine.state.owner_accepted)
        self.assertTrue(engine.state.stage_closed)

    def test_original_closeout_and_knowledge_reach_successor_planning(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        scene = NoChangeScene(directory, native=True)
        predecessor = scene.engine
        broader = json.dumps({'origin': 'OWNER_SCOPE_GRANT', 'scope': 'MAJOR_PHASE', 'scope_id': 'FX-A',
                             'project': 'FX', 'workspace': str(scene.repo), 'major_phase': 'FX-A',
                             'stage_ids': ['FX-A1', 'FX-A2'], 'series_ids': [], 'task_ids': [], 'relationships': {}})
        grant = ScopeGrant.from_authority('phase', broader)
        predecessor.scope_grants['phase'] = grant
        predecessor.authority['phase'] = broader
        start = DecisionEntry(scene.projection(), predecessor.roles)
        decision = DecisionHost(start, predecessor, allow_progress=True, allow_owner_events=True)
        supervisor = SupervisorHost(decision)
        self.addCleanup(supervisor.close)

        original_roles = predecessor.roles
        roles = RoleRuntime(scene.adapter, original_roles.role_files, original_roles.policy,
                            original_roles.profiles, 'FX-A2')
        executor = ExecutorRuntime(scene.adapter, predecessor.executor.stage_policy, {}, original_roles.profiles)
        store = StateStore(directory / 'DevEnv', 'FX', 'FX-A2')
        successor = WorkflowEngine(WorkflowState('FX', 'FX-A2'), store,
                                   ArtifactStore(scene.artifacts.root, 'FX', 'FX-A2'), roles, executor,
                                   {'owner': 'Explicit fixture successor authorization', 'phase': broader},
                                   stage_authorization_ref='owner', local_commit_authorized=True,
                                   scope_grant_refs=('phase',))
        supervisor.register_stage_candidate(successor)
        scene.adapter.script.extend([
            (Node.STAGE_REVIEW, response(Node.STAGE_REVIEW, 'REVIEW_READY')),
            (Node.STAGE_PLANNING, response(Node.STAGE_PLANNING, 'PLAN_READY')),
            (Node.STAGE_PLAN_DECISION, response(Node.STAGE_PLAN_DECISION, 'OWNER_REQUIRED')),
        ])
        request = DelegationRequest.from_snapshot(start.query(), 'major_phase', scope_id=grant.scope_id,
                                                   authority_ref=grant.authority_ref,
                                                   authority_sha256=grant.authority_sha256)
        supervisor.start(request, automatic=True)
        end_time = time.monotonic() + 60
        while time.monotonic() < end_time:
            actual = supervisor.status()['facts']['managed_run']
            if actual['failure']:
                view = start.query().view
                self.fail(f"{view['stage_id']} / {view['node']}: {actual['failure']}; {view['issues']}")
            if predecessor.state.stage_id == 'FX-A2' and predecessor.state.stage_plan_ref:
                break
            supervisor.wait_for_update(actual['update_cursor'], timeout=2)
        else:
            self.fail(f'Successor did not plan: {predecessor.state.current_node}')

        state = store.read_checkpoint()
        ref = state.artifact_refs['HOST_PREDECESSOR_STAGE_INPUT'][0]
        handoff = predecessor.artifacts.read_json(ref)
        plans = [entry['prompt'] for entry in scene.adapter.prompts
                 if '\nACTIVITY: STAGE_PLANNING\n' in entry['prompt']]
        self.assertEqual(len(plans), 2)
        materials = supplied(plans[-1])
        self.assertEqual((handoff['source_stage'], handoff['target_stage']), ('FX-A1', 'FX-A2'))
        self.assertEqual(handoff['authority_sha256'], grant.authority_sha256)
        self.assertEqual(materials[ref], predecessor.artifacts.read(ref))
        for evidence in ('closeout_ref', 'knowledge_ref', 'record_ref'):
            original = handoff[evidence]
            self.assertEqual(materials[original], scene.artifacts.read(original))
        source_record = scene.artifacts.read_json(handoff['record_ref'])
        self.assertTrue(handoff['task_evidence'])
        for task, row in handoff['task_evidence'].items():
            self.assertEqual(row['checkpoint_ref'], source_record['checkpoints'][task])
            for original in row.values():
                self.assertEqual(materials[original], scene.artifacts.read(original))
                self.assertEqual(predecessor._materials(state, Node.TASK_SELECTION)[original], materials[original])
        from loommode.workflow.transitions import Role
        finding = {'origin_role':Role.PROMOTER.value, 'origin_activity':Node.STAGE_PLANNING.value,
                   'stage_id':state.stage_id, 'task_id':None, 'category':'UPSTREAM_AUTHORITY_OR_CONTRACT',
                   'reason':'Check a real supplied predecessor reference.', 'evidence_refs':[handoff['record_ref']],
                   'requested_treatment':'SAFE_STOP'}
        output = response(Node.STAGE_PLANNING, 'HUMAN_REQUIRED', artifacts=[], escalation=finding)
        predecessor._check_handoff(Node.STAGE_PLANNING, output, state)
        checkpoint = next(iter(handoff['task_evidence'].values()))['checkpoint_ref']
        output['escalation']['evidence_refs'] = [checkpoint]
        predecessor._check_handoff(Node.STAGE_PLANNING, output, state)
        output['escalation']['evidence_refs'] = ['unregistered-predecessor-reference']
        with self.assertRaisesRegex(WorkflowError, 'registered formal artifacts'):
            predecessor._check_handoff(Node.STAGE_PLANNING, output, state)

        supervisor.close()
        settlement = predecessor._materials(state, Node.STAGE_SETTLEMENT)
        self.assertEqual(settlement[handoff['record_ref']], scene.artifacts.read(handoff['record_ref']))
        update = {'issue_id':'FX-A1-PROVENANCE-01', 'expected_revision':0, 'origin_ref':'owner',
                  'evidence_refs':[handoff['record_ref']], 'status':'OPEN',
                  'relationship':'Inherits a verified Stage obligation', 'summary':'Retain the audit obligation.'}
        predecessor._apply_issues(state, [update])
        self.assertEqual(state.stage_issues[update['issue_id']]['revision'], 1)
        with self.assertRaisesRegex(WorkflowError, 'verified origin/evidence'):
            predecessor._apply_issues(state, [{**update, 'issue_id':'FX-A1-UNKNOWN-01',
                                               'evidence_refs':['unregistered-predecessor-reference']}])

        path = Path(checkpoint.rsplit('#sha256=', 1)[0])
        original_bytes = path.read_bytes()
        try:
            path.write_bytes(original_bytes + b' ')
            with self.assertRaisesRegex(WorkflowError, 'invalid formal artifact reference') as rejected:
                predecessor._predecessor_materials(state)
            self.assertEqual(str(rejected.exception.__cause__), 'formal artifact digest changed')
        finally:
            path.write_bytes(original_bytes)
