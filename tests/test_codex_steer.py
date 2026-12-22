"""Offline steering contracts through the production launcher and watcher."""
import fcntl
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time

import pytest
from test_progress_overdue import sandbox  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


def fake():
    if sys.argv[1] == "--version":
        print("codex-cli 0.177.4")
        return
    with open(os.environ["CALLS"], "a", buffering=1) as calls:
        mode, scenario = sys.argv[1], os.environ["SCENARIO"]
        calls.write(mode + "\n")
        if mode == "archive":
            calls.write(sys.argv[2] + "\n")
            if scenario == "archive-fail":
                sys.exit(1)
            return
        if mode == "exec":
            report = Path(sys.argv[sys.argv.index("-o") + 1])
            print("OpenAI Codex v0.177.4\n--------\nmodel: fake\nsession id: tid\n--------")
            if scenario == "resume-fail":
                sys.exit(1)
            if scenario in ("stopped", "continued"):
                prompt = sys.stdin.read()
                if scenario == "continued":
                    calls.write(json.dumps([sys.argv[-3:], prompt]) + "\n")
                report.write_text("停止: 判断待ち\n" if scenario == "stopped" else "完了\n")
                return
            report.write_text("完了\n" if "resume" in sys.argv and scenario != "exhausted" else "未完了: 続きあり\n")
            return
        if scenario == "boot":
            return
        if scenario == "term":
            calls.write(f"pids {os.getpid()} {os.getppid()}\n")
        thread = "tid"

        def emit(**data):
            print(json.dumps(data), flush=True)

        def notify(method, **params):
            emit(method=method, params={"threadId": thread, **params})

        def finish(text, status="completed"):
            for tid, phase, message in [(turn, "commentary", "途中"), ("foreign", "final_answer", "別turn"),
                                        (turn, "final_answer", text), (turn, None, "phaseなし")]:
                notify("item/completed", turnId=tid, item={"type": "agentMessage", "phase": phase, "text": message})
            notify("turn/completed", turn={"id": turn, "status": status, "error":
                   {"message": "This content was flagged for possible cybersecurity risk"} if scenario == "filtered" and status == "failed" else None})

        for line in sys.stdin:
            request = json.loads(line)
            method, rid = request.get("method"), request.get("id")
            params = request.get("params", {})
            if rid is None:
                continue
            calls.write(method + "\n")
            if method.startswith("thread/"):
                assert params["serviceTier"] == "default"
                if method.endswith("resume"):
                    assert params["threadId"] == thread
                if scenario == "resume-archived" and method.endswith("resume"):
                    emit(id=rid, error={"code": -32000, "message": f"session {thread} is archived"})
                    continue
                turn = "second" if method.endswith("resume") else "first"
                profile = ":workspace" if scenario == "permissions" else params["permissions"]
                emit(id=rid, result={"thread": {"id": thread}, "cwd": os.getcwd(), "approvalPolicy": "never",
                                     "model": params["model"], "activePermissionProfile": {"id": profile}})
                continue
            if method == "turn/start":
                assert params["serviceTier"] == "default"
                if scenario == "resume-turn-error":
                    emit(id=rid, error={"code": -32000, "message": "turn failed"})
                    continue
                if scenario == "lost":
                    return
                if scenario == "overrun":
                    finish("停止: 見込み超過")
                if scenario == "stopped":
                    finish("停止: 判断待ち")
                if scenario == "archive-fail":
                    finish("完了")
                if scenario == "continued":
                    calls.write(json.dumps([params["threadId"], params["input"][0]["text"]]) + "\n")
                    finish("完了")
                if scenario == "exhausted":
                    finish(" \t未完了: 続きあり ")
                if scenario in ("failed", "filtered"):
                    finish("未完了: 続きあり" if turn == "first" else "失敗した途中報告",
                           "completed" if turn == "first" else "failed")
                emit(id=rid, result={"turn": {"id": turn}})
                continue
            if method == "turn/steer":
                assert params["threadId"] == thread and params["expectedTurnId"] == turn
                text = params["input"][0]["text"]
                calls.write(json.dumps(text) + "\n")
                if text == "disconnect":
                    return
                if text == "unknown":
                    emit(id=rid, result={"turnId": "wrong"})
                elif text == "reject":
                    emit(id=rid, error={"message": "fixture rejected"})
                else:
                    emit(id=rid, result={"turnId": turn})
                    finish("未完了: 続きあり" if turn == "first" else "完了\n" + text[::-1])
                continue
            if method == "turn/interrupt":
                assert params["threadId"] == thread and params["turnId"] == turn
                calls.write("interrupted\n")
            emit(id=rid, result={})


@pytest.fixture
def entry(sandbox):  # noqa: F811
    tmp, fake_bin, state, env = sandbox
    root = Path(os.environ.get("CODEX_STEER_SOURCE", ROOT))
    cli = fake_bin / "codex"
    cli.write_text(f"#!/bin/sh\nexec '{sys.executable}' '{Path(__file__).resolve()}' \"$@\"\n")
    cli.chmod(0o755)
    prompt = tmp / "prompt"
    prompt.write_text("直しの出所: なし\n見込み量: 1ファイル・1行\nいま起きている件数: 1件\n"
                      "設計レビュー: 対象外（試験）\n共通部品: 新規\n削れるか: 削れるものなし（試験）\n見込み: 1分\n")
    calls = tmp / "calls"
    env.update(CODEX_SUMMARY="#0", CODEX_IMPL_ALLOW_MAIN="1", CODEX_IMPL_NO_BROWSER="1",
               CODEX_IMPL_ALLOW_MISSING_NODE_MODULES="1", CODEX_IMPL_MODEL="gpt-6.2-sol", CODEX_SOL_REASON="設計:試験", CODEX_MODEL_REASON="試験の判断",
               CODEX_HOME=str(tmp / "codex-home"), CALLS=str(calls),
               MUTATION_HIT=os.environ.get("MUTATION_HIT", str(tmp / "unused-hit")))

    def invoke(program, *args):
        return subprocess.run([str(root / "bin" / ("codex-" + program)), *map(str, args)],
                              env=env, capture_output=True, text=True, timeout=18)

    def launch(scenario, transport=None, *, workdir=None, previous=None, request=None):
        env["SCENARIO"] = scenario
        if transport is not None:
            env["CODEX_IMPL_TRANSPORT"] = transport
        target = ("--continue", previous) if previous else (workdir or tmp,)
        result = invoke("impl", *target, request or prompt, "日本語 '追記'" if scenario == "steer" else "impl")
        assert result.returncode == 0, result.stderr
        assert len(result.stdout.splitlines()) == 1
        run = result.stdout.strip()
        return run, result.stderr.splitlines()[-1], state / run

    yield launch, invoke, calls
    for path in state.glob("*.state"):
        fields = dict(line.split("=", 1) for line in path.read_text().splitlines() if "=" in line)
        if fields.get("transport") == "app-server" and "pid" in fields and "run_exit" not in fields:
            try:
                os.kill(int(fields["pid"]), signal.SIGTERM)
            except ProcessLookupError:
                pass


def wait_for(read):
    for _ in range(400):
        try:
            if value := read():
                return value
        except FileNotFoundError:
            pass
        time.sleep(.025)
    pytest.fail("expected state did not arrive")


def watch_done(invoke, run, base):
    wait_for(lambda: "continue_count=" in base.with_suffix(".state").read_text())
    return invoke("watch", run, 180, 8).stdout


def test_exec_explicit(entry):
    launch, invoke, calls = entry
    run, hint, base = launch("boot", "exec")
    assert "途中送信不可" in hint and watch_done(invoke, run, base).count(hint) == 1
    assert calls.read_text().splitlines() == ["exec", "exec"]
    assert base.with_suffix(".report").read_text() == "完了\n"
    assert "報告あり" in watch_done(invoke, run, base)


def test_default_transport(entry):
    launch, invoke, calls = entry
    run, _, base = launch("overrun")
    watch_done(invoke, run, base)
    expected = "app-server"
    assert f"transport={expected}" in base.with_suffix(".state").read_text().splitlines()
    assert calls.read_text().splitlines()[0] == expected


@pytest.fixture
def linked_tree(sandbox):  # noqa: F811
    tmp, fake_bin, _, _ = sandbox
    repo, worktree = tmp / "repo", tmp / "作業 tree"
    subprocess.run(["git", "init", "-q", repo], check=True)
    subprocess.run(["git", "-C", repo, "-c", "user.name=Test", "-c", "user.email=test@example.org",
                    "commit", "-qm", "initial", "--allow-empty"], check=True)
    subprocess.run(["git", "-C", repo, "worktree", "add", "-q", "--detach", worktree], check=True)
    (fake_bin / "git").unlink()
    return worktree


@pytest.mark.parametrize("transport", ["app-server", "exec"])
@pytest.mark.parametrize("scenario", ["stopped", pytest.param("exhausted", id="unfinished")])
def test_continue_stopped(entry, linked_tree, transport, scenario, sandbox):
    launch, invoke, calls = entry
    sandbox[3]["CODEX_SUMMARY"] = "#114 継続"
    source, _, base = launch(scenario, transport, workdir=linked_tree)
    watch_done(invoke, source, base)
    state_file = base.with_suffix(".state")
    wait_for(lambda: "run_exit=0" in state_file.read_text().splitlines())
    assert "session_id=tid" in state_file.read_text().splitlines()
    assert "archive" not in calls.read_text().splitlines()
    if scenario == "exhausted":
        assert "continue_count=3" in state_file.read_text().splitlines()
        assert base.with_suffix(".report").read_text().splitlines()[0].strip() == "未完了: 続きあり"
    calls.write_text("")
    request = linked_tree.parent / "新しい依頼.md"
    request.write_text((request.parent / "prompt").read_text() + "\n再開後だけの依頼 \"β\"\n")
    run, _, result = launch("continued", transport, previous=source, request=request)
    assert run != source
    watch = watch_done(invoke, run, result)
    state = result.with_suffix(".state").read_text().splitlines()
    assert {f"continued_from={source}", f"workdir={linked_tree}", "run_exit=0"} <= set(state)
    history = calls.read_text().splitlines()
    assert "thread/start" not in history
    if transport == "app-server":
        assert history.count("thread/resume") == history.count("turn/start") == 1
        assert history[-2:] == ["archive", "tid"]
        assert f"VERDICT: {run}" in watch and "完了（判定行あり）" in invoke("status", run).stdout
    target, body = next(json.loads(row) for row in history if row.startswith("["))
    assert target == ("tid" if transport == "app-server" else ["--", "tid", "-"])
    assert request.read_text() in body and "ハッシュ" in body and "報告の1行目" in body
    assert "見込み量の超過で止まるとき" in body
    assert result.with_suffix(".report").read_text() == "完了\n"


@pytest.mark.parametrize("case", ["stopped", "unfinished", "zero", "other-issue", "other-worktree",
                                  "old", "continued", "complete", "archived", "summary-body", "running", "invalid-id"])
def test_same_issue_launch(entry, linked_tree, sandbox, case):
    launch, invoke, calls = entry
    _, _, directory, env = sandbox
    _, _, seed = launch("continued", workdir=linked_tree)
    state = seed.with_suffix(".state")
    wait_for(lambda: "run_exit=" in state.read_text())
    identity = next(line for line in state.read_text().splitlines() if line.startswith("worktree_id="))
    state.unlink()
    source = directory / "previous.state"
    summary = {"zero": "#0", "other-issue": "#115", "summary-body": "#115 関連 #114"}.get(case, "#0114")
    session = "invalid id" if case == "invalid-id" else "tid"
    source.write_text(f"run_id=previous\n{identity}\nsummary={summary}\nsession_id={session}\n"
                      + ("" if case == "running" else "run_exit=0\n")
                      + ("archived=1\n" if case == "archived" else ""))
    source.with_suffix(".report").write_text({"unfinished": " \t未完了: 続きあり ",
                                             "complete": "完了\n停止: 本文中"}.get(case, "停止: 判断待ち"))
    if case == "old":
        os.utime(source, (time.time() - 86401,) * 2)
    if case == "continued":
        (directory / "child.state").write_text("continued_from=previous\n")
    env["CODEX_SUMMARY"] = "#0" if case == "zero" else "#114 #115"
    request = linked_tree.parent / "prompt"
    before = calls.read_text()
    before_states = set(directory.glob("*.state"))
    result = invoke("impl", request.parent / "repo" if case == "other-worktree" else linked_tree, request)
    if case in ("stopped", "unfinished"):
        assert result.returncode == 2 and result.stdout == ""
        assert f"codex-impl --continue previous {request}" in result.stderr
        assert calls.read_text() == before
        assert set(directory.glob("*.state")) == before_states
    else:
        assert result.returncode == 0, result.stderr
        assert len(result.stdout.splitlines()) == 1
        wait_for(lambda: "run_exit=" in (directory / f"{result.stdout.strip()}.state").read_text())


@pytest.mark.parametrize("case", ["newest", "chain"])
def test_same_issue_refusal_names_latest(entry, linked_tree, sandbox, case):
    launch, invoke, calls = entry
    _, _, directory, env = sandbox
    _, _, seed = launch("continued", workdir=linked_tree)
    state = seed.with_suffix(".state")
    wait_for(lambda: "run_exit=" in state.read_text())
    identity = next(line for line in state.read_text().splitlines() if line.startswith("worktree_id="))
    state.unlink()
    # run id の辞書順は新旧と逆にして、名前順ではなく終了時刻で選ぶことを固める。
    # chain は親の mtime のほうが新しい（掃除等で更新された）状態でも子を案内することを固める。
    runs = {"newest": [("zzz-old", 7200, "", "停止: 判断待ち"), ("aaa-new", 3600, "", "未完了: 続きあり")],
            "chain": [("aaa-child", 7200, "", "停止: 判断待ち"), ("zzz-parent", 3600, "", "停止: 判断待ち")]}[case]
    for run, age, _, report in runs:
        source = directory / f"{run}.state"
        extra = "continued_from=zzz-parent\n" if run == "aaa-child" else ""
        source.write_text(f"run_id={run}\n{identity}\nsummary=#114 継続\nsession_id=tid\nrun_exit=0\n{extra}")
        source.with_suffix(".report").write_text(report + "\n")
        os.utime(source, (time.time() - age,) * 2)
    env["CODEX_SUMMARY"] = "#114 継続"
    request = linked_tree.parent / "prompt"
    before = calls.read_text()
    result = invoke("impl", linked_tree, request)
    expected = {"newest": "aaa-new", "chain": "aaa-child"}[case]
    assert result.returncode == 2 and result.stdout == ""
    assert f"codex-impl --continue {expected} {request}" in result.stderr
    assert result.stderr.count("codex-impl --continue") == 1
    assert calls.read_text() == before


@pytest.mark.parametrize("case", ["expired", "expired-unfinished", "recent", "active", "locked", "superseded",
                                  "shared-fresh", "invalid-id", "not-stopped", "unfinished",
                                  "refreshed", "failure"])
def test_archive_stale_stopped(entry, sandbox, case):
    launch, _, calls = entry
    tmp, fake_bin, directory, _ = sandbox
    done = tmp / "sweep-done"
    sweep_errors = tmp / "sweep-errors"
    python = fake_bin / "python3"
    python.write_text(f"""#!/bin/sh
if [ "${{2:-}}" != archive-stale ]; then exec '{sys.executable}' "$@"; fi
export PYTHONPATH="$PYTHONPATH:{tmp}:{Path(pytest.__file__).resolve().parents[1]}"
'{sys.executable}' "$@" 2> '{sweep_errors}'
printf '%s\\n' "$?" > '{done}.next'
mv '{done}.next' '{done}'
""")
    python.chmod(0o755)
    source = directory / "stopped-run.state"
    session = "invalid id" if case == "invalid-id" else "old-session"
    source.write_text(f"run_id={source.stem}\nsession_id={session}\n"
                      + ("" if case == "unfinished" else "run_exit=0\n"))
    source.with_suffix(".report").write_text({"not-stopped": "完了\n停止: 本文中\n",
                                             "expired-unfinished": "未完了: 続きあり\n"}.get(case, "停止: 判断待ち\n"))
    age = 86400 + (-60 if case == "recent" else 60)
    os.utime(source, (time.time() - age,) * 2)
    if case in ("active", "superseded"):
        (directory / "continued.state").write_text(f"continued_from={source.stem}\n"
                                                   + ("run_exit=0\n" if case == "superseded" else ""))
    if case == "shared-fresh":
        sibling = directory / "sibling.state"
        sibling.write_text(source.read_text().replace(source.stem, sibling.stem))
        sibling.with_suffix(".report").write_text("停止: 新しい判断待ち\n")
    if case == "refreshed":
        (tmp / "sitecustomize.py").write_text(
            "import fcntl, os\nflock = fcntl.flock\n"
            f"def refresh(fd, mode):\n    flock(fd, mode)\n    os.utime({str(source)!r}, None)\n"
            "fcntl.flock = refresh\n")
    with (directory / "continue-old-session.lock").open("a") as lock:
        if case == "locked":
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for attempt in (1, 2):
            done.unlink(missing_ok=True)
            _, _, launched = launch("archive-fail" if case == "failure" else "boot", "exec")
            assert wait_for(lambda: done.read_text().strip()) == "0"
            wait_for(lambda: "run_exit=" in launched.with_suffix(".state").read_text())
            history = [line for line in calls.read_text().splitlines() if line != "exec"]
            expired = case.startswith("expired")
            expected = ["archive", session] * (attempt if case == "failure" else int(expired))
            assert history == expected, sweep_errors.read_text()
            assert ("archived=1" in source.read_text().splitlines()) == expired
            if case == "refreshed":
                assert source.stat().st_mtime > time.time() - 60
            if case == "expired":
                # Keep the marked run eligible by age to exercise the marker independently.
                os.utime(source, (time.time() - age,) * 2)


def test_exec_continue_failure(entry, linked_tree, sandbox):
    launch, invoke, calls = entry
    source, _, base = launch("stopped", "exec", workdir=linked_tree)
    watch_done(invoke, source, base)
    run, _, result = launch("resume-fail", "exec", previous=source)
    output = watch_done(invoke, run, result)
    assert "異常終了" in output and "報告あり" not in output
    assert "起動に失敗" in result.with_suffix(".report").read_text()
    tmp, fake_bin, _, _ = sandbox
    done = tmp / "failure-sweep-done"
    python = fake_bin / "python3"
    python.write_text(f"""#!/bin/sh
if [ "${{2:-}}" != archive-stale ]; then exec '{sys.executable}' "$@"; fi
'{sys.executable}' "$@"
printf '%s\n' "$?" > '{done}'
""")
    python.chmod(0o755)
    state = base.with_suffix(".state")
    os.utime(state, (time.time() - 86500,) * 2)
    calls.write_text("")
    launch("boot", "exec")
    assert wait_for(lambda: done.read_text().strip()) == "0"
    assert "archive" not in calls.read_text().splitlines()


@pytest.mark.parametrize("case,reason", [
    pytest.param("missing", "state", id="missing"),
    pytest.param("active", "終了を確認", id="active"),
    pytest.param("report", "報告1行目", id="report"),
    pytest.param("session", "会話 ID", id="session"),
    pytest.param("gone", "作業先がありません", id="gone"),
    pytest.param("replaced", "同じ作業場所", id="replaced"),
    pytest.param("alias-active", "同じ会話の続きが実行中", id="alias-active"),
])
def test_continue_refuses_without_run(entry, linked_tree, case, reason):
    launch, invoke, calls = entry
    source, _, base = launch("stopped", workdir=linked_tree)
    watch_done(invoke, source, base)
    state = base.with_suffix(".state")
    if case == "missing":
        source = "absent"
    elif case == "active":
        state.write_text(state.read_text().replace("run_exit=0\n", ""))
    elif case == "report":
        base.with_suffix(".report").write_text("完了\n停止: 本文中\n")
    elif case == "session":
        state.write_text(state.read_text().replace("session_id=tid\n", ""))
    elif case in ("gone", "replaced"):
        linked_tree.rename(linked_tree.with_name("moved"))
        if case == "replaced":
            linked_tree.symlink_to(linked_tree.parent / "repo")
    else:
        _, _, active = launch("term", previous=source, request=linked_tree.parent / "prompt")
        wait_for(lambda: active.with_suffix(".steer").exists())
        alias = base.with_name("another-source")
        alias.with_suffix(".state").write_text(state.read_text().replace(f"run_id={source}", f"run_id={alias.name}"))
        alias.with_suffix(".report").write_bytes(base.with_suffix(".report").read_bytes())
        source = alias.name
    before = set(state.parent.glob("*.state")), calls.read_bytes()
    refused = invoke("impl", "--continue", source, linked_tree.parent / "prompt")
    assert refused.returncode != 0 and refused.stdout == "" and reason in refused.stderr
    assert (set(state.parent.glob("*.state")), calls.read_bytes()) == before


def test_resume_turn_error_retains_session(entry, linked_tree):
    launch, invoke, calls = entry
    source, _, base = launch("stopped", workdir=linked_tree)
    watch_done(invoke, source, base)
    calls.write_text("")
    run, _, result = launch("resume-turn-error", previous=source)
    watch_done(invoke, run, result)
    history = calls.read_text().splitlines()
    assert "thread/resume" in history and "turn/start" in history and "archive" not in history
    assert "session_id=tid" in result.with_suffix(".state").read_text().splitlines()


def test_resume_archived_session_tells_how_to_unarchive(entry, linked_tree):
    launch, invoke, calls = entry
    source, _, base = launch("stopped", workdir=linked_tree)
    watch_done(invoke, source, base)
    run, _, result = launch("resume-archived", previous=source)
    watch_done(invoke, run, result)
    text = result.with_suffix(".log").read_text() + result.with_suffix(".report").read_text()
    assert "is archived" in text and "保管を解除" in text


def test_resume_other_error_has_no_unarchive_hint(entry, linked_tree):
    launch, invoke, calls = entry
    source, _, base = launch("stopped", workdir=linked_tree)
    watch_done(invoke, source, base)
    run, _, result = launch("resume-turn-error", previous=source)
    watch_done(invoke, run, result)
    assert "保管を解除" not in result.with_suffix(".log").read_text() + result.with_suffix(".report").read_text()


def test_resume_failure_retains_new_run(entry, linked_tree):
    launch, invoke, calls = entry
    source, _, base = launch("stopped", workdir=linked_tree)
    watch_done(invoke, source, base)
    run, _, result = launch("boot", previous=source, request=linked_tree.parent / "prompt")
    assert run != source and "異常終了" in watch_done(invoke, run, result)
    assert "run_exit=1" in result.with_suffix(".state").read_text().splitlines()
    assert result.with_suffix(".report").read_text().startswith("異常終了:")
    assert calls.read_text().splitlines().count("app-server") == 2


@pytest.mark.parametrize("scenario,turns", [("archive-fail", 1)])
def test_archive_after_final_turn(entry, scenario, turns):
    launch, invoke, calls = entry
    run, _, base = launch(scenario, "app-server")
    watch_done(invoke, run, base)
    history = calls.read_text().splitlines()
    assert history.count("turn/start") == turns
    assert history.count("archive") == 1
    assert history.index("archive") > max(i for i, call in enumerate(history) if call == "turn/start")
    assert history[-2:] == ["archive", "tid"]
    assert "run_exit=0" in base.with_suffix(".state").read_text().splitlines()
    if scenario == "archive-fail":
        assert "スレッドの archive に失敗: tid" in base.with_suffix(".log").read_text()


@pytest.mark.parametrize("prefix,tid", [
    ("", "tid"),
    ("2026-12-15T08:10:24Z WARN startup\nCodex の設定が速さ優先です（/config.toml）。\n", "tid"),
    ("user\n", None),
])
def test_log_header(tmp_path, monkeypatch, prefix, tid):
    monkeypatch.syspath_prepend(str(ROOT / "lib"))
    from codex_rollout import log_header

    log = tmp_path / "run.log"
    log.write_text(prefix + "OpenAI Codex v0.177.4\n--------\nmodel: fake\nsession id: tid\n--------\n")
    assert log_header(log) == (("0.177.4", "fake", tid) if tid else (None, None, None))
    header = subprocess.check_output(
        ["bash", "-c", 'source "$1"; extract_codex_log_header "$2"', "_", ROOT / "bin/_codex_common.sh", log],
        text=True,
    )
    assert header.split("\t")[0] == ("fake" if tid else "unresolved")


def test_exhausted(entry):
    launch, invoke, calls = entry
    run, _, base = launch("exhausted", "app-server")
    watch = watch_done(invoke, run, base)
    state = base.with_suffix(".state").read_text().splitlines()
    assert "run_exit=0" in state and "continue_count=3" in state
    assert calls.read_text().splitlines().count("turn/start") == 4
    assert base.with_suffix(".report").read_text().strip() == "未完了: 続きあり"
    assert "VERDICT:" not in watch and f"EXIT: {run} 未完了（続きあり）" in watch
    status = invoke("status", run)
    assert status.returncode == 0 and "状態     : 未完了（続きあり）" in status.stdout


def test_watch_exit_race(sandbox):
    tmp, _, state, env = sandbox
    run = "impl-race"
    path = state / f"{run}.state"
    log = path.with_suffix(".log")
    path.write_text(f"transport=app-server\npid=12345\nlog={log}\n")
    log.write_text("OpenAI Codex v0.177.4\n--------\nmodel: fake\n--------\n")
    log.with_suffix(".report").write_text("完了\n")
    # Publish the final state exactly when the watcher observes that the child exited.
    startup = tmp / "watch-bash-env"
    startup.write_text('kill() { printf "run_exit=0\\n" >> "$RACE_STATE"; return 1; }\n')
    result = subprocess.run([ROOT / "bin/codex-watch", run], text=True, capture_output=True, timeout=8,
                            env={**env, "BASH_ENV": str(startup), "RACE_STATE": str(path)})
    assert result.returncode == 0 and "run_exit=0" in path.read_text()
    events = [line.split(":")[0] for line in result.stdout.splitlines() if line.startswith(("VERDICT:", "EXIT:"))]
    assert events == ["VERDICT", "EXIT"]


def test_term(entry):
    launch, invoke, calls = entry
    run, _, base = launch("term", "app-server")
    address = base.with_suffix(".steer")
    target = wait_for(lambda: json.loads(address.read_text()))
    state = base.with_suffix(".state")
    fields = dict(line.split("=", 1) for line in state.read_text().splitlines())
    os.kill(int(fields["pid"]), signal.SIGTERM)
    pids = next(line.split()[1:] for line in calls.read_text().splitlines() if line.startswith("pids "))

    def reaped():
        for pid in pids:
            try:
                os.kill(int(pid), 0)
            except ProcessLookupError:
                continue
            return False
        return True

    wait_for(reaped)
    wait_for(lambda: "run_exit=143" in state.read_text().splitlines())
    history = calls.read_text().splitlines()
    assert history.count("turn/interrupt") == history.count("interrupted") == 1
    assert not address.exists() and not Path(target["socket"]).exists()


@pytest.mark.parametrize("scenario,turns", [("boot", 0), ("lost", 1), ("permissions", 0)])
def test_failed_start(entry, scenario, turns):
    launch, invoke, calls = entry
    run, _, base = launch(scenario, "app-server")
    assert "異常終了" in watch_done(invoke, run, base)
    history = calls.read_text().splitlines()
    assert history.count("turn/start") == turns
    assert history.count("app-server") == 1 and "exec" not in history
    assert not base.with_suffix(".steer").exists()


@pytest.mark.parametrize("scenario,report,turns", [("overrun", "停止: 見込み超過", 1),
                                                     ("failed", "未完了: 続きあり", 2), ("filtered", "未完了: 続きあり", 2)])
def test_final_report(entry, scenario, report, turns):
    launch, invoke, calls = entry
    run, _, base = launch(scenario, "app-server")
    watch = watch_done(invoke, run, base)
    assert ("VERDICT:" in watch) == (turns == 1)
    assert ("FILTERED:" in watch, "異常終了" in watch) == (scenario == "filtered", scenario == "failed")
    assert calls.read_text().splitlines().count("turn/start") == turns
    assert base.with_suffix(".report").read_text() == report + "\n"
    status = invoke("status", run).stdout
    assert report in status and ("異常終了" in status) == (turns == 2)


def test_steer_and_stale(entry):
    launch, invoke, calls = entry
    run, hint, base = launch("steer", "app-server")
    path = base.with_suffix(".steer")
    old = wait_for(lambda: json.loads(path.read_text()))
    for text, expected in [("reject", "fixture rejected"), ("unknown", "受付不明"), (" \t", "不正")]:
        result = invoke("watch", "send", run, text)
        assert result.returncode != 0 and expected in result.stdout + result.stderr
    assert invoke("watch", "send", "../" + run, "x").returncode != 0
    sent = invoke("watch", "send", run, "continue")
    assert sent.returncode == 0 and "受付済み（既読は未確認）" in sent.stdout
    current = wait_for(lambda: (row if (row := json.loads(path.read_text())) != old else None))
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(12)
        client.connect(current["socket"])
        client.sendall(json.dumps({"target": old["target"], "text": "stale"}).encode() + b"\n")
        assert not json.load(client.makefile())["ok"]
    text = '追記 "β" \\n\nnext'
    assert invoke("watch", "send", run, text).returncode == 0
    watch = watch_done(invoke, run, base)
    command = 'codex-watch() { printf "%s\\n" "$@"; }; ' + hint.removeprefix("途中で送る: ")
    assert subprocess.check_output(["bash", "-c", command], text=True).splitlines() == ["send", run, "<文>"]
    assert watch.count(hint) == 1 and "VERDICT:" in watch
    assert base.with_suffix(".report").read_text() == "完了\n" + text[::-1] + "\n"
    assert json.dumps(text) in calls.read_text().splitlines()
    assert not path.exists() and invoke("watch", "send", run, "late").returncode != 0


def test_send_disconnect(entry):
    launch, invoke, calls = entry
    run, _, base = launch("steer", "app-server")
    wait_for(lambda: base.with_suffix(".steer").exists())
    result = invoke("watch", "send", run, "disconnect")
    assert result.returncode != 0 and "受付不明" in result.stdout + result.stderr
    assert "異常終了" in watch_done(invoke, run, base)
    assert calls.read_text().splitlines().count("turn/steer") == 1


if __name__ == "__main__":
    fake()
