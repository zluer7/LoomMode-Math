"""Generate pinned one-Task configuration only; inert unless explicitly activated.

Original Owner Stage/resource/supplement files are supplied independently.
This tool never writes Owner authorization, relay attestation or business files.
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from loommode.host.bootstrap import (CallerVerification, _binary, _pinned, _regular, _directory, _output_path,
                                     checkpoint_worktree_readiness, inspect_config)
from loommode.workflow.errors import WorkflowError
from loommode.workflow.state import unique_json_object


def pin(path):
    original = _regular(Path(path))  # Inspect original spelling before resolve.
    return {'path': str(original.resolve(strict=True)),
            'sha256': hashlib.sha256(original.read_bytes()).hexdigest()}


def put(path, value):
    raw = value if isinstance(value, str) else json.dumps(value, indent=2)
    with Path(path).open('x', encoding='utf-8', newline='\n') as stream:
        stream.write(raw + '\n')
    return pin(path)


def _resolve_codex_installation(codex):
    binary = codex.get('binary') if isinstance(codex, dict) else None
    if (not isinstance(binary, dict) or set(binary) != {'path', 'sha256'}
            or not isinstance(binary['path'], str)):
        raise WorkflowError('explicit pinned binary required')
    alias = Path(binary['path'])
    if not alias.is_absolute():
        raise WorkflowError('absolute binary path required')
    try:
        physical = {**binary, 'path': str(alias.resolve(strict=True))}
        _binary(physical)
    except (OSError, RuntimeError) as error:
        raise WorkflowError('could not resolve and read Codex installation binary') from error
    return {**codex, 'binary': physical}


def prepare(request_path, target, *, activate=False, owner_source_sha256=None):
    request_pin = pin(request_path)
    request = json.loads(_pinned(request_pin)[1], object_pairs_hook=unique_json_object)
    fields = {'project','stage_id','task_id','caller_id','workspace','records_root','runtime_root',
              'records_tuple','owner_source','stage_authority','resource_authorization',
              'policy'}
    optional = {'codex', 'api_runtime', 'followup_scope_grant', 'local_commit_authorized', 'checkpoint_restart', 'public_math_research',
                'soft_window_policy', 'followup_verification_checkpoint', 'resource_supplement', 'first_task_writable', 'phase_authority'}
    if not isinstance(request, dict) or not fields <= set(request) <= fields | optional:
        raise WorkflowError('explicit one-Task setup request schema required')
    if not {'codex', 'api_runtime'} & request.keys():
        raise WorkflowError('explicit Codex or API runtime required')
    local_commit = request.get('local_commit_authorized', False)
    if type(local_commit) is not bool:
        raise WorkflowError('local checkpoint authorization must be explicit')
    if 'checkpoint_restart' in request and request['checkpoint_restart'] is not True:
        raise WorkflowError('checkpoint restart opt-in must be explicit')
    followup_pin = request.get('followup_scope_grant')
    if 'followup_scope_grant' in request:
        _pinned(followup_pin)
    originals = {key: _pinned(request[key])[1] for key in
                 ('owner_source','stage_authority','resource_authorization','resource_supplement') if key in request}
    if any(not body.strip() for body in originals.values()):
        raise WorkflowError('nonempty independently supplied original authority required')
    if activate and owner_source_sha256 != request['owner_source']['sha256']:
        raise WorkflowError('explicit current Owner-source pin required for activation')
    resource = json.loads(originals['resource_authorization'], object_pairs_hook=unique_json_object)
    identity = {k: request[k] for k in ('project','stage_id','task_id','workspace','caller_id')}
    if any(resource.get(k) != v for k,v in identity.items()):
        raise WorkflowError('actual Owner resource identity differs from requested setup')
    # Source originals refer to these fixed local names, never to mutable spend.
    expected = {'owner_source_ref':'owner-original', 'preparation_ref':'prepared-inputs'}
    if 'resource_supplement' in originals:
        expected['supplement_ref'] = 'resource-supplement'
    elif resource.get('supplement_ref') is not None:
        raise WorkflowError('resource refers to a missing original supplement')
    if any(resource.get(k) != v for k,v in expected.items()):
        raise WorkflowError('resource original must select exact distinct immutable sources')
    limits = resource['limits']
    CallerVerification.validate_limits(limits)
    for key in ('workspace','records_root','runtime_root'):
        _directory(request[key])
    target = Path(target).absolute()
    _output_path(target.parent, target)
    if target.exists() or target.is_relative_to(ROOT):
        raise WorkflowError('new external management input directory required')
    for key in ('workspace','records_root','runtime_root'):
        root = Path(request[key])
        if target.is_relative_to(root) or root.is_relative_to(target):
            raise WorkflowError('management inputs must be disjoint from live stores/workspace')
    runtimes = {}
    if 'codex' in request:
        runtimes['codex'] = {**_resolve_codex_installation(request['codex']), 'connect_on_assembly': activate}
    if 'api_runtime' in request:
        if not isinstance(request['api_runtime'], dict):
            raise WorkflowError('API runtime settings must be an object')
        runtimes['api_runtime'] = {**request['api_runtime'], 'connect_on_assembly': activate}
    stage_paths = request['policy']['writable']
    scope = request.get('first_task_writable', stage_paths)
    if (not isinstance(scope, list) or not scope or any(not isinstance(path, str) for path in scope)
            or len(set(scope)) != len(scope) or not set(scope) <= set(stage_paths)):
        raise WorkflowError('first Task writable paths must be a nonempty ordered subset of the Stage grant')
    target.mkdir(parents=True)
    prep = {'origin':'CALLER_PREPARATION_MANIFEST', **identity, 'scope':scope,
            'pins':{'setup-request':request_pin,'caller-helper':pin(ROOT/'tools/agent_test_caller.py'),
                    'setup-helper':pin(Path(__file__))}}
    authorities = {'owner-original':request['owner_source'],'owner-stage':request['stage_authority'],
                   'approved-resources':request['resource_authorization'],
                   'prepared-inputs':put(target/'prepared-inputs.json', prep)}
    if 'resource_supplement' in originals:
        authorities['resource-supplement'] = request['resource_supplement']
    if 'phase_authority' in request:
        _pinned(request['phase_authority'])
        authorities['owner-phase'] = request['phase_authority']
    caller = {'origin':'CALLER_VERIFICATION_INPUT', **identity,
              'resource_ref':'approved-resources', 'approved_limits':limits, 'scope':scope, **expected}
    authorities['caller-input'] = put(target/'caller-input.json', caller)
    policy = request['policy']
    if not activate and local_commit:
        policy = {key: policy[key] for key in ('readable', 'writable', 'tests')}
    task_policy = {**policy, 'writable': scope}
    if 'stageable' in policy:
        task_policy['stageable'] = [path for path in policy['stageable'] if path in scope]
    if any(message.startswith('[{task_id}] ') for message in policy.get('commit_messages', ())):
        task_policy['commit_messages'] = [
            message.replace('[{task_id}]', f'[{request["task_id"]}]', 1)
            if message.startswith('[{task_id}] ') else message for message in policy['commit_messages']]
    config = {'schema_version':1, **{k:request[k] for k in ('project','stage_id','workspace','records_root','runtime_root','records_tuple')},
              'stage_authorization_ref':'owner-stage', 'authorities':authorities,
              'roles':{role:pin(ROOT/'config/roles'/(role+'.md')) for role in ('Promoter','Constraint','Discussant','Decision')},
              **runtimes,
              'policy':policy, 'task_policies':{request['task_id']:task_policy},
              'grants':{'allow_progress':bool(activate),'allow_owner_events':bool(activate),'local_commit_authorized':bool(activate and local_commit)},
              'caller_verification_ref':'caller-input'}
    if followup_pin is not None:
        authorities['owner-followups'] = followup_pin
        config['followup_scope_grant_ref'] = 'owner-followups'
    if 'followup_verification_checkpoint' in request:
        if request['followup_verification_checkpoint'] is not True or followup_pin is None:
            raise WorkflowError('verification checkpoint requires explicit existing followup scope')
        if activate:
            config['followup_verification_checkpoint'] = True
    if activate and request.get('checkpoint_restart'):
        config['checkpoint_restart'] = True
    if 'public_math_research' in request:
        _pinned(request['public_math_research'])
        if activate:
            authorities['public-math-research'] = request['public_math_research']
            config['public_math_research_ref'] = 'public-math-research'
    if 'soft_window_policy' in request:
        _pinned(request['soft_window_policy'])
        if activate:
            authorities['stage-review-policy'] = request['soft_window_policy']
            config['soft_window_policy_ref'] = 'stage-review-policy'
    config_pin = put(target/'bootstrap.json', config)
    # Full original validation before the factory is ever imported. A failed
    # generation is left as evidence and cannot overwrite or activate old output.
    facts = inspect_config(config_pin['path'], expected_sha256=config_pin['sha256'])
    readiness = checkpoint_worktree_readiness(facts)
    helper_pin = pin(ROOT/'tools/agent_test_caller.py')
    factory = '''"""Generated reviewed first-use factory; not an authorization source."""
import hashlib
import importlib.util
import json
from pathlib import Path
from loommode.host.bootstrap import create_host as assemble
CANONICAL_FACTORY_API = 1
CONFIG = %r
REQUEST = %r
CALLER = %r
ACTIVE = %r
def create_host(*, canonical_context):
    supervisor = assemble(CONFIG['path'], expected_sha256=CONFIG['sha256'], canonical_context=canonical_context)
    if ACTIVE:
        if hashlib.sha256(Path(CALLER['path']).read_bytes()).hexdigest() != CALLER['sha256']:
            raise ValueError('caller helper source drift')
        spec = importlib.util.spec_from_file_location('loommode_one_task_caller', CALLER['path'])
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        config = json.loads(Path(CONFIG['path']).read_text(encoding='utf-8'))
        supervisor._agent_test_caller = module.install(supervisor, config=config, request_pin=REQUEST)
    return supervisor
''' % (config_pin, request_pin, helper_pin, bool(activate and 'codex' in request))
    factory_pin = put(target/'factory.py', factory)
    normalized_authority = originals['stage_authority'].decode('utf-8-sig')
    binding = {'schema_version':1,'project':request['project'],'stage_id':request['stage_id'],
               'workspace':request['workspace'],'stage_authorization_ref':'owner-stage',
               'stage_authorization_sha256':hashlib.sha256(normalized_authority.encode()).hexdigest(),
               'decision_role':'Decision','grants':config['grants'],
               'runtime':{'kind':'development','source_root':str(ROOT/'src'),
                          'approval_ref':'owner-original'},'factory':factory_pin}
    result={'origin':'ONE_TASK_SETUP_CONFIGURATION_ONLY','active':bool(activate),
            'authority_authenticated':False,'request_pin':request_pin,'config':config_pin,
            'factory':factory_pin,'new_inputs':str(target),'model_calls':0,
            'limits':'Pins and activation flags do not authenticate or create Owner permission. Actual later Owner authorization is required. No relay attestation/accounting/State/model launch was generated.'}
    if readiness:
        result['checkpoint_worktree_readiness'] = readiness
    put(target/'SETUP.json', result)
    put(target/'canonical-binding.json', binding)
    return result


def prepare_phase(request_path, target, *, owner_source_sha256):
    """Compose existing pinned Stage setups into one finite canonical binding."""
    request_pin = pin(request_path)
    request = json.loads(_pinned(request_pin)[1], object_pairs_hook=unique_json_object)
    required = {'origin', 'scope_grant_ref', 'stages'}
    if (not isinstance(request, dict) or not required <= set(request) <= required | {'review_policy'}
            or request['origin'] != 'LOOMMODE_PHASE_SETUP_REQUEST'
            or not isinstance(request['stages'], list) or len(request['stages']) < 2):
        raise WorkflowError('phase setup requires an ordered list of approved Stage setup receipts')
    selected = []
    for setup_pin in request['stages']:
        setup = json.loads(_pinned(setup_pin)[1], object_pairs_hook=unique_json_object)
        if (not isinstance(setup, dict) or setup.get('origin') != 'ONE_TASK_SETUP_CONFIGURATION_ONLY'
                or setup.get('active') is not True or 'config' not in setup or 'request_pin' not in setup):
            raise WorkflowError('phase requires previously prepared active Stage inputs')
        config_pin = setup['config']
        _pinned(config_pin)
        _pinned(setup['request_pin'])
        facts = inspect_config(config_pin['path'], expected_sha256=config_pin['sha256'])
        verifier = facts['caller_verification']
        if (not verifier or 'phase' in facts or 'soft_window_policy' in facts
                or verifier._pins[verifier._input['owner_source_ref']]['sha256'] != owner_source_sha256):
            raise WorkflowError('phase setup requires the same explicit original Owner and separate Stage inputs')
        selected.append((facts['value'], setup['request_pin']))

    review_pin = request.get('review_policy')
    if 'review_policy' in request:
        _pinned(review_pin)
    root, root_request = selected[0]
    target = Path(target).absolute()
    _output_path(target.parent, target)
    if target.exists() or target.is_relative_to(ROOT):
        raise WorkflowError('new external phase input directory required')
    for value, _ in selected:
        for key in ('workspace', 'records_root', 'runtime_root'):
            path = Path(value[key])
            if target.is_relative_to(path) or path.is_relative_to(target):
                raise WorkflowError('phase inputs must be disjoint from live stores/workspace')

    target.mkdir(parents=True)
    if review_pin is not None:
        for value, _ in selected:
            if 'phase-review-policy' in value['authorities']:
                raise WorkflowError('phase review authority reference is already in use')
            value['authorities']['phase-review-policy'] = review_pin
    successors = [{'config': put(target / ('stage-' + value['stage_id'] + '.json'), value), 'request': stage_request}
                  for value, stage_request in selected[1:]]
    root['phase'] = {'authority_ref': request['scope_grant_ref'], 'request': root_request, 'successors': successors}
    if review_pin is not None:
        root['phase']['review_policy_ref'] = 'phase-review-policy'
    config_pin = put(target / 'bootstrap.json', root)
    facts = inspect_config(config_pin['path'], expected_sha256=config_pin['sha256'])
    role_factory = ROOT / 'tools' / 'loommode_codex_factory.py'
    template = _pinned(pin(role_factory))[1].decode('utf-8')
    template = template.replace("'REPLACE_WITH_ABSOLUTE_APPROVED_BOOTSTRAP_JSON'", repr(config_pin['path']))
    template = template.replace('REPLACE_WITH_EXACT_RAW_CONFIG_SHA256', config_pin['sha256'])
    template = template.replace('PHASE_CALLER_PIN = None', 'PHASE_CALLER_PIN = ' + repr(pin(ROOT / 'tools' / 'agent_test_caller.py')))
    factory = put(target / 'factory.py', template)
    ref = root['stage_authorization_ref']
    owner_ref = facts['caller_verification']._input['owner_source_ref']
    result = {'origin': 'PHASE_SETUP_CONFIGURATION_ONLY', 'request_pin': request_pin,
              'config': config_pin, 'factory': factory, 'stages': list(facts['phase'][0].stage_ids),
              'model_calls': 0, 'authority_authenticated': False}
    put(target / 'SETUP.json', result)
    put(target / 'canonical-binding.json', {'schema_version': 1,
        **{key: root[key] for key in ('project', 'stage_id', 'workspace', 'grants', 'stage_authorization_ref')},
        'stage_authorization_sha256': hashlib.sha256(facts['authorities'][ref].encode()).hexdigest(),
        'decision_role': 'Decision', 'runtime': {'kind': 'development', 'source_root': str(ROOT / 'src'),
                                                'approval_ref': owner_ref}, 'factory': factory})
    return result


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    requests = parser.add_mutually_exclusive_group(required=True)
    requests.add_argument('--request', type=Path)
    requests.add_argument('--phase-request', type=Path)
    parser.add_argument('--target',type=Path,required=True)
    parser.add_argument('--activate',action='store_true',help='Only after actual later Owner authorization; never for offline installation')
    parser.add_argument('--owner-source-sha256')
    args=parser.parse_args(argv)
    if args.phase_request:
        if not args.activate or not args.owner_source_sha256:
            parser.error('phase preparation requires the approved activation and current Owner-source digest')
        result = prepare_phase(args.phase_request, args.target, owner_source_sha256=args.owner_source_sha256)
    else:
        result = prepare(args.request, args.target, activate=args.activate,
                         owner_source_sha256=args.owner_source_sha256)
    print(json.dumps(result, indent=2))


if __name__=='__main__':
    main()
