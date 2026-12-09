"""Build the frozen odd-sum proof and audit the exact root declaration."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory


HERE = Path(__file__).resolve().parent
FROZEN = {
    'OddSumSpec.lean': '005ad04a513c483dfdecfb5a3a4e861201b28099c6789abaf15c545d5de2cfa6',
    'Audit.lean': 'e75c03a9e0ebad381fc418c1e3da9ef1953b8a616e8ede5e081c33a0fde9821d',
}
ALLOWED_AXIOMS = {'propext', 'Quot.sound'}
ROOT = 'oddSum_eq_square'


def run(lean, arguments, work):
    completed = subprocess.run(
        [str(lean), *arguments], cwd=work, env={**os.environ, 'LEAN_PATH': str(work)},
        stdin=subprocess.DEVNULL, capture_output=True, encoding='utf-8', timeout=30,
    )
    output = completed.stdout + completed.stderr
    if completed.returncode:
        raise ValueError(f'Lean exited {completed.returncode} during {arguments[-1]}\n{output}')
    return output


def verify(lean, expected_binary, candidate):
    sources = {name: (HERE / name).read_bytes() for name in FROZEN}
    for name, digest in FROZEN.items():
        if sha256(sources[name].replace(b'\r\n', b'\n')).hexdigest() != digest:
            raise ValueError(f'frozen proof input changed: {name}')
    sources['OddSum.lean'] = candidate.read_bytes()
    binary_sha = sha256(lean.read_bytes()).hexdigest()
    if binary_sha != expected_binary:
        raise ValueError('Lean binary SHA-256 differs from the locked toolchain')

    with TemporaryDirectory(prefix='loommode-odd-sum-') as isolated:
        work = Path(isolated)
        version = run(lean, ['--version'], work).strip()
        if not re.match(r'^Lean \(version 4\.19\.0, .*\bcommit 6caaee842e94\b', version):
            raise ValueError(f'expected Lean 4.19.0 commit 6caaee842e94, got {version}')
        for name, raw in sources.items():
            (work / name).write_bytes(raw)
        for module in ('OddSumSpec', 'OddSum'):
            run(lean, ['--trust=0', '-o', f'{module}.olean', f'{module}.lean'], work)
        audit = run(lean, ['--trust=0', 'Audit.lean'], work)

    declaration = re.findall(rf"^'{ROOT}' depends on axioms: \[([^\n]*)\]\s*$", audit, re.MULTILINE)
    if len(declaration) == 1:
        axioms = {name.strip() for name in declaration[0].split(',') if name.strip()}
    elif audit.strip() == f"'{ROOT}' does not depend on any axioms":
        axioms = set()
    else:
        raise ValueError('root declaration axiom output missing or ambiguous')
    if axioms - ALLOWED_AXIOMS:
        raise ValueError(f'root declaration uses unapproved axioms: {sorted(axioms - ALLOWED_AXIOMS)}')
    return {'status': 'VERIFIED', 'root': ROOT, 'lean_version': version, 'trust': 0,
            'binary_sha256': binary_sha, 'axioms': sorted(axioms),
            'source_sha256': {name: sha256(raw).hexdigest() for name, raw in sources.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lean', required=True, type=Path)
    parser.add_argument('--lean-sha256', required=True)
    parser.add_argument('--candidate', default=HERE / 'OddSum.lean', type=Path)
    args = parser.parse_args()
    try:
        result = verify(args.lean.resolve(strict=True), args.lean_sha256.lower(),
                        args.candidate.resolve(strict=True))
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f'{exc}\n')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
