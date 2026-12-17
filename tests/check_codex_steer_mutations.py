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
ROLLOUT = "lib/codex_rollout.py"
COMMON = "bin/_codex_common.sh"
WATCH = "bin/codex-watch"
STATUS = "bin/codex-status"
HIT_SH = 'touch "$MUTATION_HIT"'
HIT_PY = 'Path(__import__("os").environ["MUTATION_HIT"]).touch()'
ISSUE_GUARD = '    if run not in continued:'
STALE_REPORT = "        return first.startswith('停止:') or first.strip() == '未完了: 続きあり'"
SOURCE_REPORT = "if not (first.startswith('停止:') or first.strip() == '未完了: 続きあり'):"
TURN = '  if [[ "$TRANSPORT" == app-server ]]; then\n    [[ $# == 0 ]]'
WAIT = '    wait_for_codex_child "$!"\n  } < "$LAUNCH_PROMPT"'
DEFAULT_EXEC = 'TRANSPORT="${CODEX_IMPL_TRANSPORT-exec}"'
DEFAULT_APP = 'TRANSPORT="${CODEX_IMPL_TRANSPORT-app-server}"'
DEFAULT, OTHER = ((DEFAULT_EXEC, DEFAULT_APP) if DEFAULT_EXEC in (ROOT / SH).read_text()
                  else (DEFAULT_APP, DEFAULT_EXEC))
CASES = [
    # Stale sweep invariants through the launcher and the fake archive command.
    ("stale-failed-exit", SH, "if child.get('continued_from') == path.stem:",
     f"if ({HIT_PY} or child.get('continued_from') == path.stem) and child.get('run_exit', '0') == '0':", "test_exec_continue_failure", 1),
    ("stale-failed-session", SH, "if child.get('continued_from') == path.stem:",
     f"if ({HIT_PY} or child.get('continued_from') == path.stem) and child.get('session_id') == session:", "test_exec_continue_failure", 1),
    ("stale-expired-positive", SH, "if eligible(path) != session or protected(path, session):",
     f"if ({HIT_PY} or False) or eligible(path) != session or protected(path, session):", "test_archive_stale_stopped[expired]", 0),
    ("stale-drop-marker", SH, "                state.write('archived=1\\n')",
     f"                {HIT_PY}", "test_archive_stale_stopped[expired]", 1),
    ("stale-shift-cutoff", SH, "path.stat().st_mtime < cutoff",
     f"({HIT_PY} or path.stat().st_mtime < cutoff + 120)", "test_archive_stale_stopped[recent]", 1),
    ("stale-swap-link", SH, "child.get('continued_from') == path.stem",
     f"({HIT_PY} or child.get('continued_from') == session)", "test_archive_stale_stopped[active]", 1),
    ("stale-bypass-lock", SH, "            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)",
     f"            {HIT_PY}", "test_archive_stale_stopped[locked]", 1),
    ("stale-read-before-lock", SH, "if eligible(path) != session or protected(path, session):",
     f"if ({HIT_PY} or protected(path, session)):", "test_archive_stale_stopped[refreshed]", 1),
    ("stale-skip-same-session", SH, "if child.get('session_id') == session:",
     f"if ({HIT_PY} or False):", "test_archive_stale_stopped[shared-fresh]", 1),
    ("stale-ignore-archive-exit", SH, "'archive', session], check=True, timeout=15",
     f"'archive', ({HIT_PY} or session)], check=False, timeout=15", "test_archive_stale_stopped[failure]", 1),
    ("stale-report-any-line", SH, STALE_REPORT,
     f"        return {HIT_PY} or first.startswith('停止:') or any(line.startswith('停止:') for line in report)",
     "test_archive_stale_stopped[not-stopped]", 1),
    ("stale-accept-invalid-id", SH, "session_from(f'session id: {session}') == session",
     f"({HIT_PY} or bool(session))", "test_archive_stale_stopped[invalid-id]", 1),
    ("stale-equivalent", SH, "cutoff = time.time() - 24 * 60 * 60",
     f"cutoff = ({HIT_PY} or time.time()) - 86400", "test_archive_stale_stopped[expired]", 0),
    ("stale-continue-positive", SH, '  exec 9>>"$STATE_DIR/continue-$CONTINUE_SESSION.lock"',
     f'  {HIT_SH}\n  exec 9>>"$STATE_DIR/continue-$CONTINUE_SESSION.lock"', "test_continue_stopped[stopped-app-server]", 0),
    ("issue-drop-worktree", SH, "state.get('worktree_id') != worktree or ",
     f"{HIT_PY} or ", "test_same_issue_launch[other-worktree]", 1),
    ("issue-expired-is-recent", SH, "if ended < cutoff:",
     f"if ({HIT_PY} or ended) < cutoff - 120:", "test_same_issue_launch[old]", 1),
    ("issue-use-last-number", SH, "if not match or match[1].lstrip('0') != issue.lstrip('0'):",
     f"if {HIT_PY} or not match or re.findall(r'#([0-9]+)', state['summary'])[-1] != issue:",
     "test_same_issue_launch[summary-body]", 1),
    ("issue-disable-refusal", SH, ISSUE_GUARD,
     f"    if ({HIT_PY} or False):", "test_same_issue_launch[stopped]", 1),
    ("issue-oldest-first", SH, "for _, run in sorted(candidates, reverse=True):",
     f"for _, run in ({HIT_PY} or sorted(candidates)):", "test_same_issue_refusal_names_latest[newest]", 1),
    ("issue-name-order", SH, "candidates.append((ended, path.stem))",
     f"candidates.append(({HIT_PY} or 0, path.stem))", "test_same_issue_refusal_names_latest[newest]", 1),
    ("issue-chain-parent", SH, "    if run not in continued:",
     f"    if ({HIT_PY} or True):", "test_same_issue_refusal_names_latest[chain]", 1),
    ("issue-forget-child", SH, "continued.add(state.get('continued_from'))",
     HIT_PY, "test_same_issue_launch[continued]", 1),
    ("issue-zero-is-real", SH, 'if [[ -n "${ISSUE//0/}" ]]; then',
     f'if {{ {HIT_SH}; [[ -n "$ISSUE" ]]; }}; then', "test_same_issue_launch[zero]", 1),
    ("issue-ignore-running", SH, "or 'run_exit' not in state or state.get('archived') == '1'):",
     f"or ({HIT_PY} and False) or state.get('archived') == '1'):", "test_same_issue_launch[running]", 1),
    ("issue-ignore-archived", SH, "or 'run_exit' not in state or state.get('archived') == '1'):",
     f"or 'run_exit' not in state or ({HIT_PY} and False)):", "test_same_issue_launch[archived]", 1),
    ("issue-accept-invalid-id", SH, "if session_from(f'session id: {session}') != session:\n            continue",
     f"if ({HIT_PY} and False) or not session:\n            continue", "test_same_issue_launch[invalid-id]", 1),
    ("unfinished-not-retained", SH, ' || codex_report_unfinished "$REPORT_FILE"; then resumable=1',
     f' || {{ {HIT_SH}; false; }}; then resumable=1', "test_continue_stopped[unfinished-app-server]", 1),
    ("unfinished-not-swept", SH, STALE_REPORT,
     f"        return {HIT_PY} or first.startswith('停止:')", "test_archive_stale_stopped[expired-unfinished]", 1),
    ("issue-membership-equivalent", SH, ISSUE_GUARD,
     f"    if {HIT_PY} or not (run in continued):", "test_same_issue_launch[stopped]", 0),
    ("resume-archive", SH, ' || { [[ -n "$CONTINUED_FROM" ]] && (( status != 0 || stopped )); }',
     f' || {{ {HIT_SH}; false; }}', "test_resume_turn_error_retains_session", 1),
    ("resume-lose-id", SH, '        printf \'session_id=%s\\n\' "$session_id" >> "$STATE_FILE"',
     f'        {HIT_SH}', "test_resume_turn_error_retains_session", 1),
    ("archive-positive", SH, '      elif ! "$CODEX_LAUNCH_EXECUTABLE" archive "$session_id" >/dev/null 2>&1; then',
     f'      elif ! {{ {HIT_SH}; "$CODEX_LAUNCH_EXECUTABLE" archive "$session_id" >/dev/null 2>&1; }}; then',
     "test_archive_after_final_turn[archive-fail-1]", 0),
    ("positive", SH, "  exec|app-server) ;;", f"  app-server|exec) {HIT_SH} ;;", "test_exec_explicit", 0),
    ("ignore-exec", SH, TURN, TURN.replace('[[ "$TRANSPORT" == app-server ]]', 'true')
     .replace('    [[', f'    {HIT_SH}\n    [['), "test_exec_explicit", 1),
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
    ("header-skip-warning", ROLLOUT, '            while (line.startswith("Codex の設定が速さ優先です（")',
     f'            {HIT_PY}\n            while (False', "test_log_header", 1),
    ("shell-header-skip-warning", COMMON, """        if [[ "$line" == 'Codex の設定が速さ優先です（'* ||""",
     f'        {HIT_SH}\n        if [[ -z "$line" ||', "test_log_header", 1),
    ("header-skip-user-text", ROLLOUT, '            while (line.startswith("Codex の設定が速さ優先です（")',
     f'            {HIT_PY}\n            while (line.startswith(("Codex の設定が速さ優先です（", "user"))',
     "test_log_header", 1),
    ("watch-success-from-exit-alone", WATCH, 'if codex_report_unfinished "$REPORT";',
     f'if {{ {HIT_SH}; false; }};', "test_exhausted", 1),
    ("status-success-from-exit-alone", STATUS, 'if codex_report_unfinished "${log%.log}.report";',
     f'if {{ {HIT_SH}; false; }};', "test_exhausted", 1),
    ("unfinished-with-spaces", COMMON, 'report.readline().strip()',
     '(__import__("pathlib").Path(__import__("os").environ["MUTATION_HIT"]).touch()'
     ' or report.readline().rstrip("\\n"))',
     "test_exhausted", 1),
    ("read-before-exit", WATCH, ('  kill -0 "$PID" 2>/dev/null || exited=1', '  if (( exited )); then'),
     ('  :', f'  {HIT_SH}\n  if ! kill -0 "$PID" 2>/dev/null; then'), "test_watch_exit_race", 1),
    ("cancel-turn-future", PY, '            turn = await asyncio.shield(self.done)',
     f'            {HIT_PY}\n            turn = await self.done', "test_term", 1),
    ("wrong-interrupt-target", PY, '            turn = connection.turn or connection.started',
     f'            {HIT_PY}\n            turn = "foreign"', "test_term", 1),
    ("leave-address", PY, '                address.unlink(missing_ok=True)',
     f'                {HIT_PY}', "test_term", 1),
    ("default-drift", SH, DEFAULT, f'{HIT_SH}\n{OTHER}', "test_default_transport", 1),
    ("continue-new-thread", SH, '  { launch_turn "$initial_report" "$CONTINUE_SESSION"',
     f'  {{ [[ -z "$CONTINUE_SESSION" ]] || {HIT_SH}; launch_turn "$initial_report" \'\'',
     "test_continue_stopped[stopped-app-server]", 1),
    ("continue-drop-request", SH, "      cat && printf",
     f'      {{ [[ -z "$CONTINUE_SESSION" ]] && cat || {{ {HIT_SH}; cat >/dev/null; }}; }} && printf',
     "test_continue_stopped[stopped-exec]", 1),
    ("continue-stop-in-body", SH, SOURCE_REPORT,
     f'{HIT_PY}\nif "停止:" not in Path(f"{{base}}.report").read_text():',
     "test_continue_refuses_without_run[report]", 1),
    ("continue-swap-worktree", SH, '"$WORKTREE_ID" != "$SOURCE_WORKTREE_ID"',
     f'$( {HIT_SH}; printf %s "$WORKTREE_ID" ) != "$WORKTREE_ID"',
     "test_continue_refuses_without_run[replaced]", 1),
    ("continue-lock-by-run", SH, '  exec 9>>"$STATE_DIR/continue-$CONTINUE_SESSION.lock"',
     f'  {HIT_SH}\n  exec 9>>"$STATE_DIR/continue-$CONTINUED_FROM.lock"',
     "test_continue_refuses_without_run[alias-active]", 1),
    ("continue-ignore-run-exit", SH, "if 'run_exit' not in state:",
     f'{HIT_PY}\nif False:', "test_continue_refuses_without_run[active]", 1),
    ("exec-continue-revert", WATCH, '|| grep -q "^continued_from=" "$STATE_FILE"',
     f'|| {{ {HIT_SH}; false; }}', "test_exec_continue_failure", 1),
    ("exec-continue-success", WATCH, '|| grep -q "^continued_from=" "$STATE_FILE"',
     f'|| {{ {HIT_SH}; grep -q "^continued_from=" "$STATE_FILE"; }}', "test_exec_explicit", 0),
    ("exec-ignore-exit", WATCH, "! grep -qx 'run_exit=0'",
     f"{{ {HIT_SH}; false; }} && ! grep -qx 'run_exit=0'", "test_exec_continue_failure", 1),
    ("continue-positive", SH, TURN, f'  {HIT_SH}\n{TURN}', "test_exec_explicit", 0),
]

if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="cw-mutations-") as temp:
        copy = Path(temp)
        with subprocess.Popen(["git", "-C", str(ROOT), "archive", "HEAD"], stdout=subprocess.PIPE) as archive:
            with tarfile.open(fileobj=archive.stdout, mode="r|") as stream:
                stream.extractall(copy, filter="data")
            assert archive.wait() == 0
        for name, file, old, new, selector, expected in CASES:
            if sys.argv[1:] and name not in sys.argv[1:]:
                continue
            path, hit = copy / file, copy / (name + ".hit")
            original = path.read_text()
            changed = original
            replacements = zip(old, new, strict=True) if isinstance(old, tuple) else [(old, new)]
            for before, after in replacements:
                assert changed.count(before) == 1, name
                changed = changed.replace(before, after)
            path.write_text(changed)
            assert list(unified_diff(original.splitlines(), path.read_text().splitlines()))
            result = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x",
                                     f"tests/test_codex_steer.py::{selector}"], cwd=copy,
                                    env={**os.environ, "MUTATION_HIT": str(hit)}, capture_output=True, text=True)
            path.write_text(original)
            assert hit.exists() and result.returncode == expected, (name, result.stdout, result.stderr)
            print(f"{name}: hit, pytest={result.returncode}", flush=True)
