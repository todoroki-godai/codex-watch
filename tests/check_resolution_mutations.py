"""Run isolated resolution-cap mutations: python3 tests/check_resolution_mutations.py."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CHANGED = ['lib/round_gate.py', 'bin/codex-review', 'tests/test_round_gate.py', 'tests/test_codex_review_cli.py']
CASES = [
    ('case-identity', 'canonical_resolution(state_dir, read_state_file(p).get("resolves", "")) == run_id',
     'read_state_file(p).get("resolves", "") == run_id', 'read_state_file(p).get("resolves", "") == run_id', True),
    ('newline-normalized', '(state_dir / f"{run_id}.report").open(newline="") as report_file:',
     '(state_dir / f"{run_id}.report").open() as report_file:', '.open() as report_file:', True),
    ('declaration-counted', 'if n >= MAX_NONE_DISPATCHES and not resolution_check(state_dir, resolves, workdir):',
     'if n >= MAX_NONE_DISPATCHES:', 'if n >= MAX_NONE_DISPATCHES:', True),
    ('missing-exempt', 'if not run_id:\n            return False',
     'if not run_id:\n            return True', 'return True', True),
    ('wrong-workdir', 'if normalize_workdir(d["workdir"]) != normalize_workdir(workdir):',
     'if False and normalize_workdir(d["workdir"]) != normalize_workdir(workdir):', 'if False and normalize_workdir', True),
    ('verdict', 'report.splitlines()[0].strip() != "設計修正要"', 'False', 'if False or check_receipt', True),
    ('negated-must', 'report.splitlines()[0].strip() != "設計修正要"', 'report.splitlines()[0].strip() != "設計修正要" and "[Must]" not in report', 'and "[Must]" not in report', True),
    ('duplicate', 'return not uses', 'return True', 'return True', True),
    ('receipt', ').status != "ok":', ').status == "never":', ').status == "never":', True),
    ('round-excluded', 'if d.get("review_target") != target_key:\n            continue',
     'if d.get("review_target") != target_key or resolution_check(state_dir, d.get("resolves", ""), d.get("workdir", ""), p):\n            continue', 'if d.get("review_target") != target_key or resolution_check', True),
    ('nonreview-accepted', 'if not d.get("review_target") or not workdir or not d.get("workdir"):',
     'if not workdir or not d.get("workdir"):', 'if not workdir or not d.get', True),
    ('history-counted', 'if rt.startswith("none:") and not resolution_check(state_dir, d.get("resolves", ""), d.get("workdir", ""), p):',
     'if rt.startswith("none:"):', 'if rt.startswith("none:"):', True),
    ('equivalent', 'if normalize_workdir(d["workdir"]) != normalize_workdir(workdir):',
     'if not normalize_workdir(d["workdir"]) == normalize_workdir(workdir):', 'if not normalize_workdir', False),
]


def main():
    root = Path(tempfile.mkdtemp(prefix='resolution-mutations-'))
    archive = root / 'source.tar'
    with archive.open('wb') as stream:
        subprocess.run(['git', 'archive', 'HEAD'], cwd=ROOT, stdout=stream, check=True)
    for name, old, new, anchor, red in CASES:
        dest = root / name
        dest.mkdir()
        with tarfile.open(archive) as source:
            source.extractall(dest, filter='data')
        for path in CHANGED:
            shutil.copy2(ROOT / path, dest / path)
        gate = dest / 'lib/round_gate.py'
        code = gate.read_text()
        assert code.count(old) == 1, (name, code.count(old))
        gate.write_text(code.replace(old, new))
        trace = dest / 'trace.log'
        (dest / 'sitecustomize.py').write_text('''import sys, os, linecache\ndef trace(frame, event, arg):\n if event == "line" and frame.f_code.co_filename.endswith("/lib/round_gate.py"):\n  line = linecache.getline(frame.f_code.co_filename, frame.f_lineno).strip()\n  if os.environ["ANCHOR"] in line:\n   with open(os.environ["TRACE"], "a") as f: f.write(line + "\\n")\n return trace\nsys.settrace(trace)\n''')
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(dest)] + [p for p in sys.path if 'site-packages' in p]), PYTHONDONTWRITEBYTECODE='1', ANCHOR=anchor, TRACE=str(trace))
        command = [shutil.which('python3'), '-m', 'pytest', '-q', '-p', 'no:cacheprovider', 'tests/test_round_gate.py',
                   'tests/test_codex_review_cli.py', '-k', 'resolution_']
        result = subprocess.run(command, cwd=dest, env=env, capture_output=True, text=True)
        (dest / 'pytest.log').write_text(result.stdout + result.stderr)
        hits = len(trace.read_text().splitlines()) if trace.exists() else 0
        print(f'{name}: exit={result.returncode}, hits={hits}, log={dest}/pytest.log', flush=True)
        if (result.returncode != (1 if red else 0)) or not hits:
            raise SystemExit('mutation failed: ' + name)
    print('all mutations verified:', root)


if __name__ == '__main__':
    main()
