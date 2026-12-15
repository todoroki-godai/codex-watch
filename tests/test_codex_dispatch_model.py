"""Codex CLI regressions for launch dispatch and rollout command records."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

import pytest

from test_codex_review_cli import (
    BIN_DIR, VALID_GOAL_CUT, _init_git_repo, _write_executable, fake_bin,
)

HASH_LINE = "同じかの確かめ（作った結果・写し・反映先が元と一致するか）は、両側を同じ並び・同じ形で要約したハッシュと件数の一致で済ませ、全件を読んで1件ずつ照合しない。ずれたときだけ中身を開いて差を探す。"
ASTRA = "gpt-6.3-astra"
SOL = "gpt-6.2-sol"
TERRA = "gpt-6.1-terra"
REASON = "③ 永続データ移行の復元手順に波及する"
FIRST_DESIGN = "① データ復元設計の境界を検討する"
DECISION_LINE = "迷う点は合理的な暫定案を決めて進み、何を採ったか・理由を報告に書く（依頼文と決まり文句が止まると定めた条件には従う）。目的を満たすまで続け、途中の区切りで報告して終えない。止まってよいのは、見込み超過・頭の判断が要るとき・外部の事情で進めないときだけ。報告の1行目は、終えたら「完了」、理由があって止まるなら「停止: <理由>」（見込み超過は「停止: 見込み超過」）、どうしても途中で区切るなら「未完了: 続きあり」にする。"
DESIGN_LINE = "依頼文の設計レビューの行は起動口が確かめた（対象外のときは頭がそう判断した）。~/.claude/rules にある頭向けの着手前の関門（設計レビューの有無・巡・作業枝の土台の新しさ）を自分で当て直して止まらない。作業枝の土台が古くても止まらない（本線への取り込みは頭が行う）。依頼文が個別に定めた作業枝・止まる条件には従う。"
LOCAL_TEST_LINE = (
    "手元で回す試験は、変えたファイルとその近くの試験・依存先込みの lint/typecheck だけ。"
    "パッケージ全体・リポジトリ全体の試験は頭が AWS で回すので回さない（依頼文が明示的に求めた場合を除く）。"
)
GREP_LINE = "直したら、同じ値・同じ記述・同じ呼び出しの他の出現を git grep で探し、全部に入れたか（入れなかったものは理由）を報告に書く。同じ処理のスクリプトを2回以上書くなら、使い捨てにせずファイルに残し、次からはそれを回す。"


@pytest.fixture()
def dispatch(tmp_path, fake_bin):
    original = tmp_path / "original"
    original.mkdir()
    (original / "auth.json").write_text("synthetic token")
    (original / "config.toml").write_text('[mcp_servers.secret]\ncommand="synthetic token"\n')
    work = tmp_path / "work"
    work.mkdir()
    _init_git_repo(work)
    prompt = tmp_path / "prompt with spaces.md"
    prompt.write_text("直しの出所: なし\n見込み量: 1ファイル・1行\nいま起きている件数: 1件\n設計レビュー: 対象外（試験）\n共通部品: 新規\n点検:\n- 突き合わせ: 済\n- 出所の付記: 済\n"
                      "- 直し残しの検索: 済\n- Must: 済\n")
    body = tmp_path / "body"
    body.write_text("gh fixture body\n")

    _write_executable(fake_bin / "aws",
                      f"#!/bin/sh\ntouch {shlex.quote(str(tmp_path / 'aws-called'))}\nexit 1\n")
    _write_executable(fake_bin / "codex", f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
root = Path({str(tmp_path)!r})
if sys.argv[1] == "app-server":
    (root / "probe").touch()
    raise AssertionError(sys.argv)
elif sys.argv[1] == "exec":
    (root / "stdin").write_bytes(sys.stdin.buffer.read())
    seen = root / "exec.tmp"
    seen.write_text(json.dumps([sys.argv[1:], sorted(os.environ)]))
    seen.rename(root / "exec")
else:
    raise AssertionError(sys.argv)
""")

    env = {key: value for key, value in os.environ.items() if not key.startswith(("CODEX_", "REVIEW_"))}
    env.update(PATH=f"{fake_bin}:{os.environ['PATH']}", HOME=str(tmp_path),
               CODEX_HOME=str(original), CODEX_SUMMARY="#1", CODEX_WATCH_DIR=str(tmp_path / "state"),
               OPENAI_API_KEY="synthetic token", GH_TOKEN="synthetic token",
               CODEX_IMPL_ALLOW_MAIN="1", CODEX_IMPL_ALLOW_MISSING_NODE_MODULES="1",
               CODEX_MODEL_REASON="設計判断",
               CODEX_SKILLS_FILTER="off", FAKE_GH_BODY=str(body),
               CODEX_REVIEW_ADAPTER=str(tmp_path / "no-adapter"),
               CODEX_REVIEW_KIND_LABEL="設計", REVIEW_TARGET="issue:example-org/example-repo#1",
               REVIEW_GOAL_CUT=VALID_GOAL_CUT)

    def run(launcher, *, prompt_bytes=None, **settings):
        if prompt_bytes is not None:
            prompt.write_bytes(prompt_bytes)
        return subprocess.run([str(BIN_DIR / f"codex-{launcher}"), str(work), str(prompt)],
                              env=dict(env, **settings), capture_output=True, text=True, timeout=12)

    return run


def check_dispatch(result, path, launcher, model, reason=None):
    assert result.returncode == 0, result.stderr
    deadline = time.monotonic() + 2
    while not (path / "exec").exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    argv, env_keys = json.loads((path / "exec").read_text())
    assert argv.count("-m") == 1 and argv[argv.index("-m") + 1] == model
    assert all(k not in env_keys for k in ("CODEX_ASTRA_REASON", "ASTRA_REASON", "CODEX_MODEL_REASON", "MODEL_REASON"))
    run_id = result.stdout.strip()
    state = dict(line.split("=", 1) for line in
                 (path / "state" / f"{run_id}.state").read_text().splitlines())
    assert state["run_id"] == run_id
    assert state["requested_model"] == model and state.get("astra_reason") == reason
    model_lines = [line for line in result.stderr.splitlines() if line.startswith("モデル: ")]
    option = f"CODEX_{launcher.upper()}_MODEL"
    guidance = ("通常は sol、全体の設計・レビューの繰り返し・設計し直しは "
                if launcher == "review" else
                "判断の要らない機械作業は luna、通常は terra、大事な場面・難しい作業は sol、全体の設計・設計し直しは ")
    guidance += f"astra（理由の指定が必要）を {option} で指定"
    assert model_lines == [f"モデル: {model}（{guidance}）"]
    return state


def check_rejected(result, path, prior=()):
    assert result.returncode == 2, result.stderr
    assert not (path / "exec").exists()
    assert not (path / "aws-called").exists()
    assert tuple((path / "state").glob("*")) == prior


def test_impl_state_tracks_outer_process_across_second_boundary(dispatch, tmp_path, fake_bin):
    bash_env = tmp_path / "bash-env"
    launch_time = tmp_path / "launch-time"
    # Advance the clock at the spawn boundary. Managed workers cannot run ps.
    bash_env.write_text('''trap 'if [[ $BASH_COMMAND == run_codex\\ * ]]; then
        before=$(date +%s)
        while [[ $(date +%s) == "$before" ]]; do sleep 0.01; done
        date +%s > "$WATCH_TEST_LAUNCH_TIME"
    fi' DEBUG
''')
    codex = fake_bin / "codex"
    release = tmp_path / "release"
    codex.write_text(codex.read_text() + f"\nimport time\nwhile not Path({str(release)!r}).exists(): time.sleep(0.01)\n")
    try:
        result = dispatch("impl", CODEX_IMPL_MODEL=SOL, BASH_ENV=str(bash_env),
                          WATCH_TEST_LAUNCH_TIME=str(launch_time))
        assert result.returncode == 0, result.stderr
        run_id = result.stdout.strip()
        state_file = tmp_path / "state" / f"{run_id}.state"
        state = dict(line.split("=", 1) for line in state_file.read_text().splitlines())
        assert state["run_id"] == run_id
        os.kill(int(state["pid"]), 0)
        process_started = int(launch_time.read_text())
        assert 0 <= int(state["started_at"]) - process_started <= 5
        assert state["started_at_human"]
    finally:
        release.touch()
    deadline = time.monotonic() + 5
    while "continue_count=0\n" not in state_file.read_text() and time.monotonic() < deadline:
        time.sleep(0.01)
    settled = dict(line.split("=", 1) for line in state_file.read_text().splitlines())
    assert settled["first_stop_kind"] == "報告なし" and settled["continue_count"] == "0"


@pytest.mark.parametrize("launcher", ["impl", "review"])
@pytest.mark.parametrize("model", [None, "", " \t　"], ids=["unset", "empty", "whitespace"])
def test_missing_model_rejected_without_codex(dispatch, tmp_path, launcher, model):
    option = f"CODEX_{launcher.upper()}_MODEL"
    settings = {} if model is None else {option: model}
    result = dispatch(launcher, **settings)
    check_rejected(result, tmp_path)
    assert "拒否: モデルの指定がありません" in result.stderr
    assert option in result.stderr
    guidance = ("通常は sol、全体の設計・レビューの繰り返し・設計し直しは "
                "astra（理由の指定が必要）を使用してください。" if launcher == "review" else
                "判断の要らない機械作業は luna、通常は terra、大事な場面・難しい作業は sol、\n"
                "全体の設計・設計し直しは astra（理由の指定が必要）を使用してください。")
    assert guidance in result.stderr
    assert not (tmp_path / "probe").exists()


def test_missing_model_preflight_exit_code(tmp_path):
    result = subprocess.run(["python3", str(BIN_DIR.parent / "lib/codex_dispatch_model.py"),
                             str(tmp_path), "", "CODEX_IMPL_MODEL"],
                            capture_output=True, text=True, timeout=12)
    assert result.returncode == 2
    assert "拒否: モデルの指定がありません" in result.stderr


@pytest.mark.parametrize("body", [
    "直しの出所: なし\n見込み量: 1ファイル・1行\nいま起きている件数: 1件\n設計レビュー: 対象外（試験）\n共通部品: 新規\n　日本語と `$(exit 99)`\n\n",
    "直しの出所: なし\r\n見込み量: 1ファイル・1行\r\nいま起きている件数: 1件\r\n設計レビュー: 対象外（試験）\r\n共通部品: 新規\r\n依頼文はパッケージ全体の試験を明示的に求める",
    f"直しの出所: なし\n見込み量: 1ファイル・1行\nいま起きている件数: 1件\n設計レビュー: 対象外（試験）\n共通部品: 新規\n{LOCAL_TEST_LINE}\n" + "詳細 " * 24_000 + "\n",
], ids=["utf8-with-trailing-newlines", "crlf-without-final-newline", "large-with-existing-line"])
def test_impl_prepends_local_test_line_to_child_stdin(dispatch, tmp_path, body):
    original = body.encode("utf-8")
    result = dispatch("impl", prompt_bytes=original, CODEX_IMPL_MODEL=SOL)
    state = check_dispatch(result, tmp_path, "impl", SOL)
    suffix = f"\n{HASH_LINE}\n\n見込み量の超過で止まるときは、報告の1行目を `停止: 見込み超過` とだけ書く。既存の試験の期待値を今回の変更に合わせて直す分は見込み量に数えず、直した試験のファイル数と行数を報告に書く（新しく足す試験は数える）\n"
    *existing, frugal, remaining = (tmp_path / "stdin").read_bytes().split(b"\n", 5)
    assert existing == [line.encode() for line in (DECISION_LINE, DESIGN_LINE, LOCAL_TEST_LINE, GREP_LINE)]
    assert "試験・ログの長い出力" in frugal.decode()
    assert remaining == original + suffix.encode()
    assert Path(state["prompt"]).read_bytes() == original


def test_impl_prepends_grep_line_after_local_test_line(dispatch, tmp_path):
    result = dispatch("impl", CODEX_IMPL_MODEL=SOL)
    check_dispatch(result, tmp_path, "impl", SOL)
    assert LOCAL_TEST_LINE + "\n" + GREP_LINE + "\n" in (tmp_path / "stdin").read_text()


@pytest.mark.parametrize("launcher", ["impl", "review"])
@pytest.mark.parametrize("model", [SOL, ASTRA, TERRA, ASTRA.upper(), "unknown-model"])
def test_explicit_model_is_preserved(dispatch, tmp_path, launcher, model):
    reason = REASON if model.lower() == ASTRA else None
    result = dispatch(launcher, CODEX_ASTRA_REASON=reason or "",
                      **{f"CODEX_{launcher.upper()}_MODEL": model})
    check_dispatch(result, tmp_path, launcher, model, reason)
    assert not (tmp_path / "probe").exists()


@pytest.mark.parametrize("launcher", ["impl", "review"])
@pytest.mark.parametrize("short,model", [("terra", TERRA), ("sol", SOL), ("astra", ASTRA), ("luna", "gpt-6-luna")])
def test_alias_dispatch(dispatch, tmp_path, launcher, short, model):
    result = dispatch(launcher, CODEX_ASTRA_REASON=REASON, **{f"CODEX_{launcher.upper()}_MODEL": short})
    check_dispatch(result, tmp_path, launcher, model, REASON if short == "astra" else None)


@pytest.mark.parametrize("model,reason,astra,accepted", [("luna", "", "", True), ("terra", "", "", False), ("astra", "理由", "", False), ("Terra", "理由", "", True)])
def test_alias_reason_and_case(dispatch, tmp_path, model, reason, astra, accepted):
    result = dispatch("impl", CODEX_IMPL_MODEL=model, CODEX_MODEL_REASON=reason, CODEX_ASTRA_REASON=astra)
    if accepted:
        check_dispatch(result, tmp_path, "impl", "gpt-6-luna" if model == "luna" else model)
    else:
        check_rejected(result, tmp_path)


def test_explicit_model_skips_rpc_and_design_first_round_is_proven(dispatch, tmp_path):
    result = dispatch("review", CODEX_REVIEW_MODEL=ASTRA, CODEX_ASTRA_REASON=FIRST_DESIGN)
    state = check_dispatch(result, tmp_path, "review", ASTRA, FIRST_DESIGN)
    assert state["round"] == "1"
    assert not (tmp_path / "probe").exists()


@pytest.mark.parametrize("launcher", ["impl", "review"])
@pytest.mark.parametrize("reason", ["", "③", "③　", "③ 要件\u2028injected=1"])
def test_astra_family_rejects_missing_or_non_line_reason(dispatch, tmp_path, launcher, reason):
    result = dispatch(launcher, CODEX_ASTRA_REASON=reason,
                      **{f"CODEX_{launcher.upper()}_MODEL": "GPT-6.2-ASTRA-2026-11-21"})
    check_rejected(result, tmp_path)
    assert "CODEX_ASTRA_REASON" in result.stderr
    assert not (tmp_path / "probe").exists()


@pytest.mark.parametrize(("launcher", "context"), [
    ("impl", {}), ("review", {"CODEX_REVIEW_KIND_LABEL": "コード"}),
    ("review", {"REVIEW_TARGET": "none:fixture"}), ("review", {"CODEX_REVIEW_NO_GATE": "fixture"}),
])
def test_first_design_reason_requires_actual_design_round(dispatch, tmp_path, launcher, context):
    result = dispatch(launcher, CODEX_ASTRA_REASON=FIRST_DESIGN,
                      **{f"CODEX_{launcher.upper()}_MODEL": ASTRA}, **context)
    check_rejected(result, tmp_path)
    assert "設計巡1" in result.stderr


def test_existing_must_only_round_blocks_astra_even_with_reason(dispatch, tmp_path):
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    earlier = state_dir / "earlier.state"
    snapshot = "review_target=issue:example-org/example-repo#1\nkind_label=設計\nhead_sha=old-head\n"
    earlier.write_text(snapshot)
    result = dispatch("review", CODEX_REVIEW_MODEL=ASTRA, CODEX_ASTRA_REASON=REASON)
    check_rejected(result, tmp_path, prior=(earlier,))
    assert earlier.read_text() == snapshot
    assert "Must 解消だけ" in result.stderr


def test_review_dry_run_skips_resolution_and_dispatch(dispatch, tmp_path):
    result = dispatch("review", CODEX_REVIEW_GATE_CHECK="1")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["total_round"] == 1
    assert "モデル: " not in result.stderr
    assert not (tmp_path / "probe").exists()
    assert not (tmp_path / "exec").exists()
    assert not list((tmp_path / "state").glob("*"))


def test_review_does_not_append_hash_line(dispatch, tmp_path):
    result = dispatch('review', CODEX_REVIEW_MODEL=SOL)
    check_dispatch(result, tmp_path, 'review', SOL)
    assert HASH_LINE.encode() not in (tmp_path / 'stdin').read_bytes()


def test_impl_continues_when_hash_template_missing(dispatch, tmp_path, monkeypatch):
    import shutil
    import test_codex_dispatch_model as module

    copy = tmp_path / 'launcher-copy'
    for name in ('bin', 'lib', 'templates'):
        shutil.copytree(BIN_DIR.parent / name, copy / name)
    (copy / 'templates/hash-check.md').unlink()
    monkeypatch.setattr(module, 'BIN_DIR', copy / 'bin')
    result = dispatch('impl', CODEX_IMPL_MODEL=SOL)
    check_dispatch(result, tmp_path, 'impl', SOL)
    assert '警告: ハッシュ照合のテンプレートを読めません。' in result.stderr
    assert HASH_LINE.encode() not in (tmp_path / 'stdin').read_bytes()


@pytest.mark.parametrize(('model', 'reason', 'astra'), [
    (TERRA, '', ''), (SOL, ' \t　', ''), (TERRA, '理由\n追加', ''),
    (ASTRA, '', REASON), (TERRA, '不正\udcff', ''),
])
def test_impl_rejects_invalid_model_reason(dispatch, tmp_path, model, reason, astra):
    result = dispatch('impl', CODEX_IMPL_MODEL=model, CODEX_MODEL_REASON=reason,
                      CODEX_ASTRA_REASON=astra)
    check_rejected(result, tmp_path)
    assert 'CODEX_MODEL_REASON' in result.stderr


@pytest.mark.parametrize(('model', 'reason', 'astra'), [
    ('gpt-6-luna', '', ''), (TERRA, '設計判断', ''), (ASTRA, '設計判断', REASON),
])
def test_impl_records_model_reason(dispatch, tmp_path, model, reason, astra):
    result = dispatch('impl', CODEX_IMPL_MODEL=model, CODEX_MODEL_REASON=reason,
                      CODEX_ASTRA_REASON=astra)
    state = check_dispatch(result, tmp_path, 'impl', model, astra or None)
    assert state.get('model_reason') == (reason or None)


def test_model_reason_failure_is_fail_open(dispatch, tmp_path, monkeypatch):
    import shutil
    import test_codex_dispatch_model as module

    copy = tmp_path / 'launcher-copy'
    for name in ('bin', 'lib', 'templates'):
        shutil.copytree(BIN_DIR.parent / name, copy / name)
    preflight = copy / 'lib/codex_dispatch_model.py'
    source = preflight.read_text()
    original = '    if model == MODEL_ALIASES["luna"]:'
    assert source.count(original) == 1
    preflight.write_text(source.replace(original, '    raise RuntimeError("fixture")\n' + original))
    monkeypatch.setattr(module, 'BIN_DIR', copy / 'bin')
    result = dispatch('impl', CODEX_IMPL_MODEL=TERRA, CODEX_MODEL_REASON='')
    state = check_dispatch(result, tmp_path, 'impl', TERRA)
    assert 'model_reason' not in state
    assert sum('CODEX_MODEL_REASON の確認に失敗' in line for line in result.stderr.splitlines()) == 1


RUNLOG = Path(__file__).resolve().parents[1] / 'bin/codex-runlog'


@pytest.fixture
def runlog(tmp_path):
    watch = tmp_path / 'watch'
    sessions = tmp_path / 'codex/sessions'
    watch.mkdir()
    sessions.mkdir(parents=True)
    (watch / 'test.log').write_text('OpenAI Codex v1\n--------\nsession id: a1\n--------\n')
    rollout = sessions / 'rollout-test-a1.jsonl'
    env = dict(os.environ, HOME=str(tmp_path), CODEX_WATCH_DIR=str(watch), CODEX_HOME=str(sessions.parent))

    def run(*items):
        records = [dict(timestamp='2026-12-09T01:00:00Z', payload=dict(type=event, item=item))
                   for event, item in items]
        rollout.write_text('bad JSON\n' + '\n'.join(map(json.dumps, records)))
        result = subprocess.run([RUNLOG, 'test'], env=env, capture_output=True, text=True, check=True)
        return result.stdout.splitlines()

    return run


def test_nonzero_and_full_command(runlog):
    command = ['bash', '-c', 'printf "literal \\n"\nexit 7']
    item = dict(type='CommandExecution', command=command, cwd='/a b', exit_code=7,
                aggregated_output='hidden test results')
    lines = runlog(('item_started', item), ('item_completed', item))
    assert len(lines) == 1 and 'hidden test results' not in lines[0]
    assert json.loads(lines[0]) == dict(line=3, timestamp='2026-12-09T01:00:00Z', cwd='/a b',
                                        exit_code=7, command=command)


def test_zero_and_unknown_are_distinct(runlog):
    lines = runlog(('item_completed', dict(type='CommandExecution', exit_code=0)),
                   ('item_completed', dict(type='CommandExecution')))
    assert [(r['line'], r['exit_code'], r['cwd'], r['command']) for r in map(json.loads, lines)] == [
        (2, 0, '不明', '不明'), (3, '不明', '不明', '不明')]
