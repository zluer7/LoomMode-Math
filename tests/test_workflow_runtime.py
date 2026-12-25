import json
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from loommode.codex.adapter import AdapterConfig, ThinCodexAdapter
from loommode.codex.app_server import AppServerClient
from loommode.codex.context import ContextPurpose, ContextRegistry, FreshnessState
from loommode.codex.errors import LoomModeError
from loommode.roles.contracts import empty_result, parse_result, result_schema
from loommode.roles.runtime import RoleRuntime, current_verified_profiles
from loommode.tools.filesystem import WorkspaceGuard
from loommode.tools.runtime import BoundedToolRuntime, ToolPhase, ToolPolicy, ToolProfile
from loommode.tools.test_runner import TestSpec
from loommode.workflow.errors import WorkflowError
from loommode.workflow.executor import ExecutorRuntime
from loommode.workflow.state import WorkflowState
from loommode.workflow.transitions import Node, Role
from tests.fake_workflow_adapter import FakeWorkflowAdapter
from tests.support import make_repo, run
from tests.workflow_support import response, PASS_EVIDENCE, intent, make_engine, normal_script


def policy(repo, profile=ToolProfile.BOUNDED_DEVELOPMENT):
    return ToolPolicy(repo, profile, ("calc.py", "test_calc.py"), ("calc.py",), ("calc.py",),
                      (TestSpec("unit", (sys.executable, "-m", "unittest", "-v")),), ("[FX-A1-A0] exact commit",))


class IsolatedHandoffRuntime:
    """No service, registry, files or tool execution; only contract samples."""
    runtime_name = 'isolated_simulation'

    def __init__(self, *, raw=None, status='completed', foreign_context=False):
        self.raw = raw
        self.status = status
        self.foreign_context = foreign_context
        self.requests = []
        self.releases = []

    def execute(self, request, validator):
        from loommode.codex.adapter import AdapterTurnResult
        from loommode.codex.errors import ErrorCategory, ErrorRecord
        from loommode.roles.runtime import RuntimeReply
        self.requests.append(request)
        raw = self.raw if self.raw is not None else json.dumps(
            response(Node.CONSTRAINT_DRAFT, 'DRAFT_READY'))
        error = None
        structured = None
        if self.status == 'completed':
            try:
                structured = validator(raw)
            except Exception:
                error = ErrorRecord(ErrorCategory.STRUCTURED_OUTPUT_ERROR, 'fixture schema failure')
        else:
            error = ErrorRecord(ErrorCategory.TRANSPORT_ERROR, 'fixture unknown effects')
        turn = AdapterTurnResult(error is None,
            'foreign' if self.foreign_context else request.arguments['thread_id'],
            'isolated-turn', self.status, structured, (), (), 0, error, ())
        return RuntimeReply(turn, {})

    def release(self, context_ref, reason):
        receipt = {'context_ref': context_ref, 'reason': reason, 'released': True,
                   'proof': 'ISOLATED_NO_RESOURCES'}
        self.releases.append(receipt)
        return receipt



class IsolatedLifecycleRuntime:
    """Offline transport with the existing real bounded-tool/Registry authority."""
    runtime_name = 'isolated_lifecycle'

    def __init__(self, authority, model='fixture-model'):
        self.authority = authority
        self.model = model
        self.cancelled = 0
        self.requests, self.starts, self.resumes, self.releases = [], [], [], []
        self.raw, self.status, self.fail_release = None, 'completed', False

    def cancel_active(self):
        self.cancelled += 1

    def preflight_context(self, **arguments):
        arguments['tool_policy'].preflight()
        if arguments['model'] != self.model:
            raise WorkflowError('offline model is not qualified')
        if arguments.get('thread_id'):
            record = self.authority.registry.get(arguments['thread_id'])
            if (Path(record.workspace).resolve() != arguments['workspace'].resolve()
                    or record.tool_profile != arguments['tool_policy'].profile.value):
                raise WorkflowError('offline context authority mismatch')

    def start_context(self, **arguments):
        self.preflight_context(**arguments)
        context = self.authority.start_context(**arguments)
        self.starts.append(context.thread_id)
        return context

    def resume_context(self, **arguments):
        self.resumes.append(arguments['thread_id'])
        return self.authority.resume_context(**arguments)

    def execute(self, request, validator):
        self.requests.append(request)
        tools = self.authority.runtimes[request.arguments['thread_id']]
        tools.assert_usable()
        index = tools.audit_index()
        if request.node == Node.EXECUTOR_IMPLEMENT and self.status == 'completed' and self.raw is None:
            # Only an actual bounded-development policy can perform this action.
            if request.arguments['tool_profile'] == ToolProfile.BOUNDED_DEVELOPMENT:
                denied = tools.handle_call({'tool': 'loommode_replace_file', 'arguments': {
                    'path': 'test_calc.py', 'expected': 'anything', 'replacement': 'denied'}})
                assert not denied['success']
                old = (tools.workspace / 'calc.py').read_text()
                if 'left - right' in old:
                    changed = tools.handle_call({'tool': 'loommode_replace_file', 'arguments': {
                        'path': 'calc.py', 'expected': 'left - right', 'replacement': 'left + right'}})
                    assert changed['success']
        actions = {Node.CONSTRAINT_DRAFT: 'DRAFT_READY', Node.DISCUSS_NORMAL: 'NO_CHANGE',
                   Node.PROMOTER_RESULT_REVIEW: 'TASK_ACCEPTED', Node.STAGE_PLAN_DECISION: 'PLAN_ACCEPTED',
                   Node.EXECUTOR_IMPLEMENT: 'REPORT_READY', Node.INDEPENDENT_REVIEW: 'REVIEW_READY'}
        raw = self.raw if self.raw is not None else json.dumps(response(
            request.node, actions[request.node],
            **({'evidence': PASS_EVIDENCE} if request.node in
               {Node.EXECUTOR_IMPLEMENT, Node.PROMOTER_RESULT_REVIEW} else {})))
        reply = IsolatedHandoffRuntime(raw=raw, status=self.status).execute(request, validator)
        tools.assert_effects_confirmed()
        return replace(reply, turn=replace(reply.turn, tool_audit=tools.audit_since(index)))

    def release(self, context_ref, reason):
        if self.fail_release:
            raise WorkflowError('offline release unconfirmed')
        receipt = self.authority.release_context(context_ref, reason=reason)
        self.releases.append((context_ref, reason, receipt))
        return receipt


class HandoffContractTests(unittest.TestCase):
    def setUp(self):
        self.node = Node.CONSTRAINT_DRAFT
        self.state = WorkflowState('FX', 'FX-A1', task_id='FX-A1-A0',
            formal_task_intent_ref='intent', formal_constraint_ref='final').as_dict()
        self.materials = {'intent': json.dumps(intent()), 'final': 'Frozen scope'}
        self.arguments = dict(thread_id='isolated-context', model='fixture-model',
            reasoning_effort='low', prompt='objective material',
            tool_profile=ToolProfile.READ_ONLY_REVIEW,
            output_schema=result_schema(self.node, self.state))

    def invoke(self, runtime, **changes):
        from loommode.roles.runtime import run_handoff
        return run_handoff(None, node=self.node, state=self.state, runtime=runtime,
            handoff_role=Role.CONSTRAINT.value, handoff_materials=self.materials,
            **{**self.arguments, **changes})

    def test_independent_runtime_consumes_request_and_returns_validated_result(self):
        runtime = IsolatedHandoffRuntime()
        reply = self.invoke(runtime)
        request = runtime.requests[0]
        self.assertEqual(reply.result['action'], 'DRAFT_READY')
        self.assertEqual((request.project, request.stage_id, request.task_id, request.role),
                         ('FX', 'FX-A1', 'FX-A1-A0', 'Constraint'))
        self.assertEqual(request.required_refs, ('intent', 'final'))
        self.assertEqual(request.materials, self.materials)
        self.assertEqual(request.runtime_name, 'isolated_simulation')
        self.assertEqual(request.arguments['tool_profile'], ToolProfile.READ_ONLY_REVIEW)
        self.assertEqual(reply.context_ref, 'isolated-context')

    def test_missing_material_and_wrong_schema_stop_before_dispatch(self):
        runtime = IsolatedHandoffRuntime()
        self.materials.pop('final')
        with self.assertRaisesRegex(WorkflowError, 'mandatory'):
            self.invoke(runtime)
        self.materials['final'] = 'Frozen scope'
        with self.assertRaisesRegex(WorkflowError, 'result contract'):
            self.invoke(runtime, output_schema={})
        self.assertEqual(runtime.requests, [])

    def test_role_and_tool_capability_mismatch_stop_before_dispatch(self):
        from loommode.roles.runtime import RuntimeRequest
        with self.assertRaisesRegex(WorkflowError, 'role/activity'):
            RuntimeRequest.prepare(self.node, self.state, self.arguments, role='Decision')
        runtime = IsolatedHandoffRuntime()
        with self.assertRaisesRegex(WorkflowError, 'tool profile'):
            self.invoke(runtime, tool_profile='ungranted-tools')
        self.assertEqual(runtime.requests, [])

    def test_completed_bad_format_retains_original_activity_for_correction(self):
        from loommode.workflow.errors import OutputProblem
        runtime = IsolatedHandoffRuntime(raw='invalid json')
        with self.assertRaises(OutputProblem):
            self.invoke(runtime)
        self.assertEqual(len(runtime.requests), 1)
        self.assertEqual(runtime.requests[0].node, self.node)
        # A separate, explicitly requested report correction retains this schema.
        corrected = IsolatedHandoffRuntime()
        self.assertEqual(self.invoke(corrected).result['action'], 'DRAFT_READY')
        self.assertEqual(corrected.requests[0].arguments['output_schema'],
                         runtime.requests[0].arguments['output_schema'])

    def test_unknown_effect_and_foreign_context_are_never_replayed(self):
        for runtime in (IsolatedHandoffRuntime(status='unknown'),
                        IsolatedHandoffRuntime(foreign_context=True)):
            with self.assertRaises(WorkflowError):
                self.invoke(runtime)
            self.assertEqual(len(runtime.requests), 1)
            self.assertEqual(runtime.releases, [])

    def test_codex_release_returns_adapter_receipt_and_preserves_failure(self):
        from loommode.roles.runtime import CodexHandoffRuntime
        class LifecycleAdapter:
            def release_context(self, context_ref, *, reason):
                if context_ref == 'unknown':
                    raise WorkflowError('release unconfirmed')
                return {'context_ref': context_ref, 'reason': reason, 'released': True}
        runtime = CodexHandoffRuntime(LifecycleAdapter())
        receipt = runtime.release('owned', 'REPORT_CORRECTION_COMPLETE')
        self.assertTrue(receipt['released'])
        self.assertEqual(receipt['context_ref'], 'owned')
        with self.assertRaisesRegex(WorkflowError, 'unconfirmed'):
            runtime.release('unknown', 'REPORT_CORRECTION_COMPLETE')


class CommitRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.repo = make_repo(Path(self.temp.name) / "repo")
        self.runtime = BoundedToolRuntime(policy(self.repo))

    def tearDown(self):
        self.temp.cleanup()

    def call(self, tool, **arguments):
        return self.runtime.handle_call({"tool": tool, "arguments": arguments})

    def test_implementation_denies_stage_commit_then_commit_phase_denies_write(self):
        self.assertFalse(self.call("loommode_git_stage", paths=["calc.py"])["success"])
        self.assertFalse(self.call("loommode_git_commit", message="[FX-A1-A0] exact commit")["success"])
        self.assertTrue(self.call("loommode_replace_file", path="calc.py", expected="left - right", replacement="left + right")["success"])
        self.runtime.suspend_mutations()
        self.assertFalse(self.call("loommode_replace_file", path="calc.py", expected="left + right", replacement="left - right")["success"])
        self.runtime.authorize_commit(acceptance_ref="promoter-accepted", report_ref="frozen-report")
        self.assertFalse(self.call("loommode_replace_file", path="calc.py", expected="left + right", replacement="left - right")["success"])
        self.assertTrue(self.call("loommode_git_stage", paths=["calc.py"])["success"])
        result = self.call("loommode_git_commit", message="[FX-A1-A0] exact commit")
        self.assertTrue(result["success"])
        self.assertEqual(self.runtime.phase, ToolPhase.SUSPENDED)
        self.assertFalse(self.call("loommode_git_commit", message="[FX-A1-A0] exact commit")["success"])
        with self.assertRaises(LoomModeError):
            self.runtime.authorize_commit(acceptance_ref="again", report_ref="again")
        self.assertEqual(run(["git", "rev-list", "--count", "HEAD"], self.repo).stdout.strip(), "2")

    def test_task_grants_narrow_and_next_task_revokes_commit(self):
        narrow = replace(policy(self.repo), stageable_paths=(), commit_messages=())
        self.runtime.configure_task(narrow)
        self.runtime.authorize_commit(acceptance_ref="accepted", report_ref="report")
        self.assertFalse(self.call("loommode_git_stage", paths=["calc.py"])["success"])
        self.runtime.configure_task(policy(self.repo))
        self.assertEqual(self.runtime.phase, ToolPhase.IMPLEMENTATION)
        self.assertFalse(self.call("loommode_git_stage", paths=["calc.py"])["success"])
        with self.assertRaises(LoomModeError):
            self.runtime.configure_task(replace(policy(self.repo), readable_paths=("calc.py", "test_calc.py", "unknown.py")))

    def test_task_runtime_uses_the_stage_checkpoint_message_template(self):
        stage = replace(policy(self.repo), commit_messages=("[{task_id}] exact commit",))
        runtime = BoundedToolRuntime(stage)
        narrowed = policy(self.repo)
        runtime.configure_task(narrowed, task_binding={"task_id": "FX-A1-A0"})
        self.assertEqual(runtime.policy.commit_messages, ("[FX-A1-A0] exact commit",))
        with self.assertRaisesRegex(LoomModeError, "checkpoint exceeds stage grant"):
            runtime.configure_task(replace(narrowed, commit_messages=("[FX-A1-A0] different message",)))
        self.assertEqual(runtime.policy, narrowed)

    def test_read_only_cannot_get_commit_permission_or_write(self):
        runtime = BoundedToolRuntime(policy(self.repo, ToolProfile.READ_ONLY_REVIEW))
        with self.assertRaises(LoomModeError):
            runtime.authorize_commit(acceptance_ref="accepted", report_ref="report")
        self.assertFalse(runtime.handle_call({"tool": "loommode_git_stage", "arguments": {"paths": ["calc.py"]}})["success"])

    def test_unknown_staged_deletion_is_not_hidden_from_commit_gate(self):
        run(["git", "rm", "--", "test_calc.py"], self.repo)
        self.runtime.authorize_commit(acceptance_ref="accepted", report_ref="report")
        self.assertFalse(self.call("loommode_git_commit", message="[FX-A1-A0] exact commit")["success"])
        self.assertIsNone(self.runtime.last_commit_receipt)

    def test_invalid_commit_refs_and_reauthorization_fail_closed(self):
        with self.assertRaises(LoomModeError):
            self.runtime.authorize_commit(acceptance_ref="", report_ref="report")
        self.runtime.authorize_commit(acceptance_ref="accepted", report_ref="report")
        self.runtime.suspend_mutations()
        with self.assertRaises(LoomModeError):
            self.runtime.authorize_commit(acceptance_ref="accepted", report_ref="report")


class RuntimeIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = make_repo(self.root / "repo")
        self.role_files = {}
        for role in Role:
            if role != Role.EXECUTOR:
                path = self.root / f"{role.value}.md"
                path.write_text(f"# {role.value}\n## Part I — Fixed Role Definition\nFixed duties\n## Part II — Long-term Role Experience\nExperience grants no permission", encoding="utf-8")
                self.role_files[role] = path

    def tearDown(self):
        self.temp.cleanup()

    def lifecycle_assembly(self):
        from loommode.host.model_routing import HostModelRouting
        from loommode.roles.runtime import ModelProfiles
        adapter = FakeWorkflowAdapter([])
        roles = RoleRuntime(adapter, self.role_files,
            ToolPolicy(self.repo, ToolProfile.READ_ONLY_REVIEW, ('calc.py',)),
            current_verified_profiles(), 'FX-A1')
        executor = ExecutorRuntime(adapter, policy(self.repo), {'FX-A1-A0': policy(self.repo)},
                                   current_verified_profiles())
        runtime = IsolatedLifecycleRuntime(adapter)
        defaults = {node.value: ('fixture-model', 'low') for node in Node}
        defaults['OWNER_STATUS_EXPLANATION'] = ('fixture-model', 'low')
        profiles = ModelProfiles(defaults, {('fixture-model', 'low')})
        HostModelRouting.default_runtime(runtime, profiles).bind(roles, executor)
        state = WorkflowState('FX', 'FX-A1', task_id='FX-A1-A0',
            formal_task_intent_ref='intent-ref', formal_constraint_ref='final-ref').as_dict()
        materials = {'intent-ref': json.dumps(intent()), 'final-ref': 'Frozen calc.py scope'}
        return adapter, roles, executor, runtime, state, materials

    def test_independent_executor_assembly_materials_correction_and_ownership(self):
        from loommode.host.model_routing import HostModelRouting
        from loommode.roles.runtime import ModelProfiles
        adapter, roles, executor, driver, state, materials = self.lifecycle_assembly()
        selected = IsolatedLifecycleRuntime(adapter, 'executor-model')
        profiles = ModelProfiles({key: ('executor-model', value[1])
            for key, value in roles.profiles.defaults.items()},
            {('executor-model', 'low'), ('executor-model', 'medium')})
        HostModelRouting.default_runtime(driver, roles.profiles,
            executor_runtime=selected, executor_profiles=profiles).bind(roles, executor)
        for role, node in ((Role.DECISION, Node.STAGE_PLAN_DECISION),
                           (Role.PROMOTER, Node.PROMOTER_RESULT_REVIEW),
                           (Role.CONSTRAINT, Node.CONSTRAINT_DRAFT),
                           (Role.DISCUSSANT, Node.DISCUSS_NORMAL)):
            roles.invoke(role, node, state, materials)
        reply = executor.invoke(Node.EXECUTOR_IMPLEMENT, state, materials)
        self.assertEqual(reply.result['action'], 'REPORT_READY')
        self.assertEqual({r.arguments['model'] for r in driver.requests}, {'fixture-model'})
        self.assertEqual(selected.requests[0].arguments['model'], 'executor-model')
        self.assertEqual(selected.requests[0].materials['intent-ref'], materials['intent-ref'])
        self.assertEqual(selected.requests[0].materials['final-ref'], materials['final-ref'])
        self.assertEqual(executor.task_requests[state['task_id']].binding, executor.implementation_binding)
        self.assertIn('left + right', (self.repo / 'calc.py').read_text())
        self.assertEqual(adapter.runtimes[reply.context_ref].phase, ToolPhase.SUSPENDED)
        state['executor_context_ref'] = reply.context_ref  # Engine persists this binding after execution.
        corrected = executor.correct_report(Node.EXECUTOR_IMPLEMENT, state, materials)
        self.assertEqual(corrected.context_ref, reply.context_ref)
        self.assertEqual(selected.requests[-1].node, Node.EXECUTOR_IMPLEMENT)
        self.assertEqual(selected.requests[-1].arguments['tool_profile'], ToolProfile.READ_ONLY_REVIEW)
        self.assertEqual(selected.releases[-1][1], 'REPORT_CORRECTION_COMPLETE')
        executor.cancel_active(cancel_adapter=False)
        self.assertEqual(selected.cancelled, 1)
        self.assertEqual(driver.cancelled, 0)
        count = len(selected.requests)
        executor.runtime = driver
        with self.assertRaisesRegex(WorkflowError, 'runtime changed'):
            executor.invoke(Node.EXECUTOR_IMPLEMENT, state, materials)
        executor.runtime = selected
        selected.status = 'unknown'
        with self.assertRaises(WorkflowError):
            executor.invoke(Node.EXECUTOR_IMPLEMENT, state, materials)
        self.assertEqual(len(selected.requests), count + 1)
        self.assertEqual(adapter.runtimes[reply.context_ref].phase, ToolPhase.SUSPENDED)
        selected.fail_release = True
        executor.after_durable(Node.TASK_COMPLETE, state)
        with self.assertRaisesRegex(WorkflowError, 'release unconfirmed'):
            executor.renew_contexts()
        self.assertEqual(executor.main_context, reply.context_ref)

    def test_independent_executor_rejected_before_dispatch_without_partial_binding(self):
        from loommode.host.model_routing import HostModelRouting
        from loommode.roles.runtime import ModelProfiles
        adapter, roles, executor, driver, state, materials = self.lifecycle_assembly()
        original = (roles.runtime, roles.profiles, executor.runtime, executor.profiles)
        invalid = IsolatedLifecycleRuntime(FakeWorkflowAdapter([]))
        with self.assertRaisesRegex(WorkflowError, 'shared authority'):
            HostModelRouting.default_runtime(driver, roles.profiles,
                executor_runtime=invalid).bind(roles, executor)
        self.assertEqual(original, (roles.runtime, roles.profiles, executor.runtime, executor.profiles))
        selected = IsolatedLifecycleRuntime(adapter, 'executor-model')
        unverified = ModelProfiles({'EXECUTOR_IMPLEMENT': ('executor-model', 'low')}, set())
        with self.assertRaisesRegex(WorkflowError, 'qualified'):
            HostModelRouting.default_runtime(driver, roles.profiles,
                executor_runtime=selected, executor_profiles=unverified).bind(roles, executor)
        HostModelRouting.default_runtime(driver, roles.profiles, executor_runtime=selected).bind(roles, executor)
        with self.assertRaisesRegex(WorkflowError, 'not qualified'):
            executor.invoke(Node.EXECUTOR_IMPLEMENT, state, materials)
        self.assertEqual(selected.starts, [])
        self.assertEqual(selected.requests, [])
        self.assertFalse(executor.task_requests)
        self.assertIn('left - right', (self.repo / 'calc.py').read_text())

    def test_default_runtime_dispatches_all_five_roles_and_resumes_with_effective_tools(self):
        adapter, roles, executor, runtime, state, materials = self.lifecycle_assembly()
        self.assertIs(roles.runtime, executor.runtime)
        self.assertIs(roles.profiles, executor.profiles)
        for role, node in ((Role.DECISION, Node.STAGE_PLAN_DECISION),
                           (Role.PROMOTER, Node.PROMOTER_RESULT_REVIEW),
                           (Role.CONSTRAINT, Node.CONSTRAINT_DRAFT),
                           (Role.DISCUSSANT, Node.DISCUSS_NORMAL)):
            first = roles.invoke(role, node, state, materials)
            second = roles.invoke(role, node, state, materials)
            self.assertEqual(first.context_ref, second.context_ref)
            self.assertIn(first.context_ref, runtime.resumes)
            tools = adapter.runtimes[first.context_ref]
            self.assertFalse(tools.handle_call({'tool': 'loommode_replace_file', 'arguments': {
                'path': 'calc.py', 'expected': 'left - right', 'replacement': 'unauthorized'}})['success'])
        before = (self.repo / 'test_calc.py').read_text()
        first = executor.invoke(Node.EXECUTOR_IMPLEMENT, state, materials)
        second = executor.invoke(Node.EXECUTOR_IMPLEMENT, state, materials)
        self.assertEqual(first.context_ref, second.context_ref)
        self.assertIn(first.context_ref, runtime.resumes)
        self.assertEqual(adapter.runtimes[first.context_ref].phase, ToolPhase.SUSPENDED)
        self.assertIn('left + right', (self.repo / 'calc.py').read_text())
        self.assertEqual(before, (self.repo / 'test_calc.py').read_text())
        self.assertEqual({request.role for request in runtime.requests},
                         {'Decision', 'Promoter', 'Constraint', 'Discussant', 'Executor'})
        self.assertTrue(all(request.runtime_name == runtime.runtime_name
            and request.arguments['model'] == 'fixture-model' for request in runtime.requests))
        self.assertEqual(runtime.requests[-1].required_refs, ('intent-ref', 'final-ref'))
        self.assertEqual(runtime.requests[-1].materials['intent-ref'], materials['intent-ref'])
        self.assertEqual(runtime.requests[-1].materials['final-ref'], materials['final-ref'])
        self.assertEqual(adapter.prompts, [])  # Alternate transport never calls Codex run_turn.

    def test_default_runtime_explanation_keeps_its_separate_read_only_contract(self):
        adapter, roles, executor, runtime, state, materials = self.lifecycle_assembly()
        runtime.raw = json.dumps({'summary': 'Offline snapshot', 'evidence_refs': ['final-ref'],
                                  'limitations': ['No real model invocation']})
        projection = {'project': 'FX', 'stage_id': 'FX-A1', 'availability': 'AVAILABLE',
                      'workspace': str(self.repo.resolve()),
                      'activity': {'in_flight': None, 'host_busy': False}}
        first = roles.explain_status(question='Progress?', projection=projection, materials=materials)
        second = roles.explain_status(question='Progress?', projection=projection, materials=materials)
        self.assertEqual(first.context_ref, second.context_ref)
        self.assertIn(first.context_ref, runtime.resumes)
        self.assertEqual(runtime.requests[-1].node, 'OWNER_STATUS_EXPLANATION')
        tools = adapter.runtimes[first.context_ref]
        self.assertEqual(tools.policy.readable_paths, ())
        self.assertFalse(tools.policy.writable_paths)
        self.assertFalse(tools.policy.test_specs)
        self.assertNotIn('action', second.result)
        self.assertEqual(roles.renew_contexts()['released'], 1)

    def test_codex_default_assembly_retains_all_five_role_dispatch(self):
        from loommode.host.model_routing import HostModelRouting
        from loommode.roles.runtime import CodexHandoffRuntime
        activities = [(Role.DECISION, Node.STAGE_PLAN_DECISION, 'PLAN_ACCEPTED'),
                      (Role.PROMOTER, Node.PROMOTER_RESULT_REVIEW, 'TASK_ACCEPTED'),
                      (Role.CONSTRAINT, Node.CONSTRAINT_DRAFT, 'DRAFT_READY'),
                      (Role.DISCUSSANT, Node.DISCUSS_NORMAL, 'NO_CHANGE')]
        adapter = FakeWorkflowAdapter([(node, response(node, action,
            **({'evidence': PASS_EVIDENCE} if node == Node.PROMOTER_RESULT_REVIEW else {})))
            for _, node, action in activities] + [(Node.EXECUTOR_IMPLEMENT,
                response(Node.EXECUTOR_IMPLEMENT, 'REPORT_READY', evidence=PASS_EVIDENCE))])
        roles = RoleRuntime(adapter, self.role_files,
            ToolPolicy(self.repo, ToolProfile.READ_ONLY_REVIEW, ('calc.py',)),
            current_verified_profiles(), 'FX-A1')
        executor = ExecutorRuntime(adapter, policy(self.repo), {'FX-A1-A0': policy(self.repo)},
                                   current_verified_profiles())
        runtime = CodexHandoffRuntime(adapter)
        HostModelRouting.default_runtime(runtime, current_verified_profiles()).bind(roles, executor)
        state = WorkflowState('FX', 'FX-A1', task_id='FX-A1-A0',
            formal_task_intent_ref='intent-ref', formal_constraint_ref='final-ref').as_dict()
        materials = {'intent-ref': json.dumps(intent()), 'final-ref': 'Frozen calc.py scope'}
        for role, node, action in activities:
            self.assertEqual(roles.invoke(role, node, state, materials).result['action'], action)
        self.assertEqual(executor.invoke(Node.EXECUTOR_IMPLEMENT, state, materials).result['action'], 'REPORT_READY')
        self.assertEqual(len(adapter.prompts), 5)
        self.assertEqual({call['model'] for call in adapter.prompts}, {'gpt-6.1-sol'})
        self.assertEqual(roles.renew_contexts()['released'], 4)
        self.assertTrue(executor.renewal_protected())

    def test_default_lifecycle_renewal_preserves_task_and_fresh_review_isolation(self):
        adapter, roles, executor, runtime, state, materials = self.lifecycle_assembly()
        first = roles.invoke(Role.CONSTRAINT, Node.CONSTRAINT_DRAFT, state, materials)
        self.assertEqual(roles.renew_contexts()['released'], 1)
        second = roles.invoke(Role.CONSTRAINT, Node.CONSTRAINT_DRAFT, state, materials)
        self.assertNotEqual(first.context_ref, second.context_ref)
        developer = executor.invoke(Node.EXECUTOR_IMPLEMENT, state, materials)
        self.assertEqual(executor.renew_contexts()['released'], 0)
        review = executor.invoke(Node.INDEPENDENT_REVIEW, state, materials)
        later = executor.invoke(Node.INDEPENDENT_REVIEW, state, materials)
        self.assertEqual(len({developer.context_ref, review.context_ref, later.context_ref,
                              second.context_ref}), 4)
        self.assertEqual(adapter.registry.get(review.context_ref).resource_state.value, 'RELEASED')
        self.assertEqual(adapter.registry.get(later.context_ref).freshness, FreshnessState.FRESH_REVIEW)
        executor.after_durable(Node.TASK_COMPLETE, state)
        self.assertEqual(executor.renew_contexts()['released'], 1)
        self.assertIsNone(executor.main_context)
        self.assertTrue(all(receipt['released'] for _, _, receipt in runtime.releases))
        self.assertEqual(adapter.registry.get(developer.context_ref).resource_state.value, 'RELEASED')

    def test_default_lifecycle_release_failure_and_context_tampering_propagate(self):
        adapter, roles, executor, runtime, state, materials = self.lifecycle_assembly()
        original = roles.invoke(Role.CONSTRAINT, Node.CONSTRAINT_DRAFT, state, materials)
        runtime.fail_release = True
        with self.assertRaisesRegex(WorkflowError, 'release unconfirmed'):
            roles.renew_contexts()
        self.assertEqual(roles.contexts[Role.CONSTRAINT], original.context_ref)
        self.assertEqual(runtime.releases, [])
        record = adapter.registry.get(original.context_ref)
        record.activity_metadata['role'] = 'Decision'
        count = len(runtime.requests)
        with self.assertRaisesRegex(WorkflowError, 'identity/purpose/profile'):
            roles.invoke(Role.CONSTRAINT, Node.CONSTRAINT_DRAFT, state, materials)
        self.assertEqual(len(runtime.requests), count)
        executor.invoke(Node.EXECUTOR_IMPLEMENT, state, materials)
        executor.after_durable(Node.TASK_COMPLETE, state)
        developer = executor.main_context
        with self.assertRaisesRegex(WorkflowError, 'release unconfirmed'):
            executor.renew_contexts()
        self.assertEqual(executor.main_context, developer)
        self.assertEqual(adapter.registry.get(developer).resource_state.value, 'RETAINED')

    def test_default_runtime_original_activity_correction_and_unknown_non_replay(self):
        from loommode.workflow.errors import OutputProblem
        adapter, roles, executor, runtime, state, materials = self.lifecycle_assembly()
        runtime.raw = 'invalid JSON'
        with self.assertRaises(OutputProblem):
            roles.invoke(Role.CONSTRAINT, Node.CONSTRAINT_DRAFT, state, materials)
        runtime.raw = None
        corrected = roles.correct_report(Role.CONSTRAINT, Node.CONSTRAINT_DRAFT, state, materials)
        self.assertEqual(corrected.result['action'], 'DRAFT_READY')
        self.assertEqual([r.node for r in runtime.requests], [Node.CONSTRAINT_DRAFT] * 2)
        self.assertEqual(runtime.requests[0].arguments['output_schema'],
                         runtime.requests[1].arguments['output_schema'])
        self.assertEqual(runtime.releases[-1][1], 'REPORT_CORRECTION_COMPLETE')
        self.assertEqual(runtime.requests[-1].arguments['tool_profile'], ToolProfile.READ_ONLY_REVIEW)
        self.assertEqual(adapter.runtimes[corrected.context_ref].policy.readable_paths, ())
        runtime.status = 'unknown'
        count = len(runtime.requests)
        with self.assertRaises(WorkflowError):
            executor.invoke(Node.EXECUTOR_IMPLEMENT, state, materials)
        self.assertEqual(len(runtime.requests), count + 1)
        self.assertEqual(adapter.runtimes[executor.main_context].phase, ToolPhase.SUSPENDED)
        self.assertIn('left - right', (self.repo / 'calc.py').read_text())

    def test_default_assembly_rejects_foreign_authority_and_late_binding_before_dispatch(self):
        from loommode.host.model_routing import HostModelRouting
        adapter, roles, executor, runtime, state, materials = self.lifecycle_assembly()
        foreign = IsolatedLifecycleRuntime(FakeWorkflowAdapter([]))
        with self.assertRaisesRegex(WorkflowError, 'shared authority'):
            HostModelRouting.default_runtime(foreign, roles.profiles).bind(roles, executor)
        executor.native_admission = object()
        with self.assertRaisesRegex(WorkflowError, 'native admission'):
            HostModelRouting.default_runtime(runtime, roles.profiles).bind(roles, executor)
        with self.assertRaisesRegex(WorkflowError, 'native admission'):
            executor.invoke(Node.EXECUTOR_IMPLEMENT, state, materials)
        self.assertEqual(runtime.requests, [])
        executor.native_admission = None
        with self.assertRaisesRegex(WorkflowError, 'mandatory'):
            roles.invoke(Role.CONSTRAINT, Node.CONSTRAINT_DRAFT, state, {})
        self.assertEqual(runtime.starts, [])
        roles.invoke(Role.CONSTRAINT, Node.CONSTRAINT_DRAFT, state, materials)
        with self.assertRaisesRegex(WorkflowError, 'idle'):
            HostModelRouting.default_runtime(runtime, roles.profiles).bind(roles, executor)
        self.assertEqual(len(runtime.requests), 1)

    def test_role_context_resume_reinjects_raw_intent_actual_definition_and_schema(self):
        adapter = FakeWorkflowAdapter([(Node.CONSTRAINT_DRAFT, response(Node.CONSTRAINT_DRAFT, "DRAFT_READY"))] * 2)
        roles = RoleRuntime(adapter, self.role_files, ToolPolicy(self.repo, ToolProfile.READ_ONLY_REVIEW, ("calc.py",)), current_verified_profiles(), "FX-A1")
        state = WorkflowState("FX", "FX-A1").as_dict()
        first = roles.invoke(Role.CONSTRAINT, Node.CONSTRAINT_DRAFT, state, {"RAW_INTENT": "original input 1", "AUTHORITY": "formal scope"})
        second = roles.invoke(Role.CONSTRAINT, Node.CONSTRAINT_DRAFT, state, {"RAW_INTENT": "original input 2", "AUTHORITY": "formal scope"})
        self.assertEqual(first.context_ref, second.context_ref)
        self.assertEqual(roles.last_metadata['turn_id'], second.metadata['turn_id'])
        self.assertTrue(roles.last_metadata['success'])
        self.assertIn(first.context_ref, adapter.resumed)
        self.assertIn("original input 2", adapter.prompts[-1]["prompt"])
        self.assertIn("Part I", adapter.prompts[-1]["prompt"])
        self.assertIn("Part II", adapter.prompts[-1]["prompt"])
        self.assertEqual(adapter.registry.get(first.context_ref).freshness, FreshnessState.READ_ONLY_ROLE)
        with self.assertRaises(WorkflowError):
            roles.invoke(Role.DECISION, Node.CONSTRAINT_DRAFT, state, {"RAW_INTENT": "input"})
        with self.assertRaises(WorkflowError):
            roles.invoke(Role.CONSTRAINT, Node.CONSTRAINT_DRAFT, {**state, "stage_id": "other"}, {})

    def test_role_runtime_rejects_write_policy(self):
        with self.assertRaises(WorkflowError):
            RoleRuntime(FakeWorkflowAdapter([]), self.role_files, policy(self.repo, ToolProfile.READ_ONLY_REVIEW), current_verified_profiles(), "FX-A1")

    def test_host_task_policy_provider_continues_one_stage_executor(self):
        adapter = FakeWorkflowAdapter([(Node.EXECUTOR_IMPLEMENT, response(Node.EXECUTOR_IMPLEMENT, "REPORT_READY", evidence=PASS_EVIDENCE))] * 2)
        first = policy(self.repo)
        second = replace(first, commit_messages=("[FX-A1-A1] exact commit",))
        stage = replace(first, commit_messages=first.commit_messages + second.commit_messages)
        looked_up = []
        def host_policy(task_id):
            looked_up.append(task_id)
            return {"FX-A1-A0": first, "FX-A1-A1": second}[task_id]
        executor = ExecutorRuntime(adapter, stage, {}, current_verified_profiles(), task_policy_provider=host_policy)
        refs = []
        for task_id in ("FX-A1-A0", "FX-A1-A1"):
            state = WorkflowState("FX", "FX-A1", task_id=task_id, formal_task_intent_ref='intent-ref', formal_constraint_ref="final-ref").as_dict()
            refs.append(executor.invoke(Node.EXECUTOR_IMPLEMENT, state, {"intent-ref": json.dumps(intent(task_id)), "final-ref": "Explicit frozen input"}).context_ref)
        self.assertEqual(refs[0], refs[1])
        self.assertEqual(looked_up, ["FX-A1-A0", "FX-A1-A1"])
        self.assertIn(refs[0], adapter.resumed)

    def test_caller_root_projection_matches_effective_executor_scope(self):
        from loommode.host.bootstrap import CallerVerification
        from tests.test_caller_verification import caller_inputs
        base = policy(self.repo)
        config, sources, _ = caller_inputs(self.root, self.repo, base)
        config['policy'] = {'commit_messages': ['[{task_id}] exact commit']}
        caller = CallerVerification(config, sources, {'FX-A1-A0': base}, stage_policy=base)
        original = intent()
        original['authority_refs'] += ['approved-resources', 'resource-supplement']
        self.assertTrue(caller.selection_input_matches(original))
        self.assertFalse(caller.selection_input_matches({**original, 'scope': ['test_calc.py']}))
        self.assertTrue(caller.selection_input_matches(
            {**original, 'task_id': 'FX-A1-A1', 'scope': ['calc.py']}))
        self.assertFalse(caller.selection_input_matches(
            {**original, 'task_id': 'FX-A1-A1', 'scope': ['outside.py']}))
        state = WorkflowState('FX', 'FX-A1', task_id='FX-A1-A0',
            formal_task_intent_ref='intent-ref', formal_constraint_ref='final-ref').as_dict()
        materials = {'intent-ref': json.dumps(original), 'final-ref': 'Frozen calc.py scope'}
        projected = caller.materials(state, 'EXECUTOR_IMPLEMENT', materials, sources, native=True)
        facts = json.loads(projected['HOST_CALLER_VERIFICATION'])
        self.assertEqual(facts['scope'], list(base.writable_paths))
        adapter = FakeWorkflowAdapter([(Node.EXECUTOR_IMPLEMENT,
            response(Node.EXECUTOR_IMPLEMENT, 'REPORT_READY', evidence=PASS_EVIDENCE))])
        executor = ExecutorRuntime(adapter, base, {'FX-A1-A0': base}, current_verified_profiles())
        reply = executor.invoke(Node.EXECUTOR_IMPLEMENT, state, projected)
        runtime = adapter.runtimes[reply.context_ref]
        self.assertEqual(list(runtime.policy.writable_paths), facts['scope'])
        self.assertEqual(runtime.phase, ToolPhase.SUSPENDED)
        # Exercise the actual tool policy in an isolated fixture, with no live grants.
        tools = BoundedToolRuntime(runtime.policy)
        before = (self.repo / 'test_calc.py').read_text()
        denied = tools.handle_call({'tool': 'loommode_replace_file', 'arguments': {
            'path': 'test_calc.py', 'expected': before, 'replacement': 'changed'}})
        self.assertFalse(denied['success'])
        self.assertEqual((self.repo / 'test_calc.py').read_text(), before)
        self.assertTrue(tools.handle_call({'tool': 'loommode_replace_file', 'arguments': {
            'path': 'calc.py', 'expected': 'left + right', 'replacement': 'left + right + 0'}})['success'])
        self.assertIn('left + right + 0', (self.repo / 'calc.py').read_text())
        self.assertFalse((self.repo / 'outside.py').exists())

    def test_task_commit_policy_requires_full_task_identity(self):
        executor = ExecutorRuntime(FakeWorkflowAdapter([]), policy(self.repo), {"FX-A1-A1": policy(self.repo)}, current_verified_profiles())
        with self.assertRaises(WorkflowError):
            executor._task_policy("FX-A1-A1")

    def test_executor_commit_human_required_needs_no_fake_receipt(self):
        adapter = FakeWorkflowAdapter([(Node.EXECUTOR_LOCAL_COMMIT, response(Node.EXECUTOR_LOCAL_COMMIT, "HUMAN_REQUIRED",
            escalation={'origin_role':'Executor','origin_activity':Node.EXECUTOR_LOCAL_COMMIT.value,
                'stage_id':'FX-A1','task_id':'FX-A1-A0','category':'TRUE_UNRESOLVED_BLOCKER',
                'reason':'Actual no-change checkpoint requires explicit disposition.','evidence_refs':['final'],
                'requested_treatment':'HARD_GATE'}))])
        executor = ExecutorRuntime(adapter, policy(self.repo), {"FX-A1-A0": policy(self.repo)}, current_verified_profiles())
        context = adapter.start_context(workspace=self.repo, purpose=ContextPurpose.DEVELOPMENT,
                                        model="gpt-6.1-sol", reasoning_effort="low", tool_policy=policy(self.repo))
        executor.main_context = context.thread_id
        adapter.authorize_commit(context.thread_id, acceptance_ref="accepted", report_ref="report")
        state = WorkflowState("FX", "FX-A1", task_id="FX-A1-A0").as_dict()
        invocation = executor.invoke(Node.EXECUTOR_LOCAL_COMMIT, state, {"final": "No implementation changes"})
        self.assertIsNone(invocation.commit_receipt)
        self.assertEqual(invocation.result["action"], "HUMAN_REQUIRED")
        self.assertEqual(adapter.runtimes[context.thread_id].phase, ToolPhase.SUSPENDED)
        self.assertEqual(run(["git", "rev-list", "--count", "HEAD"], self.repo).stdout.strip(), "1")

    def test_explicit_review_transfer_suspends_old_writer_and_is_irreversible(self):
        adapter = FakeWorkflowAdapter([
            (Node.EXECUTOR_IMPLEMENT, response(Node.EXECUTOR_IMPLEMENT, "REPORT_READY", evidence=PASS_EVIDENCE)),
            (Node.INDEPENDENT_REVIEW, response(Node.INDEPENDENT_REVIEW, "REVIEW_READY")),
            (Node.STAGE_ACCEPTANCE, response(Node.STAGE_ACCEPTANCE, "REVIEW_READY")),
        ])
        executor = ExecutorRuntime(adapter, policy(self.repo), {"FX-A1-A0": policy(self.repo)}, current_verified_profiles())
        state = WorkflowState("FX", "FX-A1", task_id="FX-A1-A0", formal_task_intent_ref='intent-ref', formal_constraint_ref="final-ref").as_dict()
        executor.invoke(Node.EXECUTOR_IMPLEMENT, state, {"intent-ref": json.dumps(intent()), "final-ref": "Explicit frozen input"})
        old_writer = executor.main_context
        review = executor.invoke(Node.INDEPENDENT_REVIEW, state, {"final-ref": "Explicit frozen input"})
        self.assertEqual(adapter.runtimes[review.context_ref].profile, ToolProfile.READ_ONLY_REVIEW)
        with self.assertRaises(WorkflowError):
            executor.transfer_review_for_repair("FX-A1-A0", "unknown-context")
        executor.transfer_review_for_repair("FX-A1-A0", review.context_ref)
        self.assertEqual(adapter.runtimes[old_writer].phase, ToolPhase.SUSPENDED)
        self.assertEqual(adapter.registry.get(review.context_ref).freshness, FreshnessState.REVIEW_CONVERTED_TO_DEVELOPMENT)
        with self.assertRaises(LoomModeError):
            adapter.registry.assert_fresh_review(review.context_ref)
        next_review = executor.invoke(Node.STAGE_ACCEPTANCE, state, {"final-ref": "Explicit frozen input"})
        self.assertNotEqual(next_review.context_ref, review.context_ref)

    def test_preflight_rejects_missing_inputs_profiles_commands_and_unsupported_action_without_context(self):
        adapter = FakeWorkflowAdapter([])
        state = WorkflowState('FX', 'FX-A1', task_id='FX-A1-A0', formal_task_intent_ref='intent', formal_constraint_ref='final').as_dict()
        materials = {'intent': json.dumps(intent()), 'final': 'Frozen exact calc.py input'}
        base = policy(self.repo)
        executor = ExecutorRuntime(adapter, base, {'FX-A1-A0': base}, current_verified_profiles())
        for inputs in ({}, {'intent': materials['intent']}, {'final': materials['final']}):
            with self.assertRaises(WorkflowError):
                executor.invoke(Node.EXECUTOR_IMPLEMENT, state, inputs)
        with self.assertRaises(WorkflowError):
            executor.invoke(Node.TASK_SELECTION, state, materials)
        with self.assertRaises(WorkflowError):
            executor.invoke(Node.EXECUTOR_IMPLEMENT, state, materials, {'activity': 'EXECUTOR_IMPLEMENT', 'model': 'unverified', 'reasoning_effort': None, 'reason': 'fixture'})
        missing = replace(base, test_specs=(TestSpec('missing', ('loommode-no-such-command-B4',)),))
        other = ExecutorRuntime(adapter, missing, {'FX-A1-A0': missing}, current_verified_profiles())
        with self.assertRaises(LoomModeError):
            other.invoke(Node.EXECUTOR_IMPLEMENT, state, materials)
        absent = replace(base, workspace=self.root / 'does-not-exist')
        with self.assertRaises(LoomModeError):
            ExecutorRuntime(adapter, absent, {'FX-A1-A0': absent}, current_verified_profiles()).invoke(Node.EXECUTOR_IMPLEMENT, state, materials)
        with self.assertRaises(LoomModeError):
            replace(base, writable_paths=('.git/config',), readable_paths=('.git/config',), stageable_paths=()).preflight()
        self.assertEqual(adapter.runtimes, {})
        self.assertEqual(adapter.resumed, [])
        self.assertEqual(adapter.prompts, [])

    def test_preflight_resolves_command_from_declared_cwd_and_preserves_new_outputs(self):
        directory = self.repo / 'checks'
        directory.mkdir()
        command = directory / 'local-tool'
        command.write_text('fixture executable; never invoked')
        command.chmod(0o700)
        spec = TestSpec('local', ('./local-tool',), cwd='checks')
        from loommode.tools.test_runner import FixedTestRunner
        FixedTestRunner(self.repo, (spec,)).preflight()
        with self.assertRaises(LoomModeError):
            FixedTestRunner(self.repo, (replace(spec, cwd='.'),)).preflight()
        with self.assertRaises(LoomModeError):
            FixedTestRunner(self.repo, (replace(spec, cwd='../outside'),)).preflight()
        replace(policy(self.repo), readable_paths=('new/nested/output.txt',), writable_paths=('new/nested/output.txt',),
                stageable_paths=(), test_specs=()).preflight()

    def test_engine_known_preflight_failure_does_not_reserve_or_allocate(self):
        missing = replace(policy(self.repo), test_specs=(TestSpec('missing', ('loommode-no-such-command-B4',)),))
        adapter = FakeWorkflowAdapter([])
        runtime = ExecutorRuntime(adapter, missing, {'FX-A1-A0': missing}, current_verified_profiles())
        engine, scripted = make_engine(self.root / 'engine', normal_script(), workspace=self.repo)
        for _ in range(30):
            if engine.state.current_node == Node.EXECUTOR_IMPLEMENT.value:
                break
            engine.step()
        scripted.preflight = runtime.preflight
        with self.assertRaisesRegex(WorkflowError, 'declared executable unavailable'):
            engine.step()
        self.assertEqual(engine.state.artifact_refs.get('HOST_ALLOWANCE_CONSUMPTION', []), [])
        failure = engine.artifacts.read_json(engine.state.artifact_refs['HOST_TASK_FAILURE'][-1])
        self.assertFalse(failure['may_have_dev_effects'])
        self.assertEqual(adapter.runtimes, {})
        self.assertEqual(adapter.prompts, [])

    def test_role_missing_known_material_or_file_stops_before_allocation(self):
        adapter = FakeWorkflowAdapter([])
        roles = RoleRuntime(adapter, self.role_files, ToolPolicy(self.repo, ToolProfile.READ_ONLY_REVIEW, ('calc.py',)), current_verified_profiles(), 'FX-A1')
        state = WorkflowState('FX', 'FX-A1', task_id='FX-A1-A0', formal_task_intent_ref='intent').as_dict()
        with self.assertRaises(WorkflowError):
            roles.invoke(Role.CONSTRAINT, Node.CONSTRAINT_DRAFT, state, {})
        self.role_files[Role.CONSTRAINT].unlink()
        with self.assertRaises(OSError):
            roles.invoke(Role.CONSTRAINT, Node.CONSTRAINT_DRAFT, state, {'intent': json.dumps(intent())})
        self.assertEqual(adapter.runtimes, {})

    def test_adapter_custom_schema_requires_local_validator_and_terminal_success(self):
        server = Path(__file__).parent / "fixtures" / "fake_app_server.py"
        adapter = ThinCodexAdapter(client=AppServerClient((sys.executable, str(server)), self.repo),
                                  workspace_guard=WorkspaceGuard((self.root,)), config=AdapterConfig(default_turn_deadline_seconds=3))
        try:
            adapter.connect()
            context = adapter.start_context(workspace=self.repo, model=None, reasoning_effort=None,
                                            purpose=ContextPurpose.READ_ONLY_ROLE,
                                            tool_policy=ToolPolicy(self.repo, ToolProfile.READ_ONLY_REVIEW, ("calc.py",)))
            for raw_prompt, validator in [("ROLE_RESULT", lambda raw: parse_result(raw, Node.STAGE_PLANNING)),
                                          ("ROLE_RESULT TERMINAL_FAILED", lambda raw: parse_result(raw, Node.STAGE_PLANNING)),
                                          ("ROLE_RESULT", None)]:
                turn = adapter.run_turn(thread_id=context.thread_id, prompt=raw_prompt, tool_profile=ToolProfile.READ_ONLY_REVIEW,
                                        output_schema=result_schema(Node.STAGE_PLANNING), result_validator=validator)
                self.assertEqual(turn.success, raw_prompt == "ROLE_RESULT" and validator is not None)
                if turn.success:
                    self.assertEqual(turn.as_dict()["structured_result"]["action"], "HUMAN_REQUIRED")
        finally:
            adapter.close()
