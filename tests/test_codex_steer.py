"""Offline steering contracts through the production launcher and watcher."""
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
            report.write_text("完了\n" if "resume" in sys.argv else "未完了: 続きあり\n")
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
                turn = "second" if method.endswith("resume") else "first"
                profile = ":workspace" if scenario == "permissions" else params["permissions"]
                emit(id=rid, result={"thread": {"id": thread}, "cwd": os.getcwd(), "approvalPolicy": "never",
                                     "model": params["model"], "activePermissionProfile": {"id": profile}})
                continue
            if method == "turn/start":
                assert params["serviceTier"] == "default"
                if scenario == "lost":
                    return
                if scenario in ("overrun", "archive-fail"):
                    finish("停止: 見込み超過")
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
                      "設計レビュー: 対象外（試験）\n共通部品: 新規\n見込み: 1分\n")
    calls = tmp / "calls"
    env.update(CODEX_SUMMARY="#0", CODEX_IMPL_ALLOW_MAIN="1", CODEX_IMPL_NO_BROWSER="1",
               CODEX_IMPL_ALLOW_MISSING_NODE_MODULES="1", CODEX_IMPL_MODEL="gpt-6.2-sol", CODEX_MODEL_REASON="試験の判断",
               CODEX_HOME=str(tmp / "codex-home"), CALLS=str(calls),
               MUTATION_HIT=os.environ.get("MUTATION_HIT", str(tmp / "unused-hit")))

    def invoke(program, *args):
        return subprocess.run([str(root / "bin" / ("codex-" + program)), *map(str, args)],
                              env=env, capture_output=True, text=True, timeout=18)

    def launch(scenario, transport=None):
        env["SCENARIO"] = scenario
        if transport is not None:
            env["CODEX_IMPL_TRANSPORT"] = transport
        result = invoke("impl", tmp, prompt, "日本語 '追記'" if scenario == "steer" else "impl")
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


def test_default_transport(entry):
    launch, invoke, calls = entry
    run, _, base = launch("overrun")
    watch_done(invoke, run, base)
    expected = "app-server"
    assert f"transport={expected}" in base.with_suffix(".state").read_text().splitlines()
    assert calls.read_text().splitlines()[0] == expected


@pytest.mark.parametrize("scenario,turns", [("exhausted", 4), ("archive-fail", 1)])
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
