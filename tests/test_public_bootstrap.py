"""First-use protection, offline assembly and public closure; no model calls."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from loommode.host.bootstrap import create_host, inspect_config, preflight
from loommode.host.canonical import CanonicalFactoryContext, validate_binding, _check_host
from loommode.host.ownership import WorkspaceLease
from loommode.workflow.errors import WorkflowError
from loommode.workflow.state import StateStore
from loommode.codex.app_server import AppServerClient, read_account_usage
from loommode.codex.errors import ErrorCategory, LoomModeError


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class PublicBootstrapTests(unittest.TestCase):
    def test_subscription_read_recovers_only_one_correlated_rpc_failure(self):
        cases = (
            ([{'id': 1, 'error': {'code': -32000, 'message': 'upstream unavailable'}},
              {'id': 2, 'result': {'ordinaryUsageAllowed': True}}], 2, True, None),
            ([{'id': 1, 'result': {'ordinaryUsageAllowed': False}}], 1, False, None),
            ([{'id': 1, 'error': {'code': -32000, 'message': 'login required'}}], 1, None, ErrorCategory.AUTH_ERROR),
            ([LoomModeError(ErrorCategory.TRANSPORT_ERROR, 'uncorrelated read')], 1, None, ErrorCategory.TRANSPORT_ERROR),
            ([{'id': 1, 'error': {'code': -32000}}, {'id': 2, 'error': {'code': -32000}}],
             2, None, ErrorCategory.TRANSPORT_ERROR),
        )
        for replies, sent, allowed, error in cases:
            with self.subTest(sent=sent, allowed=allowed, error=error):
                client = AppServerClient(('test-peer',), self.root)
                with (patch.object(client, '_send') as send,
                      patch.object(client, '_receive', side_effect=replies)):
                    if error is None:
                        self.assertIs(read_account_usage(client)['ordinaryUsageAllowed'], allowed)
                    else:
                        with self.assertRaises(LoomModeError) as guard:
                            read_account_usage(client)
                        self.assertEqual(guard.exception.record.category, error)
                requests = [call.args[0] for call in send.call_args_list]
                self.assertEqual([r['method'] for r in requests], ['account/rateLimits/read'] * sent)
                self.assertEqual([r['id'] for r in requests], list(range(1, sent + 1)))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='loommode-public-bootstrap-')
        self.root = Path(self.temp.name)
        for name in ('business files', 'Records', 'Runtime', 'Inputs'):
            (self.root / name).mkdir()
        self.workspace = self.root / 'business files'
        (self.workspace / 'example.py').write_text('print(1)\n', encoding='utf-8')
        self.authority = self.root / 'Inputs' / 'owner.md'
        self.authority.write_text('Explicit synthetic offline assembly authority; no Task or model dispatch.', encoding='utf-8')
        self.roles = {}
        for role in ('Promoter', 'Constraint', 'Discussant', 'Decision'):
            path = self.root / 'Inputs' / (role + '.md')
            path.write_text(role + ' synthetic fixed role input', encoding='utf-8')
            self.roles[role] = {'path': str(path), 'sha256': sha(path)}
        policy = {'readable': ['example.py'], 'writable': ['example.py'], 'tests': []}
        self.value = {'schema_version': 1, 'project': 'FX', 'stage_id': 'FX-A1',
            'workspace': str(self.workspace), 'records_root': str(self.root / 'Records'),
            'runtime_root': str(self.root / 'Runtime'), 'records_tuple': ['FX', 'A', 'A1'],
            'stage_authorization_ref': 'owner',
            'authorities': {'owner': {'path': str(self.authority), 'sha256': sha(self.authority)}},
            'roles': self.roles,
            # Python stands in only for the offline --version subprocess. It is
            # never launched as app-server and proves no Codex compatibility.
            'codex': {'binary': {'path': sys.executable, 'sha256': sha(sys.executable)},
                      'supported_versions': ['.'.join(map(str, sys.version_info[:3]))]},
            'policy': policy, 'task_policies': {'FX-A1-A1': copy.deepcopy(policy)},
            'grants': {'allow_progress': False, 'allow_owner_events': False, 'local_commit_authorized': False}}
        self.config = self.root / 'Inputs' / 'bootstrap.json'
        self.save()

    def tearDown(self):
        self.temp.cleanup()

    def save(self):
        self.config.write_text(json.dumps(self.value), encoding='utf-8')
        return sha(self.config)

    def inspect(self):
        return inspect_config(self.config, expected_sha256=sha(self.config))

    def test_static_preflight_has_no_writes_or_live_readiness_claim(self):
        before = {str(p.relative_to(self.root)): sha(p) for p in self.root.rglob('*') if p.is_file()}
        facts = preflight(self.config, expected_sha256=sha(self.config))
        self.assertEqual(facts['status'], 'BOOTSTRAP_STATIC_READ_ONLY')
        self.assertEqual(facts['task_result_gate'], 'NOT_RUN')
        self.assertEqual(facts['codex_authentication'], 'NOT_TESTED')
        self.assertFalse(facts['factory_imported'])
        self.assertEqual(before, {str(p.relative_to(self.root)): sha(p) for p in self.root.rglob('*') if p.is_file()})

    def test_planning_sees_bound_future_writer_without_receiving_that_tool(self):
        from loommode.tools.runtime import BoundedToolRuntime
        from loommode.workflow.transitions import Node
        from tests.support import run

        self.assertEqual(run(['git', 'init', '-q'], self.workspace).returncode, 0)
        self.value['codex']['bounded_host_file_edits'] = True
        digest = self.save()
        factory = self.root / 'Inputs/factory.py'
        factory.write_text('# pinned synthetic assembly', encoding='utf-8')
        binding = validate_binding({'schema_version': 1, 'project': 'FX', 'stage_id': 'FX-A1',
            'workspace': str(self.workspace), 'stage_authorization_ref': 'owner',
            'stage_authorization_sha256': sha(self.authority), 'decision_role': 'Decision',
            'grants': self.value['grants'],
            'runtime': {'kind': 'development', 'source_root': str(Path(__file__).resolve().parents[1] / 'src'),
                        'approval_ref': 'synthetic planning capability assembly'},
            'factory': {'path': str(factory), 'sha256': sha(factory)}})
        lease = WorkspaceLease(self.workspace)
        self.assertTrue(lease.acquire())
        self.addCleanup(lease.release)
        supervisor = create_host(self.config, expected_sha256=digest,
                                 canonical_context=CanonicalFactoryContext(binding, lease))
        self.addCleanup(supervisor.close)
        engine = supervisor.host.engine
        materials = engine._materials(engine.state, Node.STAGE_PLANNING)
        preview = json.loads(materials['HOST_PLANNED_EXECUTOR_TOOLS'])
        self.assertEqual(preview['tasks']['FX-A1-A1']['existing_writable_paths'], ['example.py'])
        self.assertEqual(preview['intended_activity'], 'EXECUTOR_IMPLEMENT')
        tools = BoundedToolRuntime(engine.roles.policy).dynamic_tools()
        self.assertNotIn(preview['writer'], {tool['name'] for tool in tools})
        self.assertEqual(engine.executor._capability_snapshots, {})
        self.assertIsNone(engine.state.task_id)

    def test_public_research_requires_matching_stage_workspace_and_pin(self):
        facts = self.inspect()
        self.assertFalse(facts['stage_policy'].public_math_research)
        self.assertFalse(facts['task_policies']['FX-A1-A1'].public_math_research)

        authority_path = self.root / 'Inputs' / 'research.json'
        authority = {'origin': 'OWNER_PUBLIC_MATH_RESEARCH', 'project': 'FX',
                     'stage_id': 'FX-A1', 'workspace': str(self.workspace.resolve())}
        authority_path.write_text(json.dumps(authority), encoding='utf-8')
        pin = {'path': str(authority_path), 'sha256': sha(authority_path)}
        self.value['authorities']['public-research'] = pin
        self.value['public_math_research_ref'] = 'public-research'
        self.save()
        facts = self.inspect()
        self.assertTrue(facts['stage_policy'].public_math_research)
        self.assertTrue(facts['task_policies']['FX-A1-A1'].public_math_research)

        for field, wrong_value in (('stage_id', 'FX-A2'), ('workspace', str(self.root.resolve()))):
            with self.subTest(field=field):
                authority_path.write_text(json.dumps({**authority, field: wrong_value}), encoding='utf-8')
                pin['sha256'] = sha(authority_path)
                self.save()
                with self.assertRaisesRegex(WorkflowError, 'research Stage/workspace authority mismatch'):
                    self.inspect()

        authority_path.write_text(json.dumps(authority), encoding='utf-8')
        with self.assertRaisesRegex(WorkflowError, 'bootstrap input bytes changed'):
            self.inspect()

    def phase_config(self, *, review_policy=False):
        from types import SimpleNamespace
        from tests.test_caller_verification import caller_inputs

        self.value['grants']['allow_progress'] = True
        authority = {**self.followup_grant(self.workspace), 'scope': 'MAJOR_PHASE', 'scope_id': 'FX-A',
                     'stage_ids': ['FX-A1', 'FX-A2']}
        grant_path = self.root / 'Inputs' / 'phase.json'
        grant_path.write_text(json.dumps(authority), encoding='utf-8')
        self.value['authorities']['phase-grant'] = {'path': str(grant_path), 'sha256': sha(grant_path)}
        if review_policy:
            policy_path = self.root / 'Inputs' / 'phase-window.json'
            policy = {'origin': 'OWNER_PHASE_SOFT_WINDOWS', 'scope_grant_ref': 'phase-grant',
                      'scope_grant_sha256': sha(grant_path), 'review_seconds': 90, 'acceptance_seconds': 120}
            policy_path.write_text(json.dumps(policy), encoding='utf-8')
            self.value['authorities']['phase-window'] = {'path': str(policy_path), 'sha256': sha(policy_path)}
        base = copy.deepcopy(self.value)
        setup_pins, configs = {}, {}
        owner, start, end = None, None, None
        for stage in authority['stage_ids']:
            config = copy.deepcopy(base)
            task = f'{stage}-A1'
            config.update(stage_id=stage, records_tuple=['FX', 'A', stage.split('-')[1]],
                          task_policies={task: copy.deepcopy(base['policy'])})
            directory = self.root / 'Inputs' / stage
            directory.mkdir()
            request = directory / 'request.json'
            request.write_text(json.dumps({'origin': 'PHASE_TEST_ONLY', 'stage_id': stage}), encoding='utf-8')
            pin = setup_pins[stage] = {'path': str(request), 'sha256': sha(request)}
            caller, raw, put = caller_inputs(directory, self.workspace, SimpleNamespace(writable_paths=('example.py',)), task=task)
            resource = json.loads(raw['approved-resources'])
            if owner is None:
                owner = caller['authorities']['owner-original']
                start, end = resource['authorized_at_utc'], resource['valid_until_utc']
            put('approved-resources', {**resource, 'stage_id': stage, 'authorized_at_utc': start, 'valid_until_utc': end})
            for name in ('caller-input', 'prepared-inputs'):
                item = {**json.loads(raw[name]), 'stage_id': stage}
                if name == 'prepared-inputs':
                    item['pins']['setup-request'] = pin
                put(name, item)
            caller['authorities']['owner-original'] = owner
            config['caller_verification_ref'] = caller['caller_verification_ref']
            config['authorities'].update(caller['authorities'])
            configs[stage] = config

        successor = self.root / 'Inputs' / 'FX-A2' / 'bootstrap.json'
        successor.write_text(json.dumps(configs['FX-A2']), encoding='utf-8')
        self.value = configs['FX-A1']
        self.value['phase'] = {'authority_ref': 'phase-grant', 'request': setup_pins['FX-A1'],
                               'successors': [{'config': {'path': str(successor), 'sha256': sha(successor)},
                                               'request': setup_pins['FX-A2']}]}
        if review_policy:
            self.value['phase']['review_policy_ref'] = 'phase-window'
        self.save()
        return successor

    def test_canonical_output_handles_unicode_under_legacy_redirect_encoding(self):
        from io import BytesIO, TextIOWrapper
        from unittest.mock import Mock
        from loommode.host.canonical import main

        binding = self.root / 'Inputs' / 'encoding-test.json'
        binding.write_text('{}', encoding='utf-8')
        raw = BytesIO()
        with TextIOWrapper(raw, encoding='gbk') as output:
            client = Mock()
            client.request.return_value = {'status': 'FACTS', 'summary': 'Erd\u0151s'}
            client.created = False
            with patch('sys.stdout', output), patch('loommode.host.canonical.open_canonical', return_value=client):
                self.assertEqual(main(['--binding', str(binding), '--op', 'status']), 0)
            self.assertEqual(json.loads(raw.getvalue().decode('utf-8'))['summary'], 'Erd\u0151s')

    def test_public_phase_preflight_rejects_a_preexisting_ledger_without_modifying_it(self):
        self.phase_config()
        ledger = self.root / 'Records' / 'Issue-Ledger' / 'FX' / 'A' / 'Major-Phase.json'
        ledger.parent.mkdir(parents=True)
        ledger.write_bytes(b'prior ledger')
        with self.assertRaisesRegex(WorkflowError, 'existing Major Phase ledger'):
            self.inspect()
        self.assertEqual(ledger.read_bytes(), b'prior ledger')

    def test_public_phase_preflight_rejects_budget_reset_and_unpinned_successor(self):
        successor = self.phase_config()
        facts = self.inspect()
        self.assertEqual(facts['phase'][0].stage_ids, ('FX-A1', 'FX-A2'))
        self.assertFalse((self.root / 'Runtime' / 'workflow').exists())

        config = json.loads(successor.read_text(encoding='utf-8'))
        resource_pin = config['authorities']['approved-resources']
        caller_pin = config['authorities']['caller-input']
        resource, caller = (json.loads(Path(pin['path']).read_text(encoding='utf-8')) for pin in (resource_pin, caller_pin))
        resource['limits']['max_run_turns'] += 1
        caller['approved_limits'] = resource['limits']
        for pin, value in ((resource_pin, resource), (caller_pin, caller)):
            path = Path(pin['path'])
            path.write_text(json.dumps(value), encoding='utf-8')
            pin['sha256'] = sha(path)
        successor.write_text(json.dumps(config), encoding='utf-8')
        with self.assertRaisesRegex(WorkflowError, 'bootstrap input bytes changed'):
            self.inspect()
        self.value['phase']['successors'][0]['config']['sha256'] = sha(successor)
        self.save()
        with self.assertRaisesRegex(WorkflowError, 'original Owner source and any explicit limits'):
            self.inspect()
        self.assertFalse((self.root / 'Runtime' / 'workflow').exists())

    def test_single_stage_review_window_requires_its_actual_stage_pin(self):
        self.phase_config()
        self.value.pop('phase')
        self.value['codex']['bounded_host_file_edits'] = True
        path = self.root / 'Inputs' / 'short-window.json'
        policy = {'origin': 'OWNER_STAGE_SOFT_WINDOWS', 'scope_grant_ref': 'owner',
                  'scope_grant_sha256': sha(self.authority), 'review_seconds': 120, 'acceptance_seconds': 3600}
        path.write_text(json.dumps(policy), encoding='utf-8')
        pin = {'path': str(path), 'sha256': sha(path)}
        self.value['authorities']['owner-window'] = pin
        self.value['soft_window_policy_ref'] = 'owner-window'
        self.save()
        window = self.inspect()['soft_window_policy']
        self.assertEqual(window.grant.stage_ids, ('FX-A1',))
        self.assertEqual(window.durations['SOFT_REVIEW_WAIT'], 120)
        policy['scope_grant_sha256'] = '0' * 64
        path.write_text(json.dumps(policy), encoding='utf-8')
        pin['sha256'] = sha(path)
        self.save()
        with self.assertRaisesRegex(WorkflowError, 'review policy must bind the original grant'):
            self.inspect()

    def test_canonical_phase_factory_retains_writer_client_and_spend_across_stages(self):
        from loommode.host.canonical import open_canonical
        from loommode.host.requests import DelegationRequest
        from loommode.workflow.transitions import Node, WINDOW_NODES
        from tools.agent_test_setup import prepare_phase, put
        from unittest.mock import Mock

        self.phase_config(review_policy=True)
        source = self.root / 'Inputs'
        stage = copy.deepcopy(self.value)
        phase = stage.pop('phase')
        stages = [{'config': put(source / 'first-bootstrap.json', stage), 'request': phase['request']},
                  *phase['successors']]
        receipts = [put(source / f'prepared-stage-{index}.json', {
            'origin': 'ONE_TASK_SETUP_CONFIGURATION_ONLY', 'active': True,
            'config': item['config'], 'request_pin': item['request']})
            for index, item in enumerate(stages, 1)]
        request_path = source / 'phase-request.json'
        put(request_path, {'origin': 'LOOMMODE_PHASE_SETUP_REQUEST', 'scope_grant_ref': 'phase-grant',
                           'stages': receipts, 'review_policy': stage['authorities']['phase-window']})
        target = self.root / 'PhaseInputs'
        with self.assertRaisesRegex(WorkflowError, 'same explicit original Owner'):
            prepare_phase(request_path, target, owner_source_sha256='0' * 64)
        self.assertFalse(target.exists())
        derived = prepare_phase(request_path, target,
                                owner_source_sha256=stage['authorities']['owner-original']['sha256'])
        self.assertEqual(derived['stages'], ['FX-A1', 'FX-A2'])
        self.assertEqual(derived['model_calls'], 0)
        binding = json.loads((target / 'canonical-binding.json').read_text(encoding='utf-8'))
        client = open_canonical(binding)
        try:
            supervisor = client.supervisor
            host = supervisor.host
            engine = host.engine
            caller = supervisor._phase_caller
            grant = caller.grant
            adapter = engine.roles.adapter
            lease = engine._workspace_writer_lease
            snapshot = supervisor.entry.query()
            request = DelegationRequest.from_snapshot(snapshot, 'current_stage')
            with self.assertRaisesRegex(WorkflowError, 'same pinned broader delegation'):
                supervisor.start(request)
            request = DelegationRequest.from_snapshot(snapshot, 'major_phase', scope_id=grant.scope_id,
                                                      authority_ref=grant.authority_ref,
                                                      authority_sha256=grant.authority_sha256)
            supervisor.start(request)
            for node, seconds in ((Node.SOFT_REVIEW_WAIT, 90), (Node.SOFT_ACCEPTANCE_WAIT, 120)):
                notice_field = 'stage_notice_ref' if node == Node.SOFT_REVIEW_WAIT else 'stage_closeout_ref'
                notice = engine.artifacts.save('DECISION', 'Explicit synthetic window source.')
                with patch.object(engine.state, 'current_node', node.value), patch.object(engine.state, notice_field, notice):
                    with patch.object(host.windows, 'scheduler', return_value=Mock()) as scheduler:
                        host.windows.arm()
                        scheduler.assert_called_once()
                        self.assertEqual(scheduler.call_args.args[0], seconds)
                        self.assertEqual(supervisor._managed_facts()['soft_window']['duration_seconds'], seconds)
                    host.windows.cancel()

            policy = self.value['authorities']['phase-window']
            path = Path(policy['path'])
            original_policy = path.read_bytes()
            try:
                path.write_bytes(original_policy + b' ')
                with self.assertRaisesRegex(WorkflowError, 'bootstrap input bytes changed'):
                    engine.soft_window_seconds(Node.SOFT_REVIEW_WAIT)
            finally:
                path.write_bytes(original_policy)
            self.assertEqual(caller.reserve('prefix')[0], 1)
            deadline = caller.monotonic_deadline

            # Exercise the actual Phase target and guarded promotion used in the live failure.
            key = 'MAJOR_PHASE_ISSUE_LEDGER'
            ledger = engine.artifacts.targets[key]
            self.assertEqual(engine.artifacts.authorities[key], {grant.authority_ref})
            self.assertEqual(json.loads(ledger.read_bytes()), {'major_phase': 'FX-A', 'issues': {}})
            self.assertEqual(supervisor._stage_candidates['FX-A2'][0].artifacts.targets[key], ledger)
            issue = 'FX-A1-I1'
            engine.state.stage_issues[issue] = {'issue_id': issue, 'origin_ref': 'owner', 'revision': 1,
                                                 'status': 'OPEN', 'summary': 'Continue the open research.'}
            from tests.workflow_support import response
            answer = response(Node.STAGE_ISSUE_TRIAGE, 'TRIAGE_READY', triage=[
                {'issue_id': issue, 'revision': 1, 'disposition': 'PROMOTE_TO_MAJOR_PHASE',
                 'reason': 'Carry this verified open research obligation to the successor.'}])
            engine._guard_route(engine.state, Node.STAGE_ISSUE_TRIAGE, answer, Node.STAGE_MACHINE_CLOSE)
            self.assertEqual(json.loads(ledger.read_bytes())['issues'][issue]['source_stage'], 'FX-A1')

            # Seed only the closeout boundary. The companion Supervisor test drives
            # the full review, acceptance, window and close workflow separately.
            engine.state.stage_closeout_ref = engine.artifacts.save('DECISION', 'Fixture closeout.')
            engine.state.stage_knowledge_ref = engine.artifacts.save('STAGE_KNOWLEDGE', 'Fixture knowledge.')
            record = engine.artifacts.save('STAGE_RECORD', 'Fixture formal Stage Record.')
            engine.state.artifact_refs.setdefault('STAGE_RECORD', []).append(record)
            engine.state.machine_close_ready = engine.state.stage_closed = True
            engine.store.save(engine.state)
            with supervisor._condition:
                with self.assertRaisesRegex(WorkflowError, 'incomplete or ambiguous reservations'):
                    supervisor._handoff()
                self.assertEqual(engine.state.stage_id, 'FX-A1')
                caller.append('claim', 'prefix')
                original = caller.events()
                self.assertTrue(supervisor._handoff())
            self.assertEqual(engine.state.stage_id, 'FX-A2')
            self.assertEqual(engine.artifacts.target_digests[key], sha(ledger))
            self.assertEqual({node: engine.soft_window_seconds(node) for node in WINDOW_NODES},
                             {Node.SOFT_REVIEW_WAIT: 90, Node.SOFT_ACCEPTANCE_WAIT: 120})
            self.assertIs(engine.roles.adapter, adapter)
            self.assertIs(engine._workspace_writer_lease, lease)
            self.assertIs(lease.owner, engine)
            self.assertIsNone(adapter.client.process)
            self.assertEqual(caller.events(), original)
            self.assertEqual(caller.monotonic_deadline, deadline)
            self.assertEqual(engine.caller_relay_verification.task_id, 'FX-A2-A1')
            self.assertEqual(caller.relay_name, 'notice-relay-selection-FX-A2.json')
            self.assertEqual(caller.reserve('after')[0], 2)
            self.assertEqual(caller.events()[-1]['caller_stage'], 'FX-A2')
            self.assertEqual(caller.events()[-1]['caller_root_task'], 'FX-A2-A1')
            with self.assertRaisesRegex(WorkflowError, 'cannot be reused'):
                caller.reserve('prefix')
            with patch('tools.agent_test_caller.time.monotonic', return_value=deadline):
                with self.assertRaisesRegex(WorkflowError, 'explicit authorization expired'):
                    caller.reserve('expired')
            for turn in range(3, caller.resource['limits']['max_run_turns'] + 1):
                caller.reserve(str(turn))
            with self.assertRaisesRegex(WorkflowError, 'allowance exhausted'):
                caller.reserve('new-stage-extra')
        finally:
            client.owner.close()

    def test_open_phase_hands_off_beyond_last_configured_stage(self):
        from loommode.host.canonical import open_canonical
        from loommode.host.requests import DelegationRequest
        from tools.agent_test_setup import prepare_phase, put

        successor = self.phase_config()
        source = self.root / 'Inputs'
        grant_pin = self.value['authorities']['phase-grant']
        path = Path(grant_pin['path'])
        grant_body = json.loads(path.read_bytes())
        path.write_text(json.dumps({**grant_body, 'open_ended': True}), encoding='utf-8')
        grant_pin['sha256'] = sha(path)
        config = json.loads(successor.read_bytes())
        config['authorities']['phase-grant'] = grant_pin
        successor.write_text(json.dumps(config), encoding='utf-8')
        phase = self.value.pop('phase')
        phase['successors'][0]['config']['sha256'] = sha(successor)
        first = {'config': put(source / 'open-root.json', self.value), 'request': phase['request']}
        receipts = [put(source / f'open-stage-{index}.json', {
            'origin': 'ONE_TASK_SETUP_CONFIGURATION_ONLY', 'active': True,
            'config': item['config'], 'request_pin': item['request'],
        }) for index, item in enumerate([first, *phase['successors']], 1)]
        request_path = source / 'open-phase.json'
        put(request_path, {'origin': 'LOOMMODE_PHASE_SETUP_REQUEST', 'scope_grant_ref': 'phase-grant',
                           'stages': receipts})
        target = self.root / 'PhaseInputs'
        prepare_phase(request_path, target,
                      owner_source_sha256=self.value['authorities']['owner-original']['sha256'])
        binding = json.loads((target / 'canonical-binding.json').read_bytes())
        client = open_canonical(binding)
        try:
            supervisor = client.supervisor
            engine = supervisor.host.engine
            caller = supervisor._phase_caller
            grant = caller.grant
            lease = engine._workspace_writer_lease
            adapter = engine.roles.adapter
            request = DelegationRequest.from_snapshot(supervisor.entry.query(), 'major_phase', scope_id=grant.scope_id,
                                                      authority_ref=grant.authority_ref,
                                                      authority_sha256=grant.authority_sha256)
            supervisor.start(request)

            def close_stage(conclusion):
                state = engine.state
                state.stage_closeout_ref = engine.artifacts.save('DECISION', json.dumps({'completion': conclusion}))
                state.stage_knowledge_ref = engine.artifacts.save('STAGE_KNOWLEDGE', 'Fixture Stage knowledge.')
                state.artifact_refs['STAGE_RECORD'] = [engine.artifacts.save('STAGE_RECORD', 'Fixture Stage Record.')]
                state.machine_close_ready = state.stage_closed = True
                engine.store.save(state)
                with supervisor._condition:
                    return supervisor._handoff()

            self.assertEqual(caller.reserve('prefix')[0], 1)
            caller.append('claim', 'prefix')
            ledger = caller.events()
            for stage in ('FX-A2', 'FX-A3', 'FX-A4'):
                self.assertTrue(close_stage('CONTINUE'))
                self.assertEqual(engine.state.stage_id, stage)
                self.assertTrue(grant.contains(f'{stage}-A1', stage=stage))
                self.assertFalse(grant.contains('FX-B1-A1'))
                self.assertIs(engine._workspace_writer_lease, lease)
                self.assertIs(engine.roles.adapter, adapter)
                self.assertEqual(caller.events(), ledger)
                self.assertEqual(caller.task, f'{stage}-A1')
            self.assertFalse(close_stage('GOAL_MET'))
            self.assertTrue(engine.state.scope_completion['goal_met'])
            self.assertEqual(caller.events(), ledger)
        finally:
            client.owner.close()

    def test_host_audited_incomplete_tasks_resolve_only_through_covered_followup(self):
        from unittest.mock import Mock
        from loommode.workflow.checkpoints import _resolve_bounded_followups

        records = {}
        artifacts = Mock(spec=['read_json', 'assert_task_reference'])
        artifacts.read_json.side_effect = records.__getitem__
        refs = {kind: [] for kind in ('HOST_REPORT_OUTPUT_BINDING', 'DECISION_HANDOFF', 'DECISION_MEDIATION_RESULT')}
        rows, entries = {}, []
        for task, parent, path in [('A1', None, 'frontier.md'), ('A2', 'A1', 'experiments.py')]:
            binding = {'intent_ref': task + '-intent', 'task_id': task, 'scope': [path]}
            records[task + '-out'] = {
                'origin': 'HOST_ROLE_OUTPUT', 'activity': 'EXECUTOR_IMPLEMENT', 'task_id': task,
                'result': {'action': 'HUMAN_REQUIRED'},
                'invocation': {'host_execution_evidence': {
                    'origin': 'HOST_EXECUTOR_EXECUTION_EVIDENCE', 'binding': binding,
                    'policy_json': json.dumps({'binding': binding, 'workspace': 'fixture',
                                               'native_shell_available_for_implementation': False,
                                               'executor_only_replace_file': True, 'writable_paths': [path]}),
                    'adapter_receipt': {'success': True, 'terminal_status': 'completed',
                                        'tool_audit': [{'operation': 'replace_file', 'target': path,
                                                        'workspace': 'fixture', 'result': 'success'}]},
                }},
            }
            records[task + '-failure'] = records[task + '-out']['result']
            for kind, suffix, value in [
                ('HOST_REPORT_OUTPUT_BINDING', '-binding', {'origin': 'HOST_REPORT_OUTPUT_BINDING',
                 'report_result_ref': task + '-failure', 'role_output_ref': task + '-out'}),
                ('DECISION_HANDOFF', '-handoff', {'origin': 'HOST_INTERNAL_ESCALATION',
                 'origin_activity': 'EXECUTOR_IMPLEMENT', 'category': 'INTERNAL_FINDING',
                 'permissions_expanded': False, 'original_result_ref': task + '-failure'}),
                ('DECISION_MEDIATION_RESULT', '-decision', {'action': 'MEDIATION_READY',
                 'mediation': {'outcome': 'FOLLOWUP_DECOMPOSITION', 'handoff_ref': task + '-handoff'}}),
            ]:
                records[task + suffix] = value
                refs[kind].append(task + suffix)
            rows[task] = {'relationship': ({'kind': 'FOLLOWUP', 'parent_task_id': parent,
                           'parent_ref': parent + '-report'} if parent else None),
                          'intent_ref': task + '-intent', 'closure_required': True, 'acceptance_refs': [],
                          'checkpoint_ref': None, 'failure_refs': [task + '-failure'],
                          'evidence_refs': [task + '-report']}
        for child, parent in [('A2', 'A1'), ('A3', 'A2')]:
            entries.append(('TASK_INTENT', None, child, None,
                            {'authority_refs': [parent + '-report', parent + '-decision']}))
        rows['A3'] = {'checkpoint_ref': 'checkpoint', 'relationship': {'kind': 'FOLLOWUP',
                      'parent_task_id': 'A2', 'parent_ref': 'A2-report'}}
        checkpoint = {'origin': 'HOST_COMMIT_RECEIPT', 'receipt': {'final_status': '',
                       'staged_files': ['frontier.md', 'experiments.py']}}
        records['checkpoint'] = checkpoint

        verified = copy.deepcopy(rows)
        _resolve_bounded_followups(artifacts, verified, entries, refs)
        self.assertEqual([verified[task]['disposition'] for task in ('A1', 'A2')],
                         ['RESOLVED_BY_FOLLOWUP', 'RESOLVED_BY_FOLLOWUP'])
        self.assertIsNone(verified['A1']['checkpoint_ref'])
        checkpoint['receipt']['staged_files'] = ['frontier.md']
        _resolve_bounded_followups(artifacts, rows, entries, refs)
        self.assertTrue(rows['A1']['closure_required'])
        self.assertTrue(rows['A2']['closure_required'])

    def test_correlated_read_only_result_review_overload_uses_one_fresh_accounted_invocation(self):
        from dataclasses import replace
        from unittest.mock import Mock
        from loommode.codex.adapter import AdapterTurnResult
        from loommode.codex.errors import ErrorCategory, ErrorRecord
        from loommode.roles.contracts import result_schema
        from loommode.roles.runtime import run_handoff
        from loommode.tools.runtime import ToolProfile
        from loommode.workflow.errors import ReadOnlyHandoffUnavailable
        from loommode.workflow.transitions import Node
        from tests.workflow_support import response

        unavailable = AdapterTurnResult(False, 'thread', 'failed-turn', 'failed', None, (), (), 1,
                    ErrorRecord(ErrorCategory.TURN_FAILED, 'capacity', details={
                        'status': 'failed', 'turn_error': {'codexErrorInfo': 'serverOverloaded'}}), ())
        node = Node.PROMOTER_RESULT_REVIEW
        state = {'project': 'FX', 'stage_id': 'FX-A1', 'task_id': 'FX-A1-A1'}
        kwargs = {'thread_id': 'thread', 'model': 'fixture', 'reasoning_effort': 'low',
                  'tool_profile': ToolProfile.READ_ONLY_REVIEW, 'output_schema': result_schema(node, state)}
        def ready(**kwargs):
            value = kwargs['result_validator'](json.dumps(response(node, 'REQUEST_INDEPENDENT_REVIEW')))
            return replace(unavailable, success=True, turn_id='completed-turn', terminal_status='completed',
                           structured_result=value, error=None)
        adapter = Mock()
        adapter.last_safe_observation = {'stage': 'terminal_publication', 'terminal_status': 'failed',
                                         'thread_correlated': True, 'turn_correlated': True}
        turns = [None, ready]
        def call(**kwargs):
            handler = turns.pop(0)
            return unavailable if handler is None else handler(**kwargs)
        adapter.run_turn.side_effect = call
        with patch('loommode.roles.runtime.sleep'):
            reply = run_handoff(adapter, node=node, state=state, **kwargs)
        self.assertEqual(adapter.run_turn.call_count, 2)
        self.assertEqual(reply.metadata['host_read_only_retry']['first_turn_id'], 'failed-turn')

        adapter.reset_mock()
        adapter.run_turn.side_effect = [unavailable, replace(unavailable, turn_id='second-failed-turn')]
        with patch('loommode.roles.runtime.sleep'), self.assertRaises(ReadOnlyHandoffUnavailable) as exhausted:
            run_handoff(adapter, node=node, state=state, **kwargs)
        self.assertEqual(adapter.run_turn.call_count, 2)
        self.assertEqual(exhausted.exception.prior_retry['first_turn_id'], 'failed-turn')
        self.assertEqual(exhausted.exception.safe_observation['provider_terminal']['category'], 'serverOverloaded')

        adapter.reset_mock()
        adapter.run_turn.side_effect = [replace(unavailable, tool_audit=(Mock(tool='loommode_read_file'),))]
        with patch('loommode.roles.runtime.sleep'), self.assertRaisesRegex(WorkflowError, 'Adapter invocation failed'):
            run_handoff(adapter, node=node, state=state, **kwargs)
        self.assertEqual(adapter.run_turn.call_count, 1)

        adapter.reset_mock()
        adapter.run_turn.side_effect = [replace(unavailable, error=ErrorRecord(ErrorCategory.TURN_FAILED,
            'capacity', details={'status': 'failed', 'turn_error': {'codexErrorInfo': 'usageLimitExceeded'}}))]
        with patch('loommode.roles.runtime.sleep'), self.assertRaises(WorkflowError) as failure:
            run_handoff(adapter, node=node, state=state, **kwargs)
        self.assertEqual(adapter.run_turn.call_count, 1)
        self.assertEqual(failure.exception.safe_observation['provider_terminal']['category'], 'usageLimitExceeded')

    @staticmethod
    def followup_grant(workspace):
        return {'origin': 'OWNER_SCOPE_GRANT', 'scope': 'STAGE', 'scope_id': 'FX-A1',
                'project': 'FX', 'workspace': str(workspace.resolve()), 'major_phase': 'FX-A',
                'stage_ids': ['FX-A1'], 'series_ids': [], 'task_ids': [], 'relationships': {}}

    def test_bootstrap_assembles_only_explicit_pinned_followup_provider(self):
        from types import SimpleNamespace
        from tests.test_caller_verification import caller_inputs

        self.value['followup_scope_grant_ref'] = 'followups'
        self.save()
        with self.assertRaisesRegex(WorkflowError, 'original Caller verification'):
            self.inspect()
        caller, _, put = caller_inputs(self.root, self.workspace,
                                       SimpleNamespace(writable_paths=('example.py',)), task='FX-A1-A1')
        put('followups', self.followup_grant(self.workspace))
        self.value['caller_verification_ref'] = caller['caller_verification_ref']
        self.value['authorities'].update(caller['authorities'])
        self.save()
        factory = self.root / 'Inputs/factory.py'
        factory.write_text('# pinned test assembly\n', encoding='utf-8')
        binding = validate_binding({'schema_version': 1, 'project': 'FX', 'stage_id': 'FX-A1',
            'workspace': str(self.workspace), 'stage_authorization_ref': 'owner',
            'stage_authorization_sha256': sha(self.authority), 'decision_role': 'Decision',
            'grants': self.value['grants'],
            'runtime': {'kind': 'development', 'source_root': str(Path(__file__).resolve().parents[1] / 'src'),
                        'approval_ref': 'synthetic followup assembly'},
            'factory': {'path': str(factory), 'sha256': sha(factory)}})
        lease = WorkspaceLease(self.workspace)
        self.assertTrue(lease.acquire())
        self.addCleanup(lease.release)
        supervisor = create_host(self.config, expected_sha256=sha(self.config),
                                 canonical_context=CanonicalFactoryContext(binding, lease))
        self.addCleanup(supervisor.close)
        engine = supervisor.host.engine
        self.assertEqual(engine.executor.policy_provider, engine.caller_verification.followup_policy)
        self.assertIn('followups', engine.scope_grants)
        with self.assertRaisesRegex(WorkflowError, 'registered current Intent'):
            engine.executor._task_policy('FX-A1-A1-F1')
        self.assertIs(engine.executor._task_policy('FX-A1-A1'), engine.executor.task_policies['FX-A1-A1'])

    def test_local_checkpoint_opt_in_requires_exact_task_policy(self):
        root_task = 'FX-A1-A1'
        self.value['policy'].update(stageable=['example.py'],
                                    commit_messages=[f'[{root_task}] Save approved checkpoint'],
                                    allow_no_dev_change=True)
        self.value['task_policies'][root_task] = copy.deepcopy(self.value['policy'])
        self.save()
        with self.assertRaisesRegex(WorkflowError, 'explicit local Git authorization'):
            self.inspect()
        self.value['grants'].update(allow_progress=True, local_commit_authorized=True)
        self.save()
        approved = self.inspect()['task_policies'][root_task]
        self.assertEqual(approved.stageable_paths, ('example.py',))
        self.assertTrue(approved.allow_no_dev_change)
        wrong = '[FX-A1-A9] Wrong Task'
        self.value['policy']['commit_messages'] = [wrong]
        self.value['task_policies'][root_task]['commit_messages'] = [wrong]
        self.save()
        with self.assertRaisesRegex(WorkflowError, 'Task-specific message'):
            self.inspect()

    def test_followup_reaches_native_seal_and_claim_on_original_caller_pool(self):
        self.exercise_followup(verification_checkpoint=False)

    def test_verification_followup_closes_without_gaining_git_or_file_edits(self):
        self.exercise_followup(verification_checkpoint=True)

    def exercise_followup(self, *, verification_checkpoint):
        from loommode.host.bootstrap import CallerVerification
        from loommode.workflow.checkpoints import verify_saved_no_commit
        from loommode.workflow.governance import ScopeGrant
        from loommode.workflow.transitions import Node
        from tests.test_agent_test_package import AgentTestPackageTests
        from tests.test_caller_verification import supplied
        from tests.test_no_dev_change import ClaimingAdapter
        from tests.workflow_support import normal_script, PASS_EVIDENCE, response

        caller_fixture = AgentTestPackageTests()
        self.addCleanup(caller_fixture.doCleanups)
        fixture, caller, original_transport = caller_fixture.caller_scene()
        engine = fixture.scene.engine
        config = caller.config
        config['followup_scope_grant_ref'] = 'followups'
        if verification_checkpoint:
            config['followup_verification_checkpoint'] = True
        fixture.source_put('followups', self.followup_grant(fixture.scene.repo))
        engine.authority.update(fixture.sources)
        engine.scope_grants['followups'] = ScopeGrant.from_authority('followups', fixture.sources['followups'])
        verification = CallerVerification(config, engine.authority, engine.executor.task_policies)
        verification.followup_engine = engine
        engine.caller_verification = engine.roles.caller_verification = verification
        engine.executor.policy_provider = verification.followup_policy
        parent, child = 'FX-A1-A0', 'FX-A1-A0-F1'

        fixture.host.advance(1)
        self.assertEqual(engine.state.current_node, 'EXECUTOR_REPORT_READY')
        report = engine.state.latest_execution_report_ref
        fixture.host.advance(5)
        self.assertEqual(engine.state.current_node, 'TASK_SELECTION')
        self.assertIn(parent, engine.state.task_checkpoint_refs)
        parent_git = fixture.scene.git_facts()

        script = normal_script()[2:7]
        script[0][1]['intent'].update(task_id=child, relationship={
            'kind': 'FOLLOWUP', 'parent_task_id': parent, 'parent_ref': report,
            'reason': 'Consume the registered predecessor report.'})
        script[0][1]['intent']['authority_refs'] += ['approved-resources', 'resource-supplement', report]
        fixture.scene.adapter.script[:0] = script
        fixture.host.advance(4)
        self.assertEqual(engine.state.task_id, child)
        self.assertNotIn(child, engine.executor.task_policies)
        self.assertEqual(engine.executor._task_policy(child).writable_paths, ('calc.py',))
        state = engine.state
        checkpoint = state.task_checkpoint_refs.pop(parent)
        with self.assertRaisesRegex(WorkflowError, 'checkpointed predecessor'):
            verification.task_scope(child)
        state.task_checkpoint_refs[parent] = checkpoint
        self.assertEqual(engine._allowance_totals(state)['implementation'], 1)

        adapter = fixture.scene.adapter
        adapter.run_required_test = True

        def transport(**kwargs):
            if '\nACTIVITY: EXECUTOR_IMPLEMENT\n' in kwargs['prompt']:
                return ClaimingAdapter.run_turn(adapter, **kwargs)
            return original_transport(**kwargs)

        adapter.run_turn = lambda **kwargs: caller.run_turn(transport, **kwargs)
        fixture.host.advance(1)
        self.assertEqual(engine.state.current_node, Node.EXECUTOR_REPORT_READY.value)
        self.assertEqual(engine._allowance_totals(engine.state)['implementation'], 2)
        calls = fixture.executor_calls()
        self.assertEqual(len(calls), 2)
        self.assertEqual(supplied(calls[-1]['prompt'])[report], engine.artifacts.read(report))
        admissions = [engine.artifacts.read_json(ref)
                      for ref in engine.state.artifact_refs['HOST_NATIVE_EXECUTOR_ADMISSION']]
        self.assertNotIn('verified_followup', admissions[0])
        child_admission = admissions[1]
        evidence = child_admission['verified_followup']
        self.assertEqual(child_admission['task_id'], child)
        self.assertEqual(evidence['allowance_family'], parent)
        self.assertEqual(evidence['predecessor_report_ref'], report)
        self.assertEqual(evidence['predecessor_checkpoint_ref'], checkpoint)
        self.assertEqual(evidence['parent_grant'], engine.scope_grants['followups'].as_dict())
        self.assertEqual(evidence['stage_grant'], engine.grant().as_dict())
        self.assertEqual(evidence['writable_paths'], ['calc.py'])
        self.assertIs(evidence['local_commit_inherited'], False)
        with self.assertRaisesRegex(WorkflowError, 'exact predecessor report'):
            verification.followup_dispatch_evidence(child, {report: 'unrelated content'})
        rows = caller.events()
        reserves = [row for row in rows if row['kind'] == 'reserve']
        native = [row for row in reserves if 'native_request' in row]
        self.assertEqual([row['native_request']['binding']['task_id'] for row in native], [parent, child])
        self.assertEqual([row['ordinal'] for row in reserves], list(range(1, len(reserves) + 1)))
        child_rows = [row['kind'] for row in rows if row['reservation_id'] == native[-1]['reservation_id']]
        self.assertEqual(child_rows, ['reserve', 'seal', 'claim'])
        with self.assertRaisesRegex(WorkflowError, 'already claimed'):
            caller.run_turn(transport, **calls[-1])
        self.assertEqual(rows, caller.events())

        if verification_checkpoint:
            self.assertTrue(evidence['verification_only_checkpoint'])
            runtime = adapter.runtimes[engine.executor.main_context]
            self.assertNotIn('loommode_replace_file', {tool['name'] for tool in runtime.dynamic_tools()})
            fixture.scene.adapter.script.insert(0, (Node.PROMOTER_RESULT_REVIEW,
                                                     response(Node.PROMOTER_RESULT_REVIEW, 'TASK_ACCEPTED',
                                                              evidence=PASS_EVIDENCE)))
            fixture.host.advance(5)
            self.assertEqual(engine.state.current_node, Node.TASK_SELECTION.value)
            self.assertEqual(fixture.scene.git_facts(), parent_git)
            self.assertIsNone(engine.state.commit_receipt)
            child_proof = engine.artifacts.read_json(engine.state.task_checkpoint_refs[child])['evidence']
            self.assertEqual(child_proof['schema_version'], 2)
            self.assertEqual(child_proof['policy']['stageable_paths'], [])
            self.assertEqual(child_proof['policy']['commit_messages'], [])
            self.assertEqual(child_proof['policy']['verification_checkpoint']['predecessor_report_ref'], report)
            stale_tool = runtime.handle_call({'tool': 'loommode_replace_file', 'arguments': {
                'path': 'calc.py', 'expected': 'return left + right', 'replacement': 'return left - right'}})
            self.assertFalse(stale_tool['success'])
            self.assertIn('verification checkpoints deny file replacement', stale_tool['output']['error']['message'])
            self.assertEqual(fixture.scene.git_facts(), parent_git)
            wrong_proof = copy.deepcopy(child_proof)
            wrong_proof['policy']['verification_checkpoint']['predecessor_report_ref'] = 'changed predecessor'
            with self.assertRaisesRegex(WorkflowError, 'actual parent and granted followup'):
                verify_saved_no_commit(engine.artifacts, wrong_proof, project='FX', stage_id='FX-A1',
                                       task_id=child, workspace=fixture.scene.repo, authority=engine.authority)

    def test_config_and_required_file_drift_rejected(self):
        old = sha(self.config)
        self.config.write_bytes(self.config.read_bytes() + b' ')
        with self.assertRaises(WorkflowError):
            inspect_config(self.config, expected_sha256=old)
        for path in (self.authority, Path(self.roles['Promoter']['path'])):
            raw = path.read_bytes()
            path.write_bytes(raw + b'changed')
            with self.assertRaises(WorkflowError):
                self.inspect()
            path.write_bytes(raw)

    def test_existing_state_and_registry_are_not_opened_or_replaced(self):
        state = StateStore(self.root / 'Runtime', 'FX', 'FX-A1').path
        state.parent.mkdir(parents=True)
        for path in (state, self.root / 'Runtime' / 'contexts.json'):
            path.write_bytes(b'protected deliberately invalid old data')
            with self.assertRaises(WorkflowError):
                self.inspect()
            self.assertEqual(path.read_bytes(), b'protected deliberately invalid old data')
            path.unlink()

    def test_occupied_records_tuple_refused(self):
        path = self.root / 'Records/Process/Reports/FX/A/A1/old.md'
        path.parent.mkdir(parents=True)
        path.write_text('protected history', encoding='utf-8')
        with self.assertRaises(WorkflowError):
            self.inspect()
        self.assertEqual(path.read_text(), 'protected history')

    def test_git_escape_and_task_policy_expansion_refused(self):
        for change in ('git', 'escape', 'task'):
            original = copy.deepcopy(self.value)
            if change == 'git':
                self.value['policy']['readable'].append('.git/config')
                self.value['policy']['writable'].append('.git/config')
            elif change == 'escape':
                self.value['policy']['readable'].append('../outside')
            else:
                self.value['task_policies']['FX-A1-A1']['readable'].append('another.py')
            self.save()
            with self.assertRaises((WorkflowError, LoomModeError)):
                self.inspect()
            self.value = original
        self.save()

    def test_store_overlap_tuple_and_git_grant_refused(self):
        for change in ('overlap', 'tuple', 'commit'):
            original = copy.deepcopy(self.value)
            if change == 'overlap':
                self.value['records_root'] = str(self.workspace)
            elif change == 'tuple':
                self.value['records_tuple'][2] = 'A2'
            else:
                self.value['grants']['local_commit_authorized'] = True
            self.save()
            with self.assertRaises(WorkflowError):
                self.inspect()
            self.value = original
        self.save()

    def test_no_private_instance_is_needed_and_optional_native_is_closed(self):
        from loommode.host.managed_native import ManagedNativeHost
        self.inspect()
        with self.assertRaisesRegex(WorkflowError, 'explicit pinned'):
            ManagedNativeHost.from_trusted_config(None)
        with self.assertRaisesRegex(WorkflowError, 'explicit pinned'):
            ManagedNativeHost(None).check(None, None, None)

    def test_named_credential_input_refused_without_opening_its_body(self):
        path = self.root / 'Inputs/auth.json'
        path.write_bytes(b'protected synthetic credential sentinel')
        self.value['authorities']['owner'] = {'path': str(path), 'sha256': sha(path)}
        self.save()
        with self.assertRaisesRegex(WorkflowError, 'credential'):
            self.inspect()
        self.assertEqual(path.read_bytes(), b'protected synthetic credential sentinel')

    def test_explicit_connection_requires_matching_progress_authorization(self):
        self.value['codex']['connect_on_assembly'] = True
        self.save()
        with self.assertRaisesRegex(WorkflowError, 'progress authorization'):
            self.inspect()

    def test_explicit_connection_occurs_after_original_lease_registration(self):
        from loommode.codex.adapter import ThinCodexAdapter
        self.value['codex']['connect_on_assembly'] = True
        self.value['grants']['allow_progress'] = True
        self.save()
        contexts = []
        original = CanonicalFactoryContext.register_host
        def register(context, host):
            value = original(context, host)
            contexts.append(context)
            return value
        def connect(adapter):
            self.assertTrue(contexts)
            context = contexts[-1]
            self.assertIs(context.host.host.engine.roles.adapter, adapter)
            self.assertTrue(context.writer_lease.held)
            self.assertIs(context.writer_lease.owner, context.host.host.engine)
            return {'synthetic': True, 'model_calls': 0}
        with patch.object(CanonicalFactoryContext, 'register_host', register), patch.object(ThinCodexAdapter, 'connect', connect):
            self.test_actual_canonical_context_retains_original_lease_no_connection()

    def test_connection_failure_uses_canonical_cleanup_before_writer_release(self):
        from loommode.codex.adapter import ThinCodexAdapter
        from loommode.host.canonical import open_canonical
        self.value['codex']['connect_on_assembly'] = True
        self.value['grants']['allow_progress'] = True
        self.save()
        factory = self.root / 'Inputs/factory.py'
        factory.write_text('# replaced by explicit test call to the public factory\n', encoding='utf-8')
        binding = {'schema_version': 1, 'project': 'FX', 'stage_id': 'FX-A1',
            'workspace': str(self.workspace), 'stage_authorization_ref': 'owner',
            'stage_authorization_sha256': hashlib.sha256(self.authority.read_text(encoding='utf-8').encode()).hexdigest(),
            'decision_role': 'Decision', 'grants': self.value['grants'],
            'runtime': {'kind': 'development', 'source_root': str(Path(__file__).resolve().parents[1] / 'src'),
                        'approval_ref': 'synthetic connection-failure cleanup test'},
            'factory': {'path': str(factory), 'sha256': sha(factory)}}
        registered = []
        def load(binding, context):
            try:
                return create_host(self.config, expected_sha256=sha(self.config), canonical_context=context)
            finally:
                registered.append(context)
        with patch('loommode.host.canonical._load_factory', load), patch.object(
                ThinCodexAdapter, 'connect', side_effect=RuntimeError('synthetic connection failure')):
            with self.assertRaisesRegex(RuntimeError, 'synthetic connection failure'):
                open_canonical(binding)
        self.assertTrue(registered)
        self.assertIsNotNone(registered[0].host)
        self.assertTrue(registered[0].host.host.engine.roles.adapter._closed)
        self.assertFalse(registered[0].writer_lease.held)
        probe = WorkspaceLease(self.workspace)
        self.assertTrue(probe.acquire())
        probe.release()

    def test_writer_waits_for_byte_after_concurrent_exclusive_create(self):
        lease = WorkspaceLease(self.workspace)
        lock = lease.directory / 'writer.lock'
        open_path = Path.open

        def competing_create(path, mode='r', *args, **kwargs):
            if path == lock and mode == 'xb':
                with open_path(path, mode):
                    pass
                raise FileExistsError(path)
            return open_path(path, mode, *args, **kwargs)

        def publish_writer_byte(_delay):
            self.assertEqual(lock.stat().st_size, 0)
            lock.write_bytes(b'L')

        try:
            with patch.object(Path, 'open', competing_create), patch(
                    'loommode.host.ownership.time.sleep', side_effect=publish_writer_byte):
                self.assertTrue(lease.acquire())
        finally:
            lease.release()

    def test_actual_canonical_context_retains_original_lease_no_connection(self):
        factory = self.root / 'Inputs/factory.py'
        factory.write_text('# offline assembly sentinel\n', encoding='utf-8')
        source = Path(__file__).resolve().parents[1] / 'src'
        binding = validate_binding({'schema_version': 1, 'project': 'FX', 'stage_id': 'FX-A1',
            'workspace': str(self.workspace), 'stage_authorization_ref': 'owner',
            'stage_authorization_sha256': hashlib.sha256(self.authority.read_text(encoding='utf-8').encode()).hexdigest(),
            'decision_role': 'Decision', 'grants': self.value['grants'],
            'runtime': {'kind': 'development', 'source_root': str(source), 'approval_ref': 'synthetic offline test'},
            'factory': {'path': str(factory), 'sha256': sha(factory)}})
        lease = WorkspaceLease(self.workspace)
        self.assertTrue(lease.acquire())
        host = None
        try:
            context = CanonicalFactoryContext(binding, lease)
            host = create_host(self.config, expected_sha256=sha(self.config), canonical_context=context)
            _check_host(host, binding)
            engine = host.host.engine
            self.assertIs(engine._workspace_writer_lease, lease)
            self.assertIs(host._workspace_lease, lease)
            self.assertEqual(engine.state.current_node, 'STAGE_START')
            self.assertIsNone(engine.roles.adapter.client.process)
            self.assertIsNone(engine.roles.model_router)
            self.assertIsNone(engine.executor.model_router)
            self.assertEqual(engine.executor.implementation_config.backend, 'codex_app_server')
        finally:
            if host is not None:
                host.close()
            lease.release()


class PublicWorkSetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='loommode-work-set-')
        self.root = Path(self.temp.name)
        (self.root / 'src/loommode').mkdir(parents=True)
        self.paths = ['src/loommode/__init__.py', 'src/loommode/module.py', 'src/loommode_binding.py']
        for name in self.paths:
            (self.root / name).write_text('# synthetic public asset\n', encoding='utf-8')
        self.spec = self.root / 'set.json'
        self.save(self.paths)

    def tearDown(self):
        self.temp.cleanup()

    def save(self, names):
        self.spec.write_text(json.dumps({'format': 'LOOMMODE_NON_RELEASE_WORK_SET_V1',
            'files': [{'source': n, 'target': n} for n in names]}), encoding='utf-8')

    def test_missing_production_module_refused_before_output(self):
        from tools.loommode_work_package import build
        self.save(self.paths[:1] + self.paths[2:])
        with self.assertRaisesRegex(ValueError, 'closure'):
            build(self.root, self.spec, self.root / 'output')
        self.assertFalse((self.root / 'output').exists())

    def test_private_payload_signature_refused_before_output(self):
        from tools.loommode_work_package import build
        (self.root / self.paths[1]).write_text("path = 'C:/Users/synthetic_private/secret'\n", encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'private'):
            build(self.root, self.spec, self.root / 'output')
        self.assertFalse((self.root / 'output').exists())

    def test_non_release_inventory_and_existing_output_preservation(self):
        from tools.loommode_work_package import build
        target = self.root / 'output'
        facts = build(self.root, self.spec, target)
        self.assertFalse(facts['release'])
        self.assertFalse((target / 'release.json').exists())
        before = (target / 'NON_RELEASE_INVENTORY.json').read_bytes()
        with self.assertRaises(FileExistsError):
            build(self.root, self.spec, target)
        self.assertEqual(before, (target / 'NON_RELEASE_INVENTORY.json').read_bytes())


if __name__ == '__main__':
    unittest.main()
