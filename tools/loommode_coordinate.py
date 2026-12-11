"""Prepare and operate an authorized LoomMode first-use written-proof project."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep

from agent_test_setup import prepare, pin, put
from loommode.host.bootstrap import CallerVerification, _binary, _output_path, _pinned
from loommode.host.canonical import main as canonical
from loommode.workflow.errors import WorkflowError
from loommode.workflow.governance import stage_tuple

ROOT = Path(__file__).resolve().parent.parent
PROOF_TEMPLATE = "# Proof report\n\nPENDING\n"


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def check_intake(intake, profile):
    required = {'stage_id', 'owner_source', 'authorized_at_utc', 'local_commit_authorized'}
    windows = {'review_seconds', 'acceptance_seconds'}
    optional = {'valid_until_utc', 'limits'} | windows
    if (not required <= set(intake) <= required | optional
            or intake['local_commit_authorized'] is not True
            or set(intake) & windows not in (set(), windows)):
        raise WorkflowError('explicit written-proof authority and local result checkpoint permission required')
    _pinned(intake['owner_source'])
    if set(profile) != {'codex', 'python'}:
        raise WorkflowError('trusted profile must pin Python and configure an existing Codex installation')
    python = _binary(profile['python'])
    limits = intake.get('limits', {})
    CallerVerification.validate_limits(limits)
    try:
        CallerVerification.expiry({**intake, 'limits': limits})
    except (TypeError, ValueError, OverflowError) as error:
        raise WorkflowError('original authorization is not currently valid') from error
    for key, cap in (('review_seconds', 1800), ('acceptance_seconds', 3600)):
        if key in intake and (type(intake[key]) is not int or not 1 <= intake[key] <= cap):
            raise WorkflowError('invalid explicitly requested owner window')
    return python


def prepare_project(directory, problem, intake, profile):
    python = check_intake(intake, profile)
    stage_id = intake['stage_id']
    parts = stage_tuple(stage_id)
    _output_path(directory.absolute().parent, directory.absolute())
    directory = directory.resolve()
    if directory.exists() and (not directory.is_dir() or any(directory.iterdir())):
        raise WorkflowError('new empty independent project directory required')
    raw_problem = problem.read_bytes()
    if not raw_problem.decode('utf-8-sig').strip():
        raise WorkflowError('nonempty UTF-8 authoritative problem required')
    workspace = directory / 'Workspace'
    records = directory / 'Records'
    runtime = directory / 'Runtime'
    inputs = directory / 'Inputs'
    for folder in (workspace, records, runtime, inputs):
        folder.mkdir(parents=True, exist_ok=False)
    statement = workspace / 'problem.md'
    statement.write_bytes(raw_problem)
    (workspace / 'proof.md').write_text(PROOF_TEMPLATE, encoding='utf-8')
    fixed = workspace / 'fixed_check.py'
    fixed.write_text(
        'from hashlib import sha256\nfrom pathlib import Path\n'
        f'assert sha256(Path("problem.md").read_bytes()).hexdigest() == {pin(statement)["sha256"]!r}\n'
        'report = Path("proof.md").read_text(encoding="utf-8")\n'
        'assert "PENDING" not in report\n'
        'assert all(label in report for label in ("## Statement", "## Proof", "## Scope and limitations"))\n'
        'print("Frozen statement and report structure verified. Proof requires independent review.")\n',
        encoding='utf-8', newline='\n')
    for argv in (['init', '-q'], ['config', '--local', 'user.name', 'LoomMode local checkpoint'],
                 ['config', '--local', 'user.email', 'loommode-local@example.invalid'],
                 ['add', '--', 'problem.md', 'proof.md', 'fixed_check.py'],
                 ['commit', '-qm', 'Pin the original mathematical problem and fixed check']):
        subprocess.run(['git', *argv], cwd=workspace, check=True)
    task_id = stage_id + '-A1'
    stage_path = inputs / 'stage-authority.md'
    stage_path.write_text(
        f'# {stage_id} written mathematical proof\n\n'
        'Use problem.md as the sole frozen original. Preserve scope and assumptions.\n'
        f'Plan a NORMAL Task {task_id} with exact scope ["proof.md"]. Cite owner-stage and any original '
        'authority references supplied by the Host for the Intent. Use only the admitted Host writer.\n'
        'Write a clear original proof with headings ## Statement, ## Proof and ## Scope and limitations. '
        'Explicitly record any unresolved obligation and never claim a result beyond your evidence. '
        'Run the fixed frozen-input/report-structure test. Its success does not check mathematics. '
        'Obtain independent mathematical review and ordinary result acceptance, checkpoint and Stage closure. '
        'Within the same admissible Final allow up to two scoped corrections of known-effect formatting or fixed-test failures. '
        'Retain protection for unknown effects and the right to decline acceptance.\n', encoding='utf-8', newline='\n')
    stage = pin(stage_path)
    subject = {'project': parts[0], 'stage_id': stage_id, 'task_id': task_id,
               'caller_id': stage_id + '-coordinator', 'workspace': str(workspace)}
    limits = intake.get('limits', {})
    expiry = {key: intake[key] for key in ('valid_until_utc',) if key in intake}
    resource = put(inputs / 'resource.json', {**subject, 'origin':'OWNER_APPROVED_RESOURCE_AUTHORIZATION',
        'route':'existing_chatgpt_subscription_codex_app_server', 'owner_source_ref':'owner-original',
        'preparation_ref':'prepared-inputs',
        'limits':limits, 'authorized_at_utc':intake['authorized_at_utc'], **expiry})
    timing = {}
    if 'review_seconds' in intake:
        timing['soft_window_policy'] = put(inputs / 'timing.json', {
            'origin':'OWNER_STAGE_SOFT_WINDOWS', 'scope_grant_ref':'owner-stage',
            'scope_grant_sha256':stage['sha256'], **{key:intake[key] for key in ('review_seconds','acceptance_seconds')}})
    request = put(inputs / 'request.json', {**subject, 'records_root':str(records), 'runtime_root':str(runtime),
        'records_tuple':list(parts), 'owner_source':intake['owner_source'], 'stage_authority':stage,
        'resource_authorization':resource,
        'local_commit_authorized':True, **timing, 'codex':profile['codex'],
        'policy':{'readable':['problem.md','proof.md'], 'writable':['proof.md'], 'stageable':['proof.md'],
                  'commit_messages':['[{task_id}] Record verified proof'], 'allow_no_dev_change':False,
                  'tests':[{'test_id':'proof-report', 'argv':[str(python),'-I','-B','fixed_check.py'],
                            'cwd':'.', 'timeout_seconds':45}]}})
    return prepare(Path(request['path']), inputs / 'Binding', activate=True,
                   owner_source_sha256=intake['owner_source']['sha256'])


def rpc(binding, operation):
    call = subprocess.run([sys.executable, '-X', 'utf8', '-B', str(ROOT / 'tools/loommode.py'),
                           '--binding', str(binding), '--op', operation],
                          capture_output=True, encoding='utf-8')
    result = json.loads(call.stdout)
    if call.returncode:
        raise WorkflowError(result.get('error', result['status']))
    return result


def active_notice(binding):
    setup = read_json(binding.with_name('SETUP.json'))
    if read_json(binding)['factory'] != setup['factory']:
        raise WorkflowError('setup and canonical factory differ')
    expect = setup['config']
    _, raw = _pinned(expect)
    config = json.loads(raw)
    facts = rpc(binding, 'status')['facts']
    stage = facts['stage_id']
    if stage != config['stage_id']:
        matching = [item['config'] for item in config['phase']['successors']
                    if Path(item['config']['path']).name == f'stage-{stage}.json']
        if len(matching) != 1:
            raise WorkflowError('current Stage is outside the prepared phase')
        _, raw = _pinned(matching[0])
        config = json.loads(raw)
    if not Path(facts['source']['reference']).is_relative_to(Path(config['runtime_root'])):
        raise WorkflowError('observed live State is outside the prepared Runtime')
    if facts['node'] not in {'SOFT_REVIEW_WAIT', 'SOFT_ACCEPTANCE_WAIT'}:
        return config, facts, None
    notice = facts['owner_notice']
    if not notice or notice['verification'] != 'VERIFIED':
        raise WorkflowError('current notice is unavailable or unverified')
    window = facts['managed_run']['soft_window']
    if window and (window['node'] != facts['node'] or window['notice_ref'] != notice['reference']
                   or window['stage_id'] != stage):
        raise WorkflowError('live window and verified notice disagree')
    return config, facts, window


def observe_notice(binding, timeout, stage=None, node=None):
    """Poll the live canonical projection without registering or extending a window."""
    deadline = monotonic() + timeout
    while True:
        _, facts, window = active_notice(binding)
        matches = window and (stage is None or facts['stage_id'] == stage) and (node is None or facts['node'] == node)
        if matches:
            return {'stage_id':facts['stage_id'], 'node':facts['node'], 'observation':'WINDOW_ACTIVE',
                    'window':window, 'notice':facts['owner_notice']}
        remaining = deadline - monotonic()
        finished_stage = facts['status'] == 'COMPLETED' and stage in (None, facts['stage_id'])
        if remaining <= 0 or finished_stage or facts['status'] in {'FAILED', 'HUMAN_BLOCK', 'SAFE_STOP'}:
            return {'stage_id':facts['stage_id'], 'node':facts['node'],
                    'observation':'NO_MATCHING_ACTIVE_WINDOW', 'window':None, 'notice':None}
        sleep(min(3, remaining))


def exact_record(path, value):
    """An interrupted registration can attest the same record once more."""
    try:
        return put(path, value)
    except FileExistsError:
        existing = pin(path)
        _, raw = _pinned(existing)
        if json.loads(raw) != value:
            raise WorkflowError('existing notice record is for a different delivery or window')
        return existing


def register_notice(binding, relay_id):
    config, facts, window = active_notice(binding)
    if not window or window['node'] != 'SOFT_REVIEW_WAIT' or window['window_id'] != relay_id:
        raise WorkflowError('relay confirmation must name the original currently active plan window')
    notice_path, _, digest = window['notice_ref'].partition('#sha256=')
    _, raw = _pinned({'path':notice_path, 'sha256':digest})
    notice = json.loads(raw)
    _, caller_input = _pinned(config['authorities'][config['caller_verification_ref']])
    caller = json.loads(caller_input)
    _, resource_body = _pinned(config['authorities'][caller['resource_ref']])
    resource = json.loads(resource_body)
    capture = {key:resource[key] for key in ('project','stage_id','task_id','workspace','caller_id')}
    expiry = CallerVerification.expiry(resource)
    capture['valid_until_utc'] = expiry.isoformat() if expiry is not None else None
    capture.update(origin='CALLER_LOCAL_NOTICE_RELAY_CAPTURE', notice_ref=window['notice_ref'],
                   plan_ref=notice['plan_ref'], decision_ref=notice['decision_ref'],
                   window=window,
                   relayed_at_utc=datetime.now(timezone.utc).isoformat(), owner_notice_relayed=True,
                   owner_accepted=False)
    runtime = Path(config['runtime_root'])
    target = runtime / f'owner-chat-relay-{relay_id}.json'
    selected = (f'notice-relay-selection-{facts["stage_id"]}.json'
                if facts['governance']['grant']['scope'] in {'MAJOR_PHASE', 'EXPLICIT_BOUNDED_SCOPE'}
                else 'notice-relay-selection.json')
    if target.exists():
        _, raw = _pinned(pin(target))
        previous = json.loads(raw)
        capture['relayed_at_utc'] = previous['relayed_at_utc']
    source_pin = exact_record(target, capture)
    exact_record(runtime / selected, source_pin)
    result = rpc(binding, 'verify-caller-relay')
    receipt = runtime / f'relay-verified-{relay_id}.json'
    if not receipt.exists():
        put(receipt, result)
    return {'status':result['status'], 'reference':result.get('reference')}


def main():
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    intake = sub.add_parser('prepare')
    for field in ('directory', 'problem', 'authorization', 'profile'):
        intake.add_argument('--' + field, required=True, type=Path)
    sub.add_parser('control', help='pass existing Canonical arguments through')
    notice = sub.add_parser('notice', help='read a real notice or register one already relayed by the caller')
    notice.add_argument('--binding', required=True, type=Path)
    notice.add_argument('--already-relayed', metavar='PLAN_WINDOW_ID')
    notice.add_argument('--wait-seconds', type=int, default=0)
    notice.add_argument('--stage')
    notice.add_argument('--node', choices=('SOFT_REVIEW_WAIT', 'SOFT_ACCEPTANCE_WAIT'))
    if len(sys.argv) > 1 and sys.argv[1] == 'control':
        return canonical(sys.argv[2:])
    args = parser.parse_args()
    if args.command == 'notice':
        if not 0 <= args.wait_seconds <= 3600:
            parser.error('notice wait must be between 0 and 3600 seconds')
        if args.already_relayed:
            if args.wait_seconds or args.stage or args.node:
                parser.error('register the one already relayed window without observation filters')
            result = register_notice(args.binding, args.already_relayed)
        else:
            result = observe_notice(args.binding, args.wait_seconds, args.stage, args.node)
    else:
        result = prepare_project(args.directory, args.problem, read_json(args.authorization), read_json(args.profile))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
