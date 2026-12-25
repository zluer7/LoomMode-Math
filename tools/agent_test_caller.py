"""Finite caller activated only by a reviewed pinned factory.

No authorization or notice attestation is generated here. The later operator
supplies original Owner/resource/preparation pins and the live relay capture.
Append-only accounting never refunds or resumes a failed/unknown reservation.
"""
import copy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time
from threading import RLock
from uuid import uuid4

from loommode.codex.app_server import read_account_usage
from loommode.host.bootstrap import _output_path, _pinned, inspect_config
from loommode.workflow.errors import WorkflowError


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def publish(path, value):
    path = Path(path)
    _output_path(path.parent, path)
    raw = value.encode('utf-8') if isinstance(value, str) else (
        json.dumps(value, sort_keys=True, indent=2) + '\n').encode()
    with path.open('xb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    return {'path': str(path), 'sha256': hashlib.sha256(raw).hexdigest()}


class OneTaskCaller:
    def __init__(self, host, *, config, request_pin, directory, restart=None, phase_identity=None):
        self.host = host
        self.directory = Path(directory)
        self.lock = RLock()
        self._event_count, self._head, self._identity_pin = 0, None, None
        self._select_stage(config, request_pin)
        expiry = host.engine.caller_verification.expiry(self.resource)
        self.monotonic_deadline = (None if expiry is None else
                                   time.monotonic() + (expiry - datetime.now(timezone.utc)).total_seconds())
        self.check()
        _output_path(self.directory.parent, self.directory)
        original = phase_identity if phase_identity is not None else {
            'origin': 'ONE_TASK_CALLER_ACCOUNTING', **self.identity,
            'resource_pin': self.resource_pin, 'request_pin': request_pin}
        path = self.directory / 'identity.json'
        if restart is None:
            # Existing spend/unknown state is never silently loaded or reset.
            self.directory.mkdir()
            self._identity_pin = publish(path, original)
        else:
            self._identity_pin = {'path': str(path), 'sha256': restart['identity_sha256']}
            if json.loads(_pinned(self._identity_pin)[1]) != original:
                raise WorkflowError('original Caller accounting identity changed')
            self._head, self._event_count = restart['ledger_head'], restart['ledger_count']
            self._checkpoint_rows()

    def _select_stage(self, config, request_pin):
        verification = self.host.engine.caller_verification
        if verification is None or len(config['task_policies']) != 1:
            raise WorkflowError('one current Task and original Caller verification required')
        resource, _ = verification._check(self.host.engine.authority)
        self.config = config
        self.request_pin = request_pin
        self.request_raw = _pinned(request_pin)[1]
        self.task = next(iter(config['task_policies']))
        self.caller_id = verification._input['caller_id']
        self.identity = {k: config[k] for k in ('project', 'stage_id', 'workspace')}
        self.identity.update(task_id=self.task, caller_id=self.caller_id)
        self.resource_pin = config['authorities'][verification._input['resource_ref']]
        self.resource = copy.deepcopy(resource)

    def _checkpoint_rows(self):
        reservations = {}
        for row in self.events():
            reservation = row['reservation_id']
            actions = reservations.setdefault(reservation, [])
            actions.append(row['kind'])
            if actions == ['reserve'] and row['ordinal'] != len(reservations):
                raise WorkflowError('checkpoint Caller reservation ordinal changed')
        if not reservations or any(actions not in (['reserve', 'claim'], ['reserve', 'seal', 'claim'])
                                   for actions in reservations.values()):
            raise WorkflowError('checkpoint Caller has incomplete or ambiguous reservations')
        return {'identity_sha256': self._identity_pin['sha256'], 'ledger_head': self._head,
                'ledger_count': self._event_count}

    def checkpoint_snapshot(self, *, check_live=True):
        if check_live:
            self.check()
        _pinned(self._identity_pin)
        relay = self.host.engine.caller_relay_verification
        return {**self._checkpoint_rows(), 'relay': relay.checkpoint_snapshot(check_live=check_live) if relay else None}

    def check(self, *, closed_stage=False):
        engine = self.host.engine
        if (engine.state.project != self.identity['project']
                or engine.state.stage_id != self.identity['stage_id']):
            raise WorkflowError('single-Stage caller cannot authorize the active Stage')
        if self._identity_pin is not None:
            _pinned(self._identity_pin)
        for reference in self.config['authorities'].values():
            _pinned(reference)
        if _pinned(self.request_pin)[1] != self.request_raw:
            raise WorkflowError('original setup request changed')
        current, _ = engine.caller_verification._check(engine.authority)
        if current != self.resource or any(current[k] != v for k, v in self.identity.items()):
            raise WorkflowError('caller original resource binding changed')
        if self.monotonic_deadline is not None and time.monotonic() >= self.monotonic_deadline:
            raise WorkflowError('caller explicit authorization expired')
        engine.grant()
        if self.host.stop_requested or (engine.state.stage_closed and not closed_stage):
            raise WorkflowError('caller cannot dispatch after an actual stop/Stage close')
        lease = getattr(engine, '_workspace_writer_lease', None)
        if lease is None or not lease.held or lease.owner is not engine:
            raise WorkflowError('caller lost original Writer ownership')
        return current

    def events(self):
        _output_path(self.directory.parent, self.directory)
        rows = []
        previous = None
        names = sorted(self.directory.glob('event-*.json'))
        for ordinal, path in enumerate(names, 1):
            if path.name != 'event-%06d.json' % ordinal:
                raise WorkflowError('caller accounting sequence missing/conflicting; no replay')
            _output_path(self.directory, path)
            value = json.loads(path.read_text(encoding='utf-8'))
            if value.get('previous') != previous or value.get('sequence') != ordinal:
                raise WorkflowError('caller accounting chain changed; no replay')
            rows.append(value)
            previous = hashlib.sha256(path.read_bytes()).hexdigest()
        if len(rows) != self._event_count or previous != self._head:
            raise WorkflowError('caller accounting head removed/changed; no replay')
        return rows

    def append(self, kind, reservation_id, **fields):
        rows = self.events()
        previous = None if not rows else hashlib.sha256(
            (self.directory / ('event-%06d.json' % len(rows))).read_bytes()).hexdigest()
        value = {'sequence': len(rows) + 1, 'previous': previous, 'kind': kind,
                 'reservation_id': reservation_id, 'at_utc': datetime.now(timezone.utc).isoformat(), **fields}
        pin = publish(self.directory / ('event-%06d.json' % (len(rows) + 1)), value)
        self._event_count += 1
        self._head = pin['sha256']
        return pin

    def reserve(self, reservation_id, **fields):
        resource = self.check()
        rows = self.events()
        if any(row['reservation_id'] == reservation_id for row in rows):
            raise WorkflowError('reservation identity cannot be reused')
        ordinal = sum(row['kind'] == 'reserve' for row in rows) + 1
        limit = resource['limits'].get('max_run_turns')
        if limit is not None and ordinal > limit:
            raise WorkflowError('caller actual finite call allowance exhausted')
        pin = self.append('reserve', reservation_id, ordinal=ordinal, **fields)
        return ordinal, pin

    def context(self, reference):
        adapter = self.host.engine.roles.adapter
        record = adapter.registry.get(reference)
        if (record.owner_id != adapter.owner_id or record.thread_id != reference
                or str(Path(record.workspace).resolve()) != self.identity['workspace']
                or record.resource_state.value not in {'ACTIVE', 'RETAINED'}):
            raise WorkflowError('caller Context/owner/workspace is not current')
        if adapter.runtime_metadata().get('auth_mode') != 'chatgpt':
            raise WorkflowError('caller requires existing ordinary subscription route')
        return adapter

    def _check_native_binding(self, request):
        engine = self.host.engine
        task = engine.state.task_id
        expected = {**self.identity, 'task_id': task}
        binding = request['binding']
        if (not task or any(binding.get(k) != v for k, v in expected.items())
                or binding.get('scope') != engine.caller_verification.task_scope(task)
                or binding.get('purpose') != 'development' or binding.get('phase') != 'IMPLEMENTATION'
                or request['valid_until_utc'] != self.resource.get('valid_until_utc')
                or request['deadline_seconds'] != self.resource['limits'].get('per_turn_seconds')):
            raise WorkflowError('native callback request differs from actual authorization')

    def reserve_native(self, request):
        with self.lock:
            self.check()
            self._check_native_binding(request)
            binding = request['binding']
            self.context(binding['context_ref'])
            _pinned(request['quota_snapshot_pin'])
            ordinal, accounting = self.reserve(request['reservation_id'], native_request=copy.deepcopy(request))
            value = {'origin': 'CALLER_NATIVE_DISPATCH_RESERVATION', 'request': request,
                     'resource_pin': self.resource_pin, 'accounting_evidence_pin': accounting,
                     'checks': {'reservation_consumed': True, 'limits_checked': True,
                                'chain_ordinal': ordinal, 'global_ordinal': ordinal,
                                'checked_at_utc': datetime.now(timezone.utc).isoformat(),
                                'valid_until_utc': self.resource.get('valid_until_utc')}}
            return publish(self.directory / (request['reservation_id'] + '-reservation.json'), value)

    def seal_native(self, expected):
        with self.lock:
            self.check()
            reservation = json.loads(_pinned(expected['reservation_pin'])[1])
            request = reservation['request']
            self._check_native_binding(request)
            identity = expected['reservation_id']
            rows = [r for r in self.events() if r['reservation_id'] == identity]
            if (len(rows) != 1 or rows[0]['kind'] != 'reserve'
                    or rows[0].get('native_request') != request or request['reservation_id'] != identity
                    or expected['context_ref'] != request['binding']['context_ref']
                    or expected['reservation_pin']['path'] != str(self.directory / (identity + '-reservation.json'))
                    or len(expected['prompt_sha256']) != 64):
                raise WorkflowError('native seal requires one original unclaimed reservation')
            self.context(expected['context_ref'])
            accounting = self.append('seal', identity, expected=copy.deepcopy(expected))
            return publish(self.directory / (identity + '-seal.json'), {**expected,
                'accounting_evidence_pin': accounting, 'reservation_still_consumed': True, 'limits_rechecked': True})

    def relay_pin(self):
        # Operator writes a capture only AFTER actually relaying current original
        # Notice/Plan/Decision. This helper never writes that attestation.
        path = self.directory.parent / self.relay_name
        if not path.exists():
            return None
        _output_path(self.directory.parent, path)
        pin = json.loads(path.read_text(encoding='utf-8'))
        _pinned(pin)
        return pin

    @property
    def relay_name(self):
        return 'notice-relay-selection.json'

    def run_turn(self, original, **kwargs):
        with self.lock:
            self.check()
            adapter = self.context(kwargs['thread_id'])
            client = adapter.client
            prompt_hash = hashlib.sha256(kwargs['prompt'].encode()).hexdigest()
            rows = self.events()
            native = [r for r in rows if r['kind'] == 'seal'
                      and r['expected']['context_ref'] == kwargs['thread_id']
                      and r['expected']['prompt_sha256'] == prompt_hash]
            if native:
                identity = native[-1]['reservation_id']
                if any(r['kind']=='claim' and r['reservation_id']==identity for r in rows):
                    raise WorkflowError('sealed dispatch already claimed; no replay')
                original_reservation = next(r for r in rows if r['kind'] == 'reserve' and r['reservation_id'] == identity)
                self._check_native_binding(original_reservation['native_request'])
                # Native preparation already consumed this reservation. Even a
                # final quota/transport failure permanently consumes its claim.
                self.append('claim',identity,context_ref=kwargs['thread_id'],prompt_sha256=prompt_hash)
            else:
                record = adapter.registry.get(kwargs['thread_id'])
                if ('\nACTIVITY: EXECUTOR_IMPLEMENT\n' in kwargs['prompt']
                        and (record.activity_metadata or {}).get('purpose') != 'REPORT_CORRECTION'):
                    raise WorkflowError('native implementation has no original sealed reservation')
                identity = uuid4().hex
            quota = read_account_usage(client)
            if (adapter.client is not client or not isinstance(quota, dict)
                    or quota.get('ordinaryUsageAllowed') is not True):
                raise WorkflowError('caller current same-client ordinary usage unavailable')
            if not native:
                self.reserve(identity, context_ref=kwargs['thread_id'], prompt_sha256=prompt_hash)
                self.append('claim', identity, context_ref=kwargs['thread_id'], prompt_sha256=prompt_hash,
                            quota_sha256=digest(quota))
            self.check()  # Failed recheck still consumes the reservation and claim.
            self.context(kwargs['thread_id'])
            if adapter.client is not client:
                raise WorkflowError('caller client changed before dispatch')
            durations = [self.resource['limits'].get('per_turn_seconds'), kwargs.get('deadline_seconds')]
            if self.monotonic_deadline is not None:
                durations.append(self.monotonic_deadline - time.monotonic())
            kwargs['deadline_seconds'] = min((value for value in durations if value is not None), default=None)
        # Single Writer/Host serializes activities; no lock held during model call.
        return original(**kwargs)


class PhaseCaller(OneTaskCaller):
    """The retained Writer and Adapter use one finite, append-only phase ledger."""

    def __init__(self, host, grant, stages):
        self.grant = grant
        self.stages = {facts['value']['stage_id']: (facts['value'], facts['caller_verification'], request)
                       for facts, request in stages}
        first = self.stages[grant.stage_ids[0]]
        self.template = stages[-1] if grant.open_ended else None
        identity = {'origin': 'PHASE_CALLER_ACCOUNTING', 'grant': grant.as_dict(),
                    'stages': {stage: {'request_pin': pin,
                                       'resource_pin': config['authorities'][verifier._input['resource_ref']]}
                               for stage, (config, verifier, pin) in self.stages.items()}}
        super().__init__(host, config=first[0], request_pin=first[2],
                         directory=Path(first[0]['runtime_root']) / 'phase-accounting',
                         phase_identity=identity)

    def check(self):
        resource = super().check()
        if self._identity_pin is not None and self.host.engine.grant() != self.grant:
            raise WorkflowError('phase Caller lost the same original broader grant')
        return resource

    def prepare_next_stage(self, stage):
        from loommode.workflow.governance import stage_tuple

        with self.lock:
            engine = self.host.engine
            lease = engine._workspace_writer_lease
            if (self.template is None or not lease.held or lease.owner is not engine
                    or not engine.state.stage_closed or self.host.stop_requested
                    or self.grant.next_stage(engine.state.stage_id) != stage
                    or engine.grant() != self.grant or stage in self.stages):
                raise WorkflowError('open continuation requires one fresh Stage under the original Writer')
            super().check(closed_stage=True)
            accounting = self._checkpoint_rows()
            template, template_request = self.template
            original = template['value']
            verifier = template['caller_verification']
            resource, preparation = verifier._check(template['authorities'])
            previous = original['stage_id']
            old_task = verifier._input['task_id']
            task = stage + old_task[len(previous):]
            cycle, group, slot = stage_tuple(stage)
            config = copy.deepcopy(original)
            config.update(stage_id=stage, records_tuple=[cycle, group, slot],
                          task_policies={task: config['task_policies'][old_task]})
            for policy in config['task_policies'].values():
                if 'commit_messages' in policy:
                    policy['commit_messages'] = [message.replace(f'[{old_task}]', f'[{task}]', 1)
                                                 for message in policy['commit_messages']]
            directory = Path(self.config['runtime_root']) / 'forward-inputs' / slot
            _output_path(Path(self.config['runtime_root']), directory)
            directory.mkdir(parents=True)
            request = publish(directory / 'request.json', {
                'origin': 'HOST_OPEN_PHASE_STAGE_REQUEST', 'stage_id': stage, 'task_id': task,
                'predecessor_stage': engine.state.stage_id, 'predecessor_closeout_ref': engine.state.stage_closeout_ref,
                'template_request': template_request, 'grant': self.grant.as_dict(), 'accounting': accounting,
            })
            pins = config['authorities']
            ref = config['stage_authorization_ref']
            pins[ref] = publish(directory / 'authority.md', template['authorities'][ref].replace(previous, stage))
            res_ref = verifier._input['resource_ref']
            prep_ref = verifier._input['preparation_ref']
            pins[res_ref] = publish(directory / 'resource.json', {**resource, 'stage_id': stage, 'task_id': task})
            pins[prep_ref] = publish(directory / 'preparation.json', {
                **preparation, 'stage_id': stage, 'task_id': task,
                'pins': {**preparation['pins'], 'setup-request': request, 'stage-template-request': template_request},
            })
            pins[verifier._ref] = publish(directory / 'caller.json', {
                **verifier._input, 'stage_id': stage, 'task_id': task,
            })
            if research_ref := config.get('public_math_research_ref'):
                research = json.loads(template['authorities'][research_ref])
                pins[research_ref] = publish(directory / 'research.json', {**research, 'stage_id': stage})
            pin = publish(directory / 'bootstrap.json', config)
            facts = inspect_config(pin['path'], expected_sha256=pin['sha256'], _successor=True, _live_successor=True)
            self.stages[stage] = (facts['value'], facts['caller_verification'], request)
            return facts

    def validate_successor(self, candidate):
        with self.lock:
            current = self.host.engine
            stage = candidate.state.stage_id
            if (self.host.stop_requested or not current.state.stage_closed or current.grant() != self.grant
                    or self.grant.next_stage(current.state.stage_id) != stage):
                raise WorkflowError('phase Caller requires the original closed Stage and ordered successor')
            _, verifier, pin = self.stages[stage]
            if candidate.caller_verification is not verifier:
                raise WorkflowError('pinned successor Caller verification changed')
            _pinned(self._identity_pin)
            _pinned(pin)
            for pin in self.config['authorities'].values():
                _pinned(pin)
            verifier._check(candidate.authority)
            self._checkpoint_rows()

    def activate_stage(self):
        from loommode.host.caller_relay import CallerRelayVerification
        from loommode.host.native_admission import NativeExecutorAdmission

        with self.lock:
            engine = self.host.engine
            config, verification, request = self.stages[engine.state.stage_id]
            self._select_stage(config, request)
            self.check()
            if verification.followup_ref or verification.stage_task_message is not None:
                verification.followup_engine = engine
            if engine.soft_window_policy is not None:
                relay = CallerRelayVerification(self.host, self.task, self.caller_id, self.relay_pin)
                engine.caller_relay_verification = engine.roles.caller_relay_verification = relay
            from loommode.roles.runtime import CodexHandoffRuntime
            if type(engine.executor.runtime) is CodexHandoffRuntime:
                engine.executor.native_admission = NativeExecutorAdmission(
                    self.host, self.task, self.caller_id, self.reserve_native, self.seal_native)

    @property
    def relay_name(self):
        return f'notice-relay-selection-{self.identity["stage_id"]}.json'

    def context(self, reference):
        adapter = super().context(reference)
        metadata = adapter.registry.get(reference).activity_metadata or {}
        if metadata.get('stage') != self.identity['stage_id']:
            raise WorkflowError('phase Caller Context belongs to a different Stage')
        return adapter

    def append(self, kind, reservation_id, **fields):
        return super().append(kind, reservation_id, caller_stage=self.identity['stage_id'],
                              caller_root_task=self.task, **fields)


def _install_guards(host, caller, *, restart=None):
    relay = None
    if host.engine.soft_window_policy is not None:
        relay = host.require_caller_relay(task_id=caller.task, caller_id=caller.caller_id, source_provider=caller.relay_pin)
    if restart is not None:
        if relay is not None:
            relay.restore_checkpoint(restart['relay'])
        if caller.checkpoint_snapshot() != restart:
            raise WorkflowError('original Caller evidence changed before checkpoint continuation')
    from loommode.roles.runtime import CodexHandoffRuntime
    from loommode.roles.deepseek_runtime import DeepSeekHandoffRuntime

    executor = host.engine.executor
    if type(executor.runtime) is CodexHandoffRuntime:
        host.require_native_executor_admission(task_id=caller.task, caller_id=caller.caller_id,
                                             reserve=caller.reserve_native, seal=caller.seal_native)
    elif type(executor.runtime) is DeepSeekHandoffRuntime:
        def verify_provider_authority():
            engine = host.engine
            engine.caller_verification._check(engine.authority)
        executor.adapter.client.check_authority = verify_provider_authority
    adapter = host.engine.roles.adapter
    original = adapter.run_turn
    adapter.run_turn = lambda **kwargs: caller.run_turn(original, **kwargs)


def install_phase(supervisor, grant, stages):
    caller = PhaseCaller(supervisor.host, grant, stages)
    _install_guards(supervisor.host, caller)
    return caller


def install(supervisor, *, config, request_pin):
    host = supervisor.host
    restart = getattr(supervisor, '_checkpoint_restart_inputs', None)
    caller = OneTaskCaller(host, config=config, request_pin=request_pin,
                           directory=Path(config['runtime_root']) / 'one-task-accounting', restart=restart)
    _install_guards(host, caller, restart=restart)
    return caller
