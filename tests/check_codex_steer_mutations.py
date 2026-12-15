"""Run steering mutations one at a time in an isolated copy of the committed tree."""
from difflib import unified_diff
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SH = "bin/codex-impl"
PY = "lib/codex_app_server.py"
HIT_SH = 'touch "$MUTATION_HIT"'
HIT_PY = 'Path(os.environ["MUTATION_HIT"]).touch()'
TURN = '  if [[ "$TRANSPORT" == app-server ]]; then\n    [[ -z "$session" ]]'
WAIT = '    wait_for_codex_child "$!"\n  } < "$LAUNCH_PROMPT"'
CASES = [
    ("positive", SH, "  exec|app-server) ;;", f"  app-server|exec) {HIT_SH} ;;", "test_exec_explicit_and_default", 0),
    ("ignore-exec", SH, TURN, TURN.replace('[[ "$TRANSPORT" == app-server ]]', 'true')
     .replace('    [[', f'    {HIT_SH}\n    [['), "test_exec_explicit_and_default[exec]", 1),
    ("fallback", SH, WAIT, WAIT.replace('  }', f'''    if [[ "$TRANSPORT" == app-server ]] && (( status != 0 )); then
      {HIT_SH}
      "$CODEX_LAUNCH_EXECUTABLE" exec -o "$REPORT_FILE" - </dev/null || :
    fi
  }}'''), "test_failed_start[lost-1]", 1),
    ("restart", SH, WAIT, WAIT.replace('  }', f'''    if [[ "$TRANSPORT" == app-server ]] && (( status != 0 )); then
      {HIT_SH}
      launch_turn "$initial_report" '' </dev/null &
      wait_for_codex_child "$!"
    fi
  }}'''), "test_failed_start[lost-1]", 1),
    ("lose-text", PY, '            issued = True',
     f'''            if text == "continue":
                {HIT_PY}
                writer.write(packet({{"ok": True, "message": "受付済み（既読は未確認）"}}))
                writer.close()
                return
            issued = True''',
     "test_steer_and_stale", 1),
    ("reuse-turn", PY, '            if self.done.done() or request["target"] != target:',
     f'            {HIT_PY}\n            if self.done.done():', "test_steer_and_stale", 1),
    ("wrong-profile", PY, '            raise Refused("作業先・権限・スレッドの照合に失敗")',
     f'            {HIT_PY}', "test_failed_start[permissions-0]", 1),
    ("phase-swap", PY, '            answer = self.answers.get("final_answer", self.answers.get(None, ""))',
     f'            {HIT_PY}\n            answer = self.answers.get(None, self.answers.get("final_answer", ""))',
     "test_final_report", 1),
]

if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="cw-mutations-") as temp:
        copy = Path(temp)
        with subprocess.Popen(["git", "-C", str(ROOT), "archive", "HEAD"], stdout=subprocess.PIPE) as archive:
            with tarfile.open(fileobj=archive.stdout, mode="r|") as stream:
                stream.extractall(copy, filter="data")
            assert archive.wait() == 0
        for name, file, old, new, selector, expected in CASES:
            path, hit = copy / file, copy / (name + ".hit")
            original = path.read_text()
            assert original.count(old) == 1
            changed = original.replace(old, new)
            path.write_text(changed)
            assert list(unified_diff(original.splitlines(), path.read_text().splitlines()))
            result = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x",
                                     f"tests/test_codex_steer.py::{selector}"], cwd=copy,
                                    env={**os.environ, "MUTATION_HIT": str(hit)}, capture_output=True, text=True)
            path.write_text(original)
            assert hit.exists() and result.returncode == expected, (name, result.stdout, result.stderr)
            print(f"{name}: hit, pytest={result.returncode}", flush=True)
