"""Small explicit first-use Codex-only assembly; no installation or migration.

The reviewed factory pins this configuration. Static inspection never imports a
factory, opens old State, reads credentials, runs Codex or creates directories.
"""
from dataclasses import replace
import copy
import hashlib
import json
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import stat
from uuid import uuid4

from loommode.tools.git import GitRuntime, require_clean_inventory
from loommode.workflow.checkpoints import task_closure_history, verify_saved_no_commit
from loommode.workflow.errors import WorkflowError
from loommode.workflow.state import atomic_json, identity, unique_json_object
from loommode.workflow.transitions import Node
from loommode.tools.filesystem import normalize_relative
from .state_view import _digest


def _regular(path):
    from .materials import LocalMaterials
    path = Path(path)
    if not path.is_absolute():
        raise WorkflowError('bootstrap paths must be absolute')
    if (any(part.casefold() in {'.git', '.ssh', '.aws'} for part in path.parts)
            or path.name.casefold() in {'state.json', 'contexts.json', 'auth.json', 'credentials', 'credentials.json'}
            or path.suffix.casefold() in {'.key', '.pem', '.pfx'}):
        raise WorkflowError('credential, saved State or protected Git input refused')
    LocalMaterials._regular(path)
    return path


def _pinned(reference):
    if not isinstance(reference, dict) or set(reference) != {'path', 'sha256'}:
        raise WorkflowError('explicit file and raw-byte SHA256 required')
    path = _regular(reference['path'])
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != reference['sha256']:
        raise WorkflowError('bootstrap input bytes changed')
    return path, raw


def _directory(value):
    from .materials import LocalMaterials
    path = Path(value)
    if not path.is_absolute():
        raise WorkflowError('absolute approved directory required')
    if any(part.casefold() in {'.git', '.ssh', '.aws'} for part in path.parts):
        raise WorkflowError('protected directory is not a first-use store')
    LocalMaterials._regular(path, directory=True)
    return path.resolve(strict=True)


def _output_path(root, path):
    """First-use stores only: check existing components before following any.

    Rechecked at actual store operations; this does not promise atomic defense
    against an adversary concurrently replacing directories during a write.
    """
    root, path = Path(root), Path(path)
    if not root.is_absolute() or not path.is_absolute() or '..' in path.parts or not path.is_relative_to(root):
        raise WorkflowError('bootstrap output escapes its approved root')
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            break  # The remaining suffix does not exist; do not create it here.
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise WorkflowError('bootstrap linked output namespace refused')
        if current != path and not stat.S_ISDIR(info.st_mode):
            raise WorkflowError('bootstrap output ancestor is not a directory')
        if current == path and stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
            raise WorkflowError('bootstrap hardlinked output file refused')
    if not path.resolve(strict=False).is_relative_to(root):
        raise WorkflowError('bootstrap output escapes its approved root')
    return path


def _state_store(root, project, stage, *, restart=False):
    from loommode.workflow.state import StateStore
    _output_path(root, root / 'workflow' / project / stage / 'state.json')
    class FirstUseStateStore(StateStore):
        _written = False

        def save(self, state):
            _output_path(root, self.path)
            if not restart and not self._written and self.path.exists():
                raise WorkflowError('first-use State appeared before initial write')
            super().save(state)
            self._written = True
    return FirstUseStateStore(root, project, stage)


def _registry(root, path, *, restart=False):
    from loommode.codex.context import ContextRegistry
    _output_path(root, path)
    _output_path(root, path.with_suffix(path.suffix + '.tmp'))
    if path.exists() != restart or path.with_suffix(path.suffix + '.tmp').exists():
        raise WorkflowError('first-use Registry appeared before assembly')
    class FirstUseRegistry(ContextRegistry):
        def _save(self):
            _output_path(root, self.persistence_path)
            _output_path(root, self.persistence_path.with_suffix(self.persistence_path.suffix + '.tmp'))
            super()._save()
    return FirstUseRegistry(path)


def _binary(reference):
    if not isinstance(reference, dict) or set(reference) != {'path', 'sha256'}:
        raise WorkflowError('explicit pinned binary required')
    path = Path(reference['path'])
    if not path.is_absolute():
        raise WorkflowError('absolute binary path required')
    for item in (path, *path.parents):
        info = item.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise WorkflowError('linked binary namespace refused')
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 1024 * 1024 * 1024:
        raise WorkflowError('bounded regular binary required')
    # Installed executables may have package-manager hardlinks. They are never
    # written, and raw bytes are pinned rather than treating the alias as a grant.
    with path.open('rb') as stream:
        actual = hashlib.file_digest(stream, 'sha256').hexdigest()
    if actual != reference['sha256']:
        raise WorkflowError('Codex binary pin changed')
    return path


def inspect_config(path, *, expected_sha256, restart=False, _successor=False, _live_successor=False):
    """Read only, with explicit pins; no writes, factory import or subprocess."""
    _, raw = _pinned({'path': str(path), 'sha256': expected_sha256})
    value = json.loads(raw, object_pairs_hook=unique_json_object)
    required = {'schema_version', 'project', 'stage_id', 'workspace', 'records_root',
                'runtime_root', 'records_tuple', 'stage_authorization_ref',
                'authorities', 'roles', 'policy', 'task_policies', 'grants'}
    optional = {'codex', 'api_runtime', 'caller_verification_ref', 'followup_scope_grant_ref', 'followup_verification_checkpoint', 'checkpoint_restart',
                'public_math_research_ref', 'phase', 'soft_window_policy_ref'}
    if (not isinstance(value, dict) or not required <= set(value) <= required | optional
            or type(value['schema_version']) is not int or value['schema_version'] != 1):
        raise WorkflowError('explicit bootstrap schema required')
    for key in ('project', 'stage_id'):
        identity(value[key])
    roots = {key: _directory(value[key]) for key in ('workspace', 'records_root', 'runtime_root')}
    if len(set(roots.values())) != 3:
        raise WorkflowError('workspace, Records and runtime roots must differ')
    # Store paths cannot alias a business workspace. A common parent is legal.
    for key in ('records_root', 'runtime_root'):
        if roots['workspace'].is_relative_to(roots[key]) or roots[key].is_relative_to(roots['workspace']):
            raise WorkflowError('business workspace and management stores must be disjoint')
    if roots['records_root'].is_relative_to(roots['runtime_root']) or roots['runtime_root'].is_relative_to(roots['records_root']):
        raise WorkflowError('Records and runtime stores must be disjoint')
    parts = value['records_tuple']
    if not isinstance(parts, list) or len(parts) != 3:
        raise WorkflowError('explicit Records cycle/group/stage tuple required')
    parts = tuple(identity(part) for part in parts)
    if value['stage_id'] != parts[0] + '-' + parts[2]:
        raise WorkflowError('Stage identity and explicit Records tuple disagree')
    from .cli import _process_store
    if 'checkpoint_restart' in value and value['checkpoint_restart'] is not True:
        raise WorkflowError('checkpoint restart opt-in must be explicit')
    if restart and value.get('checkpoint_restart') is not True:
        raise WorkflowError('same pinned factory has no checkpoint restart opt-in')
    store = _state_store(roots['runtime_root'], value['project'], value['stage_id'], restart=restart)
    registry_path = roots['runtime_root'] / 'contexts.json'
    registry_temp = registry_path.with_suffix(registry_path.suffix + '.tmp')
    _output_path(roots['runtime_root'], registry_path)
    _output_path(roots['runtime_root'], registry_temp)
    if restart:
        if not store.path.is_file() or not registry_path.is_file() or registry_temp.exists():
            raise WorkflowError('restart requires the original intact State and Registry')
    elif store.path.exists() or (registry_path.exists() and not _live_successor) or registry_temp.exists():
        raise WorkflowError('first-use bootstrap refuses existing State or Registry; directed upgrade/recovery required')
    # Reject occupied tuple buckets without opening any old documents.
    for bucket in ('Process/Constraints', 'Process/Working', 'Process/Reports', 'Stage-Records', 'Issue-Ledger'):
        target = roots['records_root'] / bucket / Path(*parts)
        _output_path(roots['records_root'], target)
        if not restart and target.exists() and (not target.is_dir() or any(target.iterdir())):
            raise WorkflowError('first-use bootstrap refuses existing Records tuple')
    authorities = {}
    if not isinstance(value['authorities'], dict) or not value['authorities']:
        raise WorkflowError('explicit pinned Authority inputs required')
    for ref, entry in value['authorities'].items():
        if not isinstance(ref, str) or not ref.strip():
            raise WorkflowError('invalid Authority reference')
        _, body = _pinned(entry)
        authorities[ref] = body.decode('utf-8-sig')
    if value['stage_authorization_ref'] not in authorities:
        raise WorkflowError('approved Stage Authority is missing')
    research_ref = value.get('public_math_research_ref')
    if 'public_math_research_ref' in value:
        if not isinstance(research_ref, str) or research_ref not in authorities:
            raise WorkflowError('public math research requires a pinned Stage authority')
        research = json.loads(authorities[research_ref], object_pairs_hook=unique_json_object)
        if research != {'origin': 'OWNER_PUBLIC_MATH_RESEARCH', 'project': value['project'],
                        'stage_id': value['stage_id'], 'workspace': str(roots['workspace'])}:
            raise WorkflowError('public math research Stage/workspace authority mismatch')
    roles = value['roles']
    if not isinstance(roles, dict) or set(roles) != {'Promoter', 'Constraint', 'Discussant', 'Decision'}:
        raise WorkflowError('four explicit fixed role files required')
    role_paths = {role: _pinned(ref)[0] for role, ref in roles.items()}
    api = value.get('api_runtime')
    has_codex = 'codex' in value
    if not has_codex and 'api_runtime' not in value:
        raise WorkflowError('explicit Codex or API runtime required')
    if 'api_runtime' in value:
        from loommode.roles.deepseek_runtime import MODELS
        required_api = {'executor' if has_codex else 'driver', 'connect_on_assembly'}
        allowed_api = required_api if has_codex else required_api | {'executor'}
        if (not isinstance(api, dict)
                or not required_api <= api.keys() <= allowed_api
                or any(not isinstance(api[k], str) or api[k] not in MODELS for k in ('driver', 'executor') if k in api)
                or any(k in value for k in ('checkpoint_restart', 'public_math_research',
                                             'followup_verification_checkpoint'))
                or not has_codex and 'phase' in value):
            raise WorkflowError('invalid or unsupported DeepSeek runtime configuration')
    if has_codex and api is not None and 'caller_verification_ref' not in value:
        raise WorkflowError('mixed Runtime requires a pinned Caller resource authorization')
    codex = value.get('codex', {})
    required_codex = {'binary', 'supported_versions'}
    if has_codex and (not isinstance(codex, dict) or not required_codex <= set(codex) <= required_codex | {'connect_on_assembly', 'bounded_host_file_edits'}
            or not isinstance(codex['supported_versions'], list) or not codex['supported_versions']
            or type(codex.get('bounded_host_file_edits', False)) is not bool
            or any(not isinstance(v, str) or not v.strip() for v in codex['supported_versions'])):
        raise WorkflowError('explicit pinned Codex binary and allowed versions required')
    binary = _binary(codex['binary']) if has_codex else None
    grants = value['grants']
    if (not isinstance(grants, dict) or set(grants) != {'allow_progress', 'allow_owner_events', 'local_commit_authorized'}
            or any(type(v) is not bool for v in grants.values())):
        raise WorkflowError('bootstrap requires explicit grants')
    connects = [settings.get('connect_on_assembly', False) for settings in (codex, api or {})]
    if (any(type(flag) is not bool or flag and not grants['allow_progress'] for flag in connects)
            or has_codex and api and connects[0] != connects[1]):
        raise WorkflowError('explicit connection requires actual progress authorization in the canonical binding')
    stage_policy = replace(_policy(value['policy'], roots['workspace']), public_math_research=research_ref is not None)
    if not isinstance(value['task_policies'], dict) or not value['task_policies']:
        raise WorkflowError('explicit finite task policies required')
    task_policies = {}
    for task, policy in value['task_policies'].items():
        identity(task)
        task_policy = replace(_policy(policy, roots['workspace']), public_math_research=research_ref is not None)
        task_policy.preflight(bound=stage_policy, check_tests=False)
        task_policies[task] = task_policy
    if grants['local_commit_authorized']:
        if not grants['allow_progress'] or any(
                not policy.stageable_paths or len(policy.commit_messages) != 1
                or not policy.commit_messages[0].startswith(f'[{task}] ')
                or not policy.commit_messages[0][len(task) + 3:].strip()
                for task, policy in task_policies.items()):
            raise WorkflowError('local checkpoint requires exact Task paths and a Task-specific message')
    elif any(policy.stageable_paths or policy.commit_messages or policy.allow_no_dev_change
             for policy in [stage_policy, *task_policies.values()]):
        raise WorkflowError('checkpoint policy requires explicit local Git authorization')
    verification = None
    if 'caller_verification_ref' in value:
        verification = CallerVerification(value, authorities, task_policies, stage_policy=stage_policy)
    if 'followup_scope_grant_ref' in value and verification is None:
        raise WorkflowError('followup policy requires original Caller verification')
    if 'followup_verification_checkpoint' in value and (
            value['followup_verification_checkpoint'] is not True or verification is None
            or not verification.followup_ref or not grants['local_commit_authorized']
            or not codex.get('bounded_host_file_edits') or not stage_policy.test_specs):
        raise WorkflowError('followup verification checkpoint requires the original scope, bounded Host tools and fixed tests')
    if value.get('checkpoint_restart') and (verification is None or not connect):
        raise WorkflowError('checkpoint restart requires a renewable Client and original accounting')
    facts = {'value': value, 'roots': roots, 'parts': parts, 'authorities': authorities,
            'role_paths': role_paths, 'binary': binary, 'stage_policy': stage_policy,
            'task_policies': task_policies, 'state_store': store, 'registry_path': registry_path,
            'caller_verification': verification}
    if 'soft_window_policy_ref' in value:
        from loommode.workflow.governance import ScopeGrant, digest, stage_tuple

        ref, stage_ref = value['soft_window_policy_ref'], value['stage_authorization_ref']
        if (_successor or 'phase' in value or verification is None or not isinstance(ref, str)
                or ref == stage_ref or ref not in authorities):
            raise WorkflowError('single-Stage soft timing requires an explicit current Caller and pinned Stage policy')
        cycle, group, _ = stage_tuple(value['stage_id'])
        grant = ScopeGrant('STAGE', value['stage_id'], stage_ref, digest(authorities[stage_ref]),
                           value['project'], str(roots['workspace']), f'{cycle}-{group}', (value['stage_id'],))
        facts['soft_window_policy'] = SoftWindowPolicy(grant, ref, value['authorities'][ref], authorities[ref])
    if 'phase' in value:
        if _successor or value.get('checkpoint_restart'):
            raise WorkflowError('phase bootstrap requires first-use independent Stage bindings')
        facts['phase'] = _inspect_phase(facts)
    return facts


def _inspect_phase(root):
    from loommode.workflow.governance import ScopeGrant

    config = root['value']
    phase = config['phase']
    required = {'authority_ref', 'request', 'successors'}
    if (not isinstance(phase, dict) or not required <= set(phase) <= required | {'review_policy_ref'}
            or not isinstance(phase['authority_ref'], str)
            or phase['authority_ref'] not in root['authorities']
            or not isinstance(phase['successors'], list) or not phase['successors']):
        raise WorkflowError('phase bootstrap requires an exact Owner scope and pinned successor bindings')
    authority_ref = phase['authority_ref']
    grant = ScopeGrant.from_authority(authority_ref, root['authorities'][authority_ref])
    if (grant.scope not in {'MAJOR_PHASE', 'EXPLICIT_BOUNDED_SCOPE'} or grant.project != config['project']
            or grant.workspace != str(root['roots']['workspace'])
            or len(grant.stage_ids) != len(phase['successors']) + 1
            or grant.stage_ids[0] != config['stage_id']):
        raise WorkflowError('phase bootstrap must match the ordered Stages of the actual broader grant')

    stages = [(root, phase['request'])]
    for stage_id, row in zip(grant.stage_ids[1:], phase['successors']):
        if not isinstance(row, dict) or set(row) != {'config', 'request'}:
            raise WorkflowError('successor requires pinned config and setup request')
        pin = row['config']
        _pinned(pin)
        successor = inspect_config(pin['path'], expected_sha256=pin['sha256'], _successor=True)
        value = successor['value']
        if (value['stage_id'] != stage_id or value['project'] != config['project']
                or successor['roots'] != root['roots'] or value['grants'] != config['grants']
                or value.get('codex') != config.get('codex') or value.get('api_runtime') != config.get('api_runtime')
                or value.get('checkpoint_restart')
                or successor['authorities'].get(authority_ref) != root['authorities'][authority_ref]):
            raise WorkflowError('successor differs from the approved phase workspace, Client, grants or ordered Stage')
        stages.append((successor, row['request']))

    records = root['roots']['records_root']
    ledger = records / 'Issue-Ledger' / root['parts'][0] / root['parts'][1] / 'Major-Phase.json'
    _output_path(records, ledger)
    if ledger.exists():
        raise WorkflowError('first-use Phase bootstrap refuses an existing Major Phase ledger')

    def envelope(facts, request):
        verifier = facts['caller_verification']
        if verifier is None or len(facts['task_policies']) != 1:
            raise WorkflowError('each phase Stage requires one pinned Caller root binding')
        resource, preparation = verifier._check(facts['authorities'])
        _pinned(request)
        if (preparation['pins'].get('setup-request') != request
                or not grant.contains(resource['task_id'], stage=resource['stage_id'])):
            raise WorkflowError('phase Stage request or Task differs from its actual authorization')
        return (verifier._pins[resource['owner_source_ref']],
                *(resource.get(key) for key in ('caller_id', 'route', 'authorized_at_utc', 'valid_until_utc', 'limits')))

    original = envelope(*stages[0])
    if any(envelope(*row) != original for row in stages[1:]):
        raise WorkflowError('phase Stages must share their original Owner source and any explicit limits')
    if grant.open_ended:
        config = stages[-1][0]['value']
        if config.get('followup_verification_checkpoint') or config.get('checkpoint_restart'):
            raise WorkflowError('open continuation needs a reusable normal Stage policy')
    windows = None
    if 'review_policy_ref' in phase:
        ref = phase['review_policy_ref']
        if (not isinstance(ref, str) or ref == authority_ref
                or any(ref not in facts['authorities'] for facts, _ in stages)):
            raise WorkflowError('phase review timing requires a pinned policy in every Stage')
        pin = config['authorities'][ref]
        body = root['authorities'][ref]
        if any(facts['value']['authorities'][ref] != pin or facts['authorities'][ref] != body for facts, _ in stages):
            raise WorkflowError('phase Stages require the same pinned review policy')
        windows = SoftWindowPolicy(grant, ref, pin, body)
    return grant, stages, windows


class SoftWindowPolicy:
    def __init__(self, grant, ref, pin, body):
        value = CallerVerification._json(body)
        origin = 'OWNER_STAGE_SOFT_WINDOWS' if grant.scope == 'STAGE' else 'OWNER_PHASE_SOFT_WINDOWS'
        expected = {'origin': origin, 'scope_grant_ref': grant.authority_ref,
                    'scope_grant_sha256': grant.authority_sha256}
        fields = ('review_seconds', 'acceptance_seconds')
        if (set(value) != set(expected) | set(fields)
                or any(value[key] != setting for key, setting in expected.items())
                or any(type(value[key]) is not int or not 1 <= value[key] <= maximum
                       for key, maximum in zip(fields, (1800, 3600)))):
            raise WorkflowError('review policy must bind the original grant and finite soft windows')
        self.grant, self.ref, self.pin, self.body = grant, ref, pin, body
        self.durations = {Node.SOFT_REVIEW_WAIT: value['review_seconds'],
                          Node.SOFT_ACCEPTANCE_WAIT: value['acceptance_seconds']}

    def seconds(self, engine, node):
        if (engine.grant() != self.grant or engine.authority.get(self.ref) != self.body
                or _pinned(self.pin)[1].decode('utf-8-sig') != self.body):
            raise WorkflowError('original review policy or scope grant changed')
        return self.durations[node]


class CallerVerification:
    """Recheck selected pinned caller facts, not a new permission or budget grant.

    The reviewed bootstrap pin selects the actual approval envelope. Original
    Owner/preparation bytes remain Host-only; only required resource/supplement
    bodies and a derived projection are delivered at the relevant activities.
    """
    activities = frozenset({'TASK_SELECTION', 'CONSTRAINT_DRAFT', 'DISCUSS_NORMAL',
                            'CONSTRAINT_FINALIZE', 'DECISION_MEDIATION'})
    limits = frozenset({'max_run_turns', 'per_turn_seconds', 'total_seconds',
                        'max_additional_charge'})

    @classmethod
    def validate_limits(cls, limits):
        if (not isinstance(limits, dict) or not set(limits) <= cls.limits
                or limits.get('max_additional_charge', 0) != 0
                or any(type(value) is not int or (key != 'max_additional_charge' and value <= 0)
                       for key, value in limits.items())):
            raise WorkflowError('invalid explicit limits for the existing subscription route')

    @staticmethod
    def expiry(resource):
        from datetime import timedelta

        now = datetime.now(timezone.utc)
        start = datetime.fromisoformat(resource['authorized_at_utc'])
        raw_end = resource.get('valid_until_utc')
        end = datetime.fromisoformat(raw_end) if raw_end is not None else None
        duration = resource['limits'].get('total_seconds')
        if start.tzinfo is None or start > now or (end is not None and end.tzinfo is None):
            raise ValueError('invalid authorization dates')
        if duration is not None:
            cap = start + timedelta(seconds=duration)
            if end is not None and end > cap:
                raise ValueError('authorization exceeds explicit total duration')
            end = cap if end is None else end
        if end is not None and end <= now:
            raise ValueError('authorization expired')
        return end

    def __init__(self, config, authorities, task_policies, *, stage_policy=None):
        self.stage_policy = stage_policy
        self.resource_route = 'existing_chatgpt_subscription_codex_app_server'
        if 'api_runtime' in config:
            self.resource_route = 'codex_app_server_with_deepseek_executor' if 'codex' in config else 'deepseek_chat'
        self._pins = dict(config['authorities'])
        self._originals = dict(authorities)
        self._ref = config['caller_verification_ref']
        if not isinstance(self._ref, str) or self._ref not in authorities:
            raise WorkflowError('explicit pinned caller verification input required')
        self._input = self._json(authorities[self._ref])
        value = self._input
        fields = {'origin', 'project', 'stage_id', 'task_id', 'workspace', 'caller_id',
                  'resource_ref', 'preparation_ref', 'owner_source_ref', 'supplement_ref',
                  'approved_limits', 'scope'}
        if not fields - {'supplement_ref'} <= set(value) <= fields or value['origin'] != 'CALLER_VERIFICATION_INPUT':
            raise WorkflowError('explicit caller verification input schema required')
        self._identity = (config['project'], config['stage_id'], value['task_id'],
                          str(Path(config['workspace']).resolve()))
        if value['task_id'] not in task_policies:
            raise WorkflowError('caller verification Task has no current Host policy')
        if (not isinstance(value['caller_id'], str) or not value['caller_id'].strip()
                or not isinstance(value['scope'], list) or not value['scope']
                or any(not isinstance(p, str) for p in value['scope'])
                or len(set(value['scope'])) != len(value['scope'])
                or set(value['scope']) != set(task_policies[value['task_id']].writable_paths)):
            raise WorkflowError('caller verification scope differs from current Host Task policy')
        self.validate_limits(value['approved_limits'])
        if 'codex' in config and 'api_runtime' in config and value['approved_limits']:
            raise WorkflowError('combined Runtime limits require unified accounting before dispatch')
        self._refs = [self._ref] + [value[k] for k in
            ('resource_ref', 'preparation_ref', 'owner_source_ref', 'supplement_ref') if k in value]
        if (any(not isinstance(ref, str) or ref.startswith('HOST_') or ref not in authorities or ref not in self._pins
                for ref in self._refs) or len(set(self._refs)) != len(self._refs)):
            raise WorkflowError('caller sources require distinct existing formal Authority refs')
        self._required = ([value['resource_ref'], value['supplement_ref']]
                          if 'supplement_ref' in value and self.limits <= value['approved_limits'].keys() else [])
        self.followup_ref = config.get('followup_scope_grant_ref')
        self.followup_verification_checkpoint = config.get('followup_verification_checkpoint', False)
        self.followup_engine = None
        messages = config.get('policy', {}).get('commit_messages', ())
        self.stage_task_message = (messages[0] if len(messages) == 1
                                   and messages[0].startswith('[{task_id}] ') else None)
        if 'followup_scope_grant_ref' in config:
            from loommode.workflow.governance import ScopeGrant
            if (not isinstance(self.followup_ref, str) or self.followup_ref in self._refs
                    or self.followup_ref not in authorities):
                raise WorkflowError('followup policy requires distinct pinned Owner scope')
            grant = ScopeGrant.from_authority(self.followup_ref, authorities[self.followup_ref])
            if (len(task_policies) != 1 or grant.scope not in {'STAGE', 'SERIES', 'MAJOR_PHASE'}
                    or grant.project != config['project'] or grant.workspace != self._identity[3]
                    or not grant.contains(value['task_id'], stage=config['stage_id'])):
                raise WorkflowError('followup scope must contain the original Task in its actual Stage and workspace')
            self._refs.append(self.followup_ref)
        self._checked_at = datetime.now(timezone.utc).isoformat()
        self._check(authorities)

    @staticmethod
    def _json(raw):
        try:
            value = json.loads(raw, object_pairs_hook=unique_json_object)
        except (TypeError, ValueError) as exc:
            raise WorkflowError('invalid caller source JSON') from exc
        if not isinstance(value, dict):
            raise WorkflowError('caller source must be an object')
        return value

    def _same_identity(self, value):
        if ((value.get('project'), value.get('stage_id'), value.get('task_id'), value.get('workspace'))
                != self._identity or value.get('caller_id') != self._input['caller_id']):
            raise WorkflowError('caller verification Project/Stage/Task/workspace/caller mismatch')

    def _check(self, authorities):
        for ref in self._refs:
            _, raw = _pinned(self._pins[ref])
            if (raw.decode('utf-8-sig') != self._originals[ref]
                    or authorities.get(ref) != self._originals[ref]):
                raise WorkflowError('caller original Authority bytes changed')
        value = self._input
        self._same_identity(value)
        resource = self._json(authorities[value['resource_ref']])
        fields = {'origin', 'project', 'stage_id', 'task_id', 'workspace', 'caller_id',
                  'owner_source_ref', 'supplement_ref', 'preparation_ref', 'limits',
                  'authorized_at_utc', 'valid_until_utc', 'route'}
        if (not fields - {'valid_until_utc', 'supplement_ref'} <= set(resource) <= fields
                or resource['origin'] != 'OWNER_APPROVED_RESOURCE_AUTHORIZATION'):
            raise WorkflowError('actual pinned Owner resource authorization required')
        self._same_identity(resource)
        self.validate_limits(resource['limits'])
        if (any(resource.get(k) != value.get(k) for k in ('owner_source_ref', 'supplement_ref', 'preparation_ref'))
                or resource['limits'] != value['approved_limits']
                or resource['route'] != self.resource_route):
            raise WorkflowError('caller resource sources, approved limits or route mismatch')
        try:
            self.expiry(resource)
        except (TypeError, ValueError, OverflowError) as error:
            raise WorkflowError('caller resource approval expired or has an invalid fixed window') from error
        preparation = self._json(authorities[value['preparation_ref']])
        if (set(preparation) != {'origin', 'project', 'stage_id', 'task_id', 'workspace',
                                'caller_id', 'scope', 'pins'}
                or preparation['origin'] != 'CALLER_PREPARATION_MANIFEST'
                or preparation['scope'] != value['scope']
                or not isinstance(preparation['pins'], dict) or not preparation['pins']
                or len(preparation['pins']) > 256):
            raise WorkflowError('bounded current caller preparation manifest required')
        self._same_identity(preparation)
        for pin in preparation['pins'].values():
            _pinned(pin)
        return resource, preparation

    def followup_policy(self, task_id):
        if self.stage_task_message is None:
            return self._verified_followup(task_id)[0]
        engine = self.followup_engine
        state = engine.state
        lease = getattr(engine, '_workspace_writer_lease', None)
        if (lease is None or not lease.held or lease.owner is not engine
                or state.task_id != task_id or state.stage_closed or not state.formal_task_intent_ref):
            raise WorkflowError('Stage Task policy requires current Intent and Writer')
        engine.preflight_task(task_id)
        engine.artifacts.assert_task_reference(state.formal_task_intent_ref, 'TASK_INTENT', task_id)
        intent = engine.artifacts.read_json(state.formal_task_intent_ref)
        stage = engine.executor.stage_policy
        scope = tuple(intent['scope'])
        if (intent['task_id'] != task_id or intent['workflow_path'] != 'NORMAL'
                or not scope or len(set(scope)) != len(scope)
                or not set(scope) <= set(stage.writable_paths)):
            raise WorkflowError('new normal Task exceeds the original Stage file grant')
        policy = replace(stage, writable_paths=scope,
                         stageable_paths=tuple(path for path in stage.stageable_paths if path in scope),
                         commit_messages=(self.stage_task_message.replace('[{task_id}]', f'[{task_id}]', 1),),
                         normal_supply_authority_ref=None)
        policy.preflight(bound=stage, check_tests=False)
        return policy

    def followup_dispatch_evidence(self, task_id, materials):
        if task_id == self._identity[2] or self.stage_task_message is not None:
            return None
        _, evidence = self._verified_followup(task_id)
        report = evidence['predecessor_report_ref']
        if materials.get(report) != self.followup_engine.artifacts.read(report):
            raise WorkflowError('followup dispatch requires the exact predecessor report in supplied materials')
        return evidence

    def _verified_followup(self, task_id):
        from loommode.roles.contracts import INTENT_SCHEMA, validate
        from loommode.workflow.checkpoints import task_closure_history

        engine = self.followup_engine
        if engine is None or self.followup_ref is None:
            raise WorkflowError('caller verification differs from current workflow identity')
        self._check(engine.authority)
        lease = getattr(engine, '_workspace_writer_lease', None)
        state = engine.state
        if (lease is None or not lease.held or lease.owner is not engine or state.stage_closed
                or state.task_id != task_id or state.formal_task_intent_ref not in state.artifact_refs.get('TASK_INTENT', [])):
            raise WorkflowError('followup requires registered current Intent and original Writer')
        if engine.executor.native_admission is None:
            raise WorkflowError('followup requires the original native admission')
        intent_ref = state.formal_task_intent_ref
        engine.artifacts.assert_task_reference(intent_ref, 'TASK_INTENT', task_id)
        intent = engine.artifacts.read_json(intent_ref)
        validate(intent, INTENT_SCHEMA)
        relationship = state.task_relationships.get(task_id)
        if (intent['task_id'] != task_id or not relationship or intent['relationship'] != relationship
                or relationship['kind'] != 'FOLLOWUP' or not set(self._required).issubset(intent['authority_refs'])):
            raise WorkflowError('followup requires its registered Intent, parent relationship and original resource references')
        parent, report = relationship['parent_task_id'], relationship['parent_ref']
        if report not in intent['authority_refs']:
            raise WorkflowError('followup Intent must explicitly consume its predecessor report')
        grant = engine.scope_grants[self.followup_ref]
        engine.preflight_task(task_id, relationship)
        engine.preflight_task(task_id, relationship, grant=grant)
        active_grant = engine.grant()
        if (not grant.contains(parent, stage=state.stage_id, relationship_check=False)
                or not active_grant.contains(parent, stage=state.stage_id, relationship_check=False)
                or engine._allowance_family(state, task_id) != self._identity[2]):
            raise WorkflowError('followup must remain in the original authorized causal family')
        history = task_closure_history(engine.artifacts, state.used_task_ids, state.artifact_refs,
                                       state.task_checkpoint_refs, state.task_relationships)
        predecessor = history.get(parent)
        if (predecessor is None or predecessor['disposition'] != 'CHECKPOINTED'
                or report not in predecessor['evidence_refs']):
            raise WorkflowError('followup requires the registered checkpointed predecessor report')
        engine.artifacts.assert_task_reference(report, 'EXECUTION_REPORT', parent)
        engine.artifacts.assert_task_reference(predecessor['checkpoint_ref'], 'DECISION', parent)
        engine.artifacts.read(predecessor['checkpoint_ref'])
        parent_intent = engine.artifacts.read_json(predecessor['intent_ref'])
        if not set(intent['scope']).issubset(set(parent_intent['scope']) & set(self._input['scope'])):
            raise WorkflowError('followup cannot expand its predecessor or original writable scope')
        stage_policy = engine.executor.stage_policy
        verification = None
        if self.followup_verification_checkpoint:
            from loommode.tools.runtime import FollowupCheckpointPolicy

            verification = FollowupCheckpointPolicy(
                grant.authority_ref, grant.authority_sha256, report, predecessor['checkpoint_ref'])
        policy = replace(stage_policy, writable_paths=tuple(intent['scope']),
                         stageable_paths=(), commit_messages=(), allow_no_dev_change=verification is not None,
                         normal_supply_authority_ref=None, verification_checkpoint=verification)
        policy.preflight(bound=stage_policy, check_tests=False)
        evidence = {
            'origin': 'HOST_VERIFIED_FOLLOWUP_POLICY',
            'parent_task_id': parent,
            'predecessor_intent_ref': predecessor['intent_ref'],
            'predecessor_report_ref': report,
            'predecessor_checkpoint_ref': predecessor['checkpoint_ref'],
            'stage_grant': active_grant.as_dict(),
            'parent_grant': grant.as_dict(),
            'allowance_family': self._identity[2],
            'writable_paths': list(policy.writable_paths),
            'local_commit_inherited': False,
        }
        if verification is not None:
            evidence['verification_only_checkpoint'] = True
        return policy, evidence

    def task_scope(self, task_id):
        if task_id == self._identity[2]:
            return self._input['scope']
        return list(self.followup_policy(task_id).writable_paths)

    def selection_input_matches(self, intent):
        # Dynamic follow-on policy still requires a registered Intent and Writer.
        root_task = self._identity[2]
        if intent['task_id'] == root_task:
            return ((self.stage_task_message is None or intent['workflow_path'] == 'NORMAL')
                    and self._intent_matches(intent, root_task, self._input['scope']))
        if self.stage_task_message is None:
            return True
        scope = intent.get('scope') or []
        return (self.stage_policy is not None and intent['workflow_path'] == 'NORMAL' and bool(scope)
                and len(set(scope)) == len(scope) and set(scope) <= set(self.stage_policy.writable_paths)
                and set(self._required).issubset(intent.get('authority_refs', [])))

    def _intent_matches(self, intent, task, scope):
        return (intent.get('task_id') == task and intent.get('scope') == scope
                and set(self._required).issubset(intent.get('authority_refs', [])))

    def materials(self, state, activity, materials, authorities, *, native=False):
        if native and activity != 'EXECUTOR_IMPLEMENT':
            raise WorkflowError('native caller facts apply only to implementation')
        resource, preparation = self._check(authorities)
        project, stage, original_task, workspace = self._identity
        if state.get('project') != project or state.get('stage_id') != stage:
            raise WorkflowError('caller verification differs from current workflow identity')
        task = state.get('task_id') or original_task
        scope = self.task_scope(task)
        result = {key: raw for key, raw in materials.items() if key not in self._refs}
        intent_ref = state.get('formal_task_intent_ref')
        if state.get('task_id') is not None:
            if not intent_ref or intent_ref not in materials:
                raise WorkflowError('caller verification missing original Task Intent')
            intent = self._json(materials[intent_ref])
            if not self._intent_matches(intent, task, scope):
                raise WorkflowError('caller verification Task Intent/scope/source binding mismatch')
        if activity == 'STAGE_PLANNING' or activity in self.activities or state.get('task_id') is not None:
            for ref in self._required:
                result[ref] = authorities[ref]  # Preserve required original Intent sources downstream too.
        if activity not in self.activities and not native:
            return result
        if activity == 'TASK_SELECTION':
            shared = self.stage_policy if self.stage_task_message is not None else None
            result['HOST_CALLER_ROOT_TASK'] = json.dumps({
                'task_id': original_task, 'scope': self._input['scope'],
                'required_authority_refs': self._required,
                'stage_task_scope': shared.writable_paths if shared is not None else None,
                'stage_task_stageable_paths': shared.stageable_paths if shared is not None else None,
                'stage_task_fixed_tests': [spec.test_id for spec in shared.test_specs] if shared is not None else None,
                'stage_task_allow_no_dev_change': shared.allow_no_dev_change if shared is not None else None,
                'verification_only_followup_configured': self.followup_verification_checkpoint,
            }, ensure_ascii=False)
        if not native and not self._required:
            return result
        result['HOST_CALLER_VERIFICATION'] = json.dumps({
            'origin': 'HOST_CALLER_VERIFICATION', 'source': 'DERIVED_HOST_REVALIDATION_NOT_A_NEW_GRANT',
            'project': project, 'stage_id': stage, 'task_id': task, 'workspace': workspace,
            'caller_id': self._input['caller_id'], 'intent_ref': intent_ref,
            'context_ref': None, 'approved_limits': resource['limits'], 'scope': scope,
            'valid_until_utc': resource.get('valid_until_utc'), 'admitted_at_utc': self._checked_at,
            'preparation_pins_verified': len(preparation['pins']),
            'legal_evidence_refs': self._required,
            'host_only_source_pins': {ref: self._pins[ref]['sha256'] for ref in self._refs
                                      if ref not in self._required},
            'limits': 'The Host checks the actual authorization, any explicit limits and current service '
                      'permission at dispatch. Roles do not request or prove remaining allowance. '
                      'Cite supplied original refs, never this derived label.'}, ensure_ascii=False)
        return result

    def bind_context(self, state, activity, materials, authorities, context_ref, registry):
        expected = self.materials(state, activity, materials, authorities)
        label = 'HOST_CALLER_VERIFICATION'
        if label not in expected:
            if label in materials:
                raise WorkflowError('unexpected caller verification projection')
            return expected
        if materials.get(label) != expected[label]:
            raise WorkflowError('caller verification projection is forged or belongs to an old Context')
        record = registry.get(context_ref)
        from loommode.codex.context import ContextPurpose, FreshnessState
        from loommode.workflow.transitions import Node, TABLE
        metadata = record.activity_metadata or {}
        if (record.thread_id != context_ref or record.purpose != ContextPurpose.READ_ONLY_ROLE
                or record.freshness != FreshnessState.READ_ONLY_ROLE
                or record.tool_profile != 'READ_ONLY_REVIEW'
                or str(Path(record.workspace).resolve()) != self._identity[3]
                or metadata.get('stage') != self._identity[1]
                or metadata.get('role') != TABLE[Node(activity)][0].value):
            raise WorkflowError('caller recipient Context identity/purpose/role mismatch')
        projection = self._json(expected['HOST_CALLER_VERIFICATION'])
        projection['context_ref'] = context_ref
        expected['HOST_CALLER_VERIFICATION'] = json.dumps(projection, ensure_ascii=False)
        return expected


def _policy(value, workspace):
    from loommode.tools.runtime import ToolPolicy, ToolProfile
    from loommode.tools.test_runner import TestSpec
    required = {'readable', 'writable', 'tests'}
    checkpoint = {'stageable', 'commit_messages', 'allow_no_dev_change'}
    if not isinstance(value, dict) or set(value) not in (required, required | checkpoint):
        raise WorkflowError('bounded policy fields required')
    if any(not isinstance(value[key], list) for key in ('readable', 'writable', 'tests')):
        raise WorkflowError('explicit bounded policy lists required')
    readable = tuple(normalize_relative(p) for p in value['readable'])
    writable = tuple(normalize_relative(p) for p in value['writable'])
    tests = []
    for row in value['tests']:
        if not isinstance(row, dict) or set(row) != {'test_id', 'argv', 'cwd', 'timeout_seconds'}:
            raise WorkflowError('fixed TestSpec fields required')
        if (not isinstance(row['argv'], list) or not row['argv']
                or any(not isinstance(v, str) or not v for v in row['argv'])
                or type(row['timeout_seconds']) not in (int, float) or not 0 < row['timeout_seconds'] <= 600):
            raise WorkflowError('bounded fixed test command required')
        tests.append(TestSpec(identity(row['test_id']), tuple(row['argv']), row['cwd'], row['timeout_seconds']))
    stageable = value.get('stageable', [])
    messages = value.get('commit_messages', [])
    if (not isinstance(stageable, list) or not isinstance(messages, list)
            or any(not isinstance(msg, str) or not msg.strip() or any(c in msg for c in '\r\n\0')
                   for msg in messages)):
        raise WorkflowError('explicit local checkpoint paths and messages are required')
    policy = ToolPolicy(workspace, ToolProfile.BOUNDED_DEVELOPMENT, readable, writable,
                        stageable_paths=tuple(normalize_relative(path) for path in stageable),
                        test_specs=tuple(tests), commit_messages=tuple(messages),
                        allow_no_dev_change=value.get('allow_no_dev_change', False))
    policy.preflight(check_tests=False)
    return policy


def preflight(path, *, expected_sha256):
    facts = inspect_config(path, expected_sha256=expected_sha256)
    return {'status': 'BOOTSTRAP_STATIC_READ_ONLY', 'project': facts['value']['project'],
            'stage_id': facts['value']['stage_id'], 'third_party_api': 'DEEPSEEK_CONFIGURED' if facts['value'].get('api_runtime') else 'NOT_CONFIGURED',
            'factory_imported': False, 'state_opened': False, 'writes': 0,
            'codex_authentication': 'NOT_TESTED', 'app_server_protocol': 'NOT_TESTED',
            'models': 'NOT_TESTED', 'writability': 'NOT_TESTED_READ_ONLY',
            'task_result_gate': 'NOT_RUN', 'runtime_host': 'NOT_ASSEMBLED'}


def checkpoint_worktree_readiness(facts):
    """Read-only diagnostics for the actual configured stageable paths."""
    from loommode.tools.git import GitRuntime
    from loommode.codex.errors import LoomModeError

    policy = facts['stage_policy']
    if not facts['value']['grants']['local_commit_authorized']:
        return {}
    try:
        git = GitRuntime(policy.workspace, stageable=policy.stageable_paths, commit_messages=())
        return {task: git.stage_readiness(list(task_policy.stageable_paths))
                for task, task_policy in facts['task_policies'].items()}
    except (LoomModeError, OSError):
        return {'status': 'PROBE_UNAVAILABLE'}


def _assemble_engine(facts, artifacts, state, adapter, *, api_adapter=None, scope_ref=None, soft_window_policy=None):
    from loommode.tools.runtime import ToolPolicy, ToolProfile
    from loommode.roles.runtime import RoleRuntime, current_verified_profiles
    from loommode.workflow.executor import ExecutorRuntime
    from loommode.workflow.engine import WorkflowEngine
    from loommode.workflow.transitions import Role

    value, workspace = facts['value'], facts['roots']['workspace']
    profiles = current_verified_profiles()
    policy = facts['stage_policy']
    role_policy = ToolPolicy(workspace, ToolProfile.READ_ONLY_REVIEW, policy.readable_paths,
                             test_specs=policy.test_specs, public_math_research=policy.public_math_research)
    roles = RoleRuntime(adapter, {Role(k): v for k, v in facts['role_paths'].items()},
                        role_policy, profiles, value['stage_id'])
    verifier = facts['caller_verification']
    followup_ref = verifier.followup_ref if verifier else None
    shared_tasks = verifier is not None and verifier.stage_task_message is not None
    executor = ExecutorRuntime(adapter, policy, facts['task_policies'], profiles,
                               task_policy_provider=verifier.followup_policy if followup_ref or shared_tasks else None)
    if api_adapter is not None:
        from .model_routing import HostModelRouting
        from loommode.roles.deepseek_runtime import DeepSeekHandoffRuntime
        from loommode.roles.runtime import ModelProfiles

        def api_profiles(model):
            return ModelProfiles(dict.fromkeys(profiles.defaults, (model, 'none')), {(model, 'none')})

        api = value['api_runtime']
        runtime = DeepSeekHandoffRuntime(api_adapter)
        if api_adapter is adapter:
            selected = api_profiles(api['executor']) if 'executor' in api else None
            routing = HostModelRouting.default_runtime(runtime, api_profiles(api['driver']), executor_profiles=selected)
        else:
            routing = HostModelRouting.default_runtime(roles.runtime, profiles,
                executor_runtime=runtime, executor_profiles=api_profiles(api['executor']))
        routing.bind(roles, executor)
    engine = WorkflowEngine(state, facts['state_store'], artifacts, roles, executor, facts['authorities'],
                            stage_authorization_ref=value['stage_authorization_ref'],
                            local_commit_authorized=value['grants']['local_commit_authorized'],
                            scope_grant_refs=tuple(dict.fromkeys(ref for ref in (scope_ref, followup_ref) if ref)))
    if followup_ref or shared_tasks:
        verifier.followup_engine = engine
    engine.caller_verification = verifier
    engine.soft_window_policy = soft_window_policy
    roles.caller_verification = verifier
    roles.caller_verification_authorities = engine.authority
    return engine


def _bootstrap_artifacts(facts, phase_grant=None, *, initialize_ledger=False):
    from .cli import _process_store

    value, records = facts['value'], facts['roots']['records_root']
    guard = lambda path: _output_path(records, path)
    if phase_grant is None:
        return _process_store(records, value['project'], value['stage_id'], facts['parts'],
                              namespace_guard=guard)

    key = 'MAJOR_PHASE_ISSUE_LEDGER'
    cycle, group, _ = facts['parts']
    ledger = records / 'Issue-Ledger' / cycle / group / 'Major-Phase.json'
    guard(ledger)
    store = _process_store(records, value['project'], value['stage_id'], facts['parts'],
                           namespace_guard=guard, maintenance_targets={key: ledger},
                           maintenance_authorities={key: {phase_grant.authority_ref}})
    if initialize_ledger:
        seed = json.dumps({'major_phase': phase_grant.major_phase, 'issues': {}}).encode('utf-8')
        reference = store._publish(ledger, seed, immutable=True)
        store.target_digests[key] = reference.rsplit('#sha256=', 1)[1]
    elif key not in store.target_digests:
        raise WorkflowError('successor lacks the initialized Major Phase ledger')
    return store


def create_host(path, *, expected_sha256, canonical_context, phase_caller_factory=None):
    """Called only by the reviewed hash-pinned factory under its original lease."""
    from loommode.codex.adapter import AdapterConfig, ThinCodexAdapter
    from loommode.codex.app_server import BinaryPolicy
    from loommode.codex.context import ResourceState
    from loommode.workflow.state import WorkflowState
    from .decision import DecisionEntry
    from .driver import DecisionHost
    from .state_view import StateProjection
    from .supervisor import SupervisorHost
    source = getattr(canonical_context, 'restart_source', None)
    facts = inspect_config(path, expected_sha256=expected_sha256, restart=source is not None)
    value, roots = facts['value'], facts['roots']
    phase = facts.get('phase')
    if phase and (not callable(phase_caller_factory) or 'implementation' in canonical_context._binding):
        raise WorkflowError('phase assembly requires its finite Caller before any Client can connect')
    binding = canonical_context._binding
    authority_text = facts['authorities'][value['stage_authorization_ref']]
    if (binding['project'] != value['project'] or binding['stage_id'] != value['stage_id']
            or Path(binding['workspace']).resolve() != roots['workspace']
            or binding['stage_authorization_ref'] != value['stage_authorization_ref']
            or binding['stage_authorization_sha256'] != hashlib.sha256(authority_text.encode('utf-8')).hexdigest()
            or binding['grants'] != value['grants']):
        raise WorkflowError('factory configuration and canonical Authority binding disagree')
    adapter = api_adapter = engine = None
    try:
        if phase:
            canonical_context._verify_lease()
        artifacts = _bootstrap_artifacts(facts, phase[0] if phase else None, initialize_ledger=bool(phase))
        restart = CheckpointRestart(facts, artifacts, binding, expected_sha256) if value.get('checkpoint_restart') else None
        state = WorkflowState(value['project'], value['stage_id'])
        run_id = closed_receipt = None
        if source is not None:
            canonical_context._verify_lease()
            state, closed_receipt = restart.validate(source)
        registry = _registry(roots['runtime_root'], facts['registry_path'], restart=source is not None)
        if closed_receipt is not None:
            if _file_pin(roots['runtime_root'], facts['registry_path']) != closed_receipt['registry_sha256']:
                raise WorkflowError('checkpoint Registry changed while loading')
            if any(record.resource_state != ResourceState.RELEASED for record in registry.all()):
                raise WorkflowError('checkpoint restart refuses unreleased prior Contexts')
            run_id = 'M' + uuid4().hex
            restart.consume(source, run_id)
            # Old references are historical. The new runtimes start without owned Contexts.
        api = value.get('api_runtime')
        if api:
            from loommode.roles.deepseek_runtime import DeepSeekAdapter
            canonical_context._verify_lease()
            ledger = _output_path(roots['runtime_root'], roots['runtime_root'] / 'deepseek-calls.jsonl')
            if ledger.exists():
                raise WorkflowError('API dispatch ledger already exists')
            api_adapter = DeepSeekAdapter(roots['workspace'], registry, ledger, canonical_context.writer_lease,
                                          {api[key] for key in ('driver', 'executor') if key in api})
        if 'codex' in value:
            adapter = ThinCodexAdapter.from_binary(
                binary_policy=BinaryPolicy(facts['binary'], tuple(value['codex']['supported_versions'])),
                process_cwd=roots['workspace'], allowed_workspace_roots=(roots['workspace'],), registry=registry,
                config=AdapterConfig(executor_workspace_development=True,
                                     bounded_host_file_edits=value['codex'].get('bounded_host_file_edits', False)),
                without_app_tools_bridge=True)
        else:
            adapter = api_adapter
        phase_ref = phase[0].authority_ref if phase else None
        windows = phase[2] if phase else facts.get('soft_window_policy')
        engine = _assemble_engine(facts, artifacts, state, adapter, api_adapter=api_adapter,
                                  scope_ref=phase_ref, soft_window_policy=windows)
        engine._checkpoint_restarted = closed_receipt is not None
        entry = DecisionEntry(StateProjection(project=value['project'], stage_id=value['stage_id'],
            workspace=roots['workspace'], artifacts=artifacts, registry=registry,
            state_provider=lambda: engine.state, source_ref=str(facts['state_store'].path),
            authority_materials=engine.authority, is_busy=lambda: engine._busy))
        decision = DecisionHost(entry, engine, allow_progress=value['grants']['allow_progress'],
                                allow_owner_events=value['grants']['allow_owner_events'])
        managed = SupervisorHost(decision, run_id=run_id) if run_id else decision
        host = canonical_context.register_host(managed)
        host._checkpoint_restart = restart
        if phase:
            grant, stages, windows = phase
            for successor, _ in stages[1:]:
                successor_state = WorkflowState(value['project'], successor['value']['stage_id'])
                candidate = _assemble_engine(successor, _bootstrap_artifacts(successor, grant), successor_state,
                                             adapter, api_adapter=api_adapter, scope_ref=phase_ref, soft_window_policy=windows)
                host.register_stage_candidate(candidate)
            host.bind_phase_caller(phase_caller_factory(host, grant, stages))
            if grant.open_ended:
                def next_candidate(stage_id):
                    successor = host._phase_caller.prepare_next_stage(stage_id)
                    stage_state = WorkflowState(value['project'], stage_id)
                    return _assemble_engine(successor, _bootstrap_artifacts(successor, grant),
                                            stage_state, adapter, api_adapter=api_adapter,
                                            scope_ref=phase_ref, soft_window_policy=windows)

                host._open_phase_candidate = next_candidate
        if closed_receipt is not None:
            host._checkpoint_restart_inputs = closed_receipt['caller']
            host._checkpoint_origin = {'run_id': source[0], 'sha256': source[1],
                                       'checkpoint': closed_receipt['checkpoint']}
            canonical_context.restart_completed = True
        if api and api['connect_on_assembly']:
            api_adapter.connect()
        if 'codex' in value and value['codex'].get('connect_on_assembly', False):
            # Ownership and cleanup registration precede any app-server launch.
            # The explicit flag selects behavior; actual Stage/Task authority and
            # canonical grants remain the source of permission.
            adapter.connect()
        return host
    except BaseException:
        if canonical_context.host is not None:
            # Original canonical failure cleanup now owns the registered Host;
            # it retains the Writer lease if closure cannot be proved.
            raise
        if engine is not None:
            engine.close_resources()
        else:
            if adapter is not None:
                adapter.close()
            if api_adapter is not None and api_adapter is not adapter:
                api_adapter.close()
        raise


def _file_pin(root, path):
    path = _output_path(root, path)
    if not path.is_file():
        raise WorkflowError('restart requires a regular management store')
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _verified_head(state, artifacts, workspace, authority):
    if (state.current_node != Node.TASK_SELECTION.value
            or state.last_completed_activity != Node.TASK_COMPLETE.value
            or state.in_flight_activity or state.waiting_human or state.stage_closed
            or state.active_blocker_id or state.pending_override or not state.task_id):
        raise WorkflowError('restart requires an idle Task selection after a finished checkpoint')
    report = state.latest_execution_report_ref
    accepted = state.acceptance_ref
    checkpoint = state.task_checkpoint_refs.get(state.task_id)
    history = task_closure_history(artifacts, state.used_task_ids, state.artifact_refs,
                                   state.task_checkpoint_refs, state.task_relationships)
    row = history.get(state.task_id, {})
    if (row.get('disposition') != 'CHECKPOINTED' or not checkpoint or not report or not accepted
            or row['checkpoint_ref'] != checkpoint or report not in row['evidence_refs']):
        raise WorkflowError('restart requires the actual latest accepted Task checkpoint')

    for refs in state.artifact_refs.values():
        for ref in refs:
            artifacts.read(ref)
    artifacts.assert_task_reference(accepted, 'ACCEPTANCE', state.task_id)
    if artifacts.read_json(accepted).get('action') != 'TASK_ACCEPTED':
        raise WorkflowError('restart checkpoint acceptance is missing')
    proof = artifacts.read_json(checkpoint)
    if proof['origin'] == 'HOST_NO_DEV_CHANGE':
        evidence = proof['evidence']
        verify_saved_no_commit(artifacts, evidence, project=state.project, stage_id=state.stage_id,
                               task_id=state.task_id, workspace=workspace, authority=authority)
        expected = evidence['verified_inventory']
    elif proof['origin'] == 'HOST_COMMIT_RECEIPT' and proof['receipt'] == state.commit_receipt:
        expected = None
    else:
        raise WorkflowError('unsupported restart checkpoint disposition')
    intent = artifacts.read_json(state.formal_task_intent_ref)
    inventory = GitRuntime(workspace, stageable=(), commit_messages=()).inventory()
    require_clean_inventory(inventory, workspace=str(workspace), scope=intent['scope'])
    if expected is not None and inventory != expected:
        raise WorkflowError('workspace drift after the no-change checkpoint')
    if expected is None and inventory['head'] != proof['receipt']['commit_hash']:
        raise WorkflowError('workspace HEAD differs from the accepted commit')
    return {'task_id': state.task_id, 'checkpoint_ref': checkpoint, 'head': inventory['head'],
            'inventory_sha256': _digest(inventory)}


class CheckpointRestart:
    """The same pinned factory validates and consumes a normal close once."""

    def __init__(self, facts, artifacts, binding, config_sha256):
        self.store = facts['state_store']
        self.registry = facts['registry_path']
        self.root = facts['roots']['runtime_root']
        self.workspace = facts['roots']['workspace']
        self.authority = facts['authorities']
        self.artifacts = artifacts
        self.binding = _digest(binding)
        self.config_sha256 = config_sha256

    def _path(self, run_id):
        return _output_path(self.root, self.store.path.with_name(f'{identity(run_id)}.restart.json'))

    def _snapshot(self, state, state_sha256):
        return {
            'binding_sha256': self.binding, 'configuration_sha256': self.config_sha256,
            'project': state.project, 'stage_id': state.stage_id, 'node': state.current_node,
            'state_sha256': state_sha256, 'registry_sha256': _file_pin(self.root, self.registry),
            'checkpoint': _verified_head(state, self.artifacts, self.workspace, self.authority),
        }

    def prepare_close(self, supervisor, caller):
        host, state = supervisor.host, supervisor.host.engine.state
        if (supervisor._phase != 'WAITING' or supervisor._automatic or supervisor._failure
                or supervisor._operation or supervisor._pending or supervisor._started_workers != supervisor._joined_workers
                or host.stop_requested or host.windows.current or host.engine._busy):
            raise WorkflowError('checkpoint close requires an idle joined manual Supervisor')
        if state.active_grant != host.engine.stage_grant.as_dict() or not caller:
            raise WorkflowError('checkpoint restart currently requires the original Stage grant and Caller')
        expected_state = _file_pin(self.root, self.store.path)
        persisted = self.store.read_checkpoint(expected_sha256=expected_state)
        if persisted.as_dict() != state.as_dict():
            raise WorkflowError('live and persisted checkpoint State differ')
        return {'state_sha256': expected_state,
                'checkpoint': _verified_head(state, self.artifacts, self.workspace, self.authority),
                'caller': caller.checkpoint_snapshot()}

    def publish_closed(self, supervisor, caller, prepared):
        state = self.store.read_checkpoint(expected_sha256=prepared['state_sha256'])
        adapters = supervisor.host.engine.owned_adapters()
        if (supervisor._phase != 'CLOSED' or not adapters
                or any(not adapter.close_receipt or not adapter.close_receipt.get('released') for adapter in adapters)
                or caller.checkpoint_snapshot(check_live=False) != prepared['caller']):
            raise WorkflowError('owned app-server closure or original Caller checkpoint is unproved')
        snapshot = self._snapshot(state, prepared['state_sha256'])
        if snapshot['checkpoint'] != prepared['checkpoint']:
            raise WorkflowError('checkpoint changed during process closure')
        run_id = supervisor.run_id
        path = self._path(run_id)
        if path.exists():
            raise WorkflowError('restart checkpoint already exists for this Host')
        atomic_json(path, {'origin': 'HOST_CLOSED_COMMITTED_BOUNDARY', 'schema_version': 1,
                           'run_id': run_id, **snapshot, 'caller': prepared['caller']})
        return {'run_id': run_id, 'path': str(path), 'sha256': _file_pin(self.root, path)}

    def validate(self, source):
        run_id, pin = source
        path = self._path(run_id)
        if not re.fullmatch('[0-9a-f]{64}', pin) or _file_pin(self.root, path) != pin:
            raise WorkflowError('restart receipt identity changed')
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != pin:
            raise WorkflowError('restart receipt changed while reading')
        receipt = json.loads(raw, object_pairs_hook=unique_json_object)
        state = self.store.read_checkpoint(expected_sha256=receipt['state_sha256'])
        expected = {'origin': 'HOST_CLOSED_COMMITTED_BOUNDARY', 'schema_version': 1,
                    'run_id': run_id, **self._snapshot(state, receipt['state_sha256']),
                    'caller': receipt['caller']}
        if receipt != expected:
            raise WorkflowError('closed checkpoint, workspace, Stage or Registry changed')
        return state, receipt

    def consume(self, source, new_run_id):
        path = self._path(source[0]).with_suffix('.claim.json')
        _output_path(self.root, path)
        try:
            with path.open('x', encoding='utf-8') as stream:
                json.dump({'checkpoint_sha256': source[1], 'new_run_id': identity(new_run_id),
                           'claimed_at_utc': datetime.now(timezone.utc).isoformat()}, stream)
                stream.flush()
                os.fsync(stream.fileno())
        except FileExistsError as exc:
            raise WorkflowError('closed checkpoint already claimed; never replay') from exc

    def record_reopened(self, supervisor):
        engine = supervisor.host.engine
        source = supervisor._checkpoint_origin
        caller = supervisor._agent_test_caller.checkpoint_snapshot()
        state_digest = _file_pin(self.root, self.store.path)
        known, receipt = self.validate((source['run_id'], source['sha256']))
        if known.as_dict() != engine.state.as_dict() or caller != receipt['caller']:
            raise WorkflowError('reopened Host does not retain the accepted State and Caller evidence')
        value = {'origin': 'HOST_REOPENED_CLOSED_CHECKPOINT', 'project': known.project,
                 'stage_id': known.stage_id, 'workspace': str(self.workspace), 'node': known.current_node,
                 'old_run_id': source['run_id'], 'new_run_id': supervisor.run_id,
                 'closed_checkpoint_sha256': source['sha256'], 'restored_state_sha256': state_digest,
                 'checkpoint': receipt['checkpoint'], 'prior_caller_ledger_sha256': caller['ledger_head'],
                 'prior_caller_ledger_events': caller['ledger_count'], 'permissions_expanded': False}
        state = copy.deepcopy(engine.state)
        ref = engine.artifacts.save('DECISION', json.dumps(value, ensure_ascii=False))
        state.artifact_refs.setdefault(value['origin'], []).append(ref)
        engine.store.save(state)
        engine.state = state
        source['verification_ref'] = ref
