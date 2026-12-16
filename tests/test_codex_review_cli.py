"""bin/codex-review の実発注口（シェル配線・state 保存）を直接叩くテスト。

方針（design-gate-v3.md / 2026-09-03 codex レビュー Should1）:
- lib/round_gate.py の純粋関数は test_round_gate.py で試験済み。ここで試すのは
  「シェルの配線」自体（--goal-cut の受け渡し・GATE_JSON の展開・state への goal_cut= 書き込み）。
  round_gate.py の LF 単体試験だけでは state 破壊まで検出できなかった、というのが実際に
  起きた欠陥の経路（Must1）だったため、発注口から固定する。
- 実際の `codex` CLI / `gh` CLI は一切呼ばない（fake スタブに差し替える）。fake 化するのは、
  発注が実際に外部（OpenAI / GitHub）へ副作用を及ぼすのを避けるため（read-only の `gate`
  判定だけなら実在する公開 issue を読むのは無害だが、`record`（gh api PATCH）は書き込みを
  伴うため必ず fake gh を使う）。
"""
from __future__ import annotations

import os
import re
import signal
import shlex
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

BIN_DIR = Path(__file__).resolve().parent.parent / "bin"
CODEX_REVIEW = BIN_DIR / "codex-review"


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_recorded_pid_forwards_stop_to_codex(fake_bin, tmp_path, sig):
    marker = tmp_path / "signal"
    _write_executable(fake_bin / "codex", "#!/usr/bin/env python3\n"
        "import signal, sys, time\n"
        "if '--version' in sys.argv: print('codex-cli 0.171.0'); sys.exit()\n"
        "if 'app-server' in sys.argv: sys.exit()\n"
        f"p = {str(marker)!r}\n"
        "def stop(sig, frame):\n open(p, 'w').write('TERM'); sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, stop)\n"
        "open(p, 'w').write('ready')\n"
        "time.sleep(8)\n")
    result = _run(fake_bin, tmp_path, review_target="none:fixture", review_goal_cut="", gate_check=False)
    assert result.returncode == 0, result.stderr
    state = next((tmp_path / "state").glob("*.state")).read_text()
    pid = int(re.search(r"(?m)^pid=(\d+)$", state).group(1))
    for _ in range(200):
        if marker.exists(): break
        time.sleep(.01)
    assert marker.read_text() == "ready"
    os.kill(pid, sig)
    for _ in range(200):
        if marker.read_text() == "TERM": break
        time.sleep(.01)
    assert marker.read_text() == "TERM"

VALID_GOAL_CUT = "30.04分/周 | 根拠: pitfall #588 の実測（2026-08-26 cider-power-lp） | 取得日: 2026-08-26"
CONFIG_MODEL_RESPONSE_SH = (
    "if [ \"$1\" = --version ]; then echo 'codex-cli 0.171.0'; exit 0; fi\n"
    "if [ \"$1\" = app-server ]; then\n"
    "  read -r request; echo '{\"id\":1,\"result\":{}}'\n"
    "  read -r notification; read -r request\n"
    "  echo '{\"id\":2,\"result\":{\"config\":{\"model\":\"gpt-6.1-terra\"}}}'\n"
    "  exit 0\n"
    "fi\n"
)


def _write_executable(path: Path, script: str) -> None:
    path.write_text(script)
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture()
def fake_bin(tmp_path: Path) -> Path:
    """fake `gh` / `codex` を PATH に置くためのディレクトリを用意する。

    `gh <kind> view ... --json body -q .body` は `$FAKE_GH_BODY`（無ければ空）を body として
    返す。`gh api ... -X PATCH --input -` は標準入力の JSON から `body` を取り出し
    `$FAKE_GH_BODY` へ保存する（read-modify-write の往復を模擬。実際の GitHub へは一切
    書き込まない）。往復を模擬しないと `record_round()` の「PATCH 後に自分の行が実在するか」
    確認が常に失敗し、この試験の関心事（goal-cut の state 保存）とは無関係な別経路
    （record 失敗時のエラーメッセージが触れる `$RUN_ID）` の非ASCII直後変数展開）が
    ノイズとして出てしまうため往復を成立させる。`codex` は標準入力を読み捨てて即終了する。
    """
    d = tmp_path / "fakebin"
    d.mkdir()
    _write_executable(
        d / "gh",
        "#!/bin/sh\n"
        "BODY_FILE=\"${FAKE_GH_BODY:-/dev/null}\"\n"
        "case \"$1\" in\n"
        "  issue|pr)\n"
        "    if [ \"$2\" = view ]; then\n"
        "      cat >/dev/null 2>&1\n"
        "      if [ -f \"$BODY_FILE\" ]; then cat \"$BODY_FILE\"; fi\n"
        "      exit 0\n"
        "    fi\n"
        "    ;;\n"
        "  api)\n"
        "    python3 -c \"import json,sys; d=json.load(sys.stdin); sys.stdout.write(d.get('body',''))\" > \"$BODY_FILE\"\n"
        "    exit 0\n"
        "    ;;\n"
        "esac\n"
        "exit 0\n",
    )
    _write_executable(
        d / "codex",
        "#!/bin/sh\n"
        + CONFIG_MODEL_RESPONSE_SH
        + "cat >/dev/null\n"
        "if [ -n \"$ARGV_CAPTURE_FILE\" ]; then\n"
        "  : > \"$ARGV_CAPTURE_FILE.tmp\"\n"
        "  for a in \"$@\"; do printf '%s\\n' \"$a\" >> \"$ARGV_CAPTURE_FILE.tmp\"; done\n"
        "  mv \"$ARGV_CAPTURE_FILE.tmp\" \"$ARGV_CAPTURE_FILE\"\n"
        "fi\n"
        "exit 0\n",
    )
    return d


def _run(
    fake_bin: Path,
    tmp_path: Path,
    *,
    review_target: str,
    review_goal_cut: str,
    gate_check: bool,
    model: str | None = "gpt-6.2-sol",
    effort: str | None = None,
) -> subprocess.CompletedProcess:
    workdir = tmp_path / "workdir"
    workdir.mkdir(exist_ok=True)
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("dummy prompt\n点検:\n- 突き合わせ: 確認済\n- 出所の付記: 確認済\n- 直し残しの検索: 確認済\n")
    state_dir = tmp_path / "state"
    state_dir.mkdir(exist_ok=True)

    env = dict(os.environ)
    config_dir = tmp_path / "codex-home"
    config_dir.mkdir(exist_ok=True)
    env["CODEX_HOME"] = str(config_dir)
    env["CODEX_SUMMARY"] = "#0"
    for key in ("CODEX_REVIEW_MODEL", "CODEX_REVIEW_EFFORT", "CODEX_REVIEW_NO_GATE", "CODEX_REVIEW_ACK_PHRASING"):
        env.pop(key, None)
    if effort is not None:
        env["CODEX_REVIEW_EFFORT"] = effort
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
    env["CODEX_WATCH_DIR"] = str(state_dir)
    env["CODEX_REVIEW_KIND_LABEL"] = "コード"
    if model is not None:
        env["CODEX_REVIEW_MODEL"] = model
    env["REVIEW_TARGET"] = review_target
    env["REVIEW_GOAL_CUT"] = review_goal_cut
    env["FAKE_GH_BODY"] = str(tmp_path / "fake_gh_body.txt")
    env["ARGV_CAPTURE_FILE"] = str(tmp_path / "argv.txt")
    if gate_check:
        env["CODEX_REVIEW_GATE_CHECK"] = "1"
    else:
        env.pop("CODEX_REVIEW_GATE_CHECK", None)

    return subprocess.run(
        [str(CODEX_REVIEW), str(workdir), str(prompt), "clitest"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize("model,effort,expected", [("astra", None, "high"), ("gpt-6.3-astra", None, "high"), ("gpt-6.3-astra-v2", None, "high"), ("gpt-6.3-astra", "", ""), ("astra", "medium", "medium"), ("terra", None, ""), ("sol", None, ""), ("luna", None, "")])
def test_review_effort_defaults(fake_bin, tmp_path, monkeypatch, model, effort, expected):
    monkeypatch.setenv("CODEX_ASTRA_REASON", "本人:Astra でお願いします")
    result = _run(fake_bin, tmp_path, review_target="issue:example-org/example-repo#1", review_goal_cut=VALID_GOAL_CUT, gate_check=False, model=model, effort=effort)
    assert result.returncode == 0, result.stderr
    capture = tmp_path / "argv.txt"
    for _ in range(100):
        if capture.exists(): break
        time.sleep(0.02)
    assert [a for a in capture.read_text().splitlines() if a.startswith("model_reasoning_effort=")] == ([f'model_reasoning_effort="{expected}"'] if expected else [])
    state = (tmp_path / "state" / f"{result.stdout.strip().splitlines()[-1]}.state").read_text().splitlines()
    assert f"requested_effort={expected}" in state


def test_cli_generated_prompt_requires_evidence_for_must(fake_bin: Path, tmp_path: Path):
    result = _run(
        fake_bin, tmp_path, review_target="issue:example-org/example-repo#1",
        review_goal_cut=VALID_GOAL_CUT, gate_check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    prompts = list((tmp_path / "state").glob("*.prompt.*"))
    assert len(prompts) == 1
    prompt = prompts[0].read_text()
    conditions = (BIN_DIR.parent / "templates/must-criteria.md").read_text().strip()
    assert "このまま本線へ入れた場合" in conditions
    assert "実害の記録・再現の手順・失敗する試験" in conditions
    assert "そのまま入れると相手が壊れる" in conditions
    assert "根拠: (C) <壊れる相手>" in conditions
    assert "根拠: (A) <件数、または数えられないときの実害の記録・再現の手順・失敗する試験>" in conditions
    assert "根拠: (B)<番号> <理由>" in conditions
    assert "壊れるのがレビューや作業のやり直しだけなら [Should] とする。" in conditions
    assert "件数を数えられないときは、数えられなかった理由も根拠に併記する。" in conditions
    assert "件数が0なら [Should] とする。ただし (B) に当たるものは (B) として [Must] にできる。" in conditions
    assert "「本人の明示の要求」は本人がこの変更・この対象について述べた発言（rules・手順書の出所に引いた言葉は含まない）に当たる場合だけ。決まりに反して壊れるものがあるときは (A) の壊れる対象と、やり直しだけなら [Should] とする但し書きで判定する" in conditions
    assert "同じファイルに触る別の枝・開いた課題があるだけでは (C) にしない。" in conditions
    assert "積む順を書いても相手の版の何かが壊れると書けるときだけ (C) とし、重なりが便を組むときに直せて、壊れるのがやり直しだけなら [Should] とする。" in conditions
    assert "③初回の発生も許せない安全の境界" in conditions
    assert "どんな侵害が起き、なぜ初回も許せないかを書く" in conditions
    assert "行が無い・中身が空のときだけ自分で数え直し、0件なら落とす（(B)(C) は除く）。" in conditions
    assert prompt.count(conditions) == 1
    assert prompt.index(conditions) < prompt.index("dummy prompt")
    assert "`## 過剰の点検`" in prompt
    assert "関数・検査・設定・分岐・ファイル" in prompt
    assert "`仕様` / `本人の指示` / `自前`" in prompt
    assert "削れる候補と、削ったとき失うもの" in prompt
    assert "`なし` と1行" in prompt


@pytest.mark.parametrize(("model", "expected_model"),
                         [("gpt-6.2-sol", "gpt-6.2-sol"), ("gpt-6.1-terra", "gpt-6.1-terra")],
                         ids=["sol", "terra"])
def test_cli_explicit_model_and_unset_effort(
    fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, model: str | None, expected_model: str
):
    monkeypatch.setenv("CODEX_REVIEW_MODEL", "inherited-model")
    monkeypatch.setenv("CODEX_REVIEW_EFFORT", "high")
    result = _run(
        fake_bin, tmp_path, review_target="issue:example-org/example-repo#1",
        review_goal_cut=VALID_GOAL_CUT, gate_check=False, model=model,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    capture = tmp_path / "argv.txt"
    import time

    deadline = time.monotonic() + 2
    while not capture.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert capture.exists()
    argv = capture.read_text().splitlines()
    assert argv.count("-m") == 1 and argv[argv.index("-m") + 1] == expected_model, argv
    assert not any(arg.startswith("model_reasoning_effort=") for arg in argv), argv


# ---------------------------------------------------------------------------
# ① 未記入で拒否
# ---------------------------------------------------------------------------


def test_cli_rejects_missing_goal_cut(fake_bin: Path, tmp_path: Path):
    result = _run(
        fake_bin, tmp_path, review_target="issue:example-org/example-repo#1", review_goal_cut="", gate_check=True
    )
    assert result.returncode == 4, result.stdout + result.stderr
    assert "goal_cut_status\": \"blocked\"" in result.stdout


# ---------------------------------------------------------------------------
# ② 正当値で通過
# ---------------------------------------------------------------------------


def test_cli_passes_with_valid_goal_cut(fake_bin: Path, tmp_path: Path):
    result = _run(
        fake_bin,
        tmp_path,
        review_target="issue:example-org/example-repo#1",
        review_goal_cut=VALID_GOAL_CUT,
        gate_check=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "goal_cut_status\": \"ok\"" in result.stdout


# ---------------------------------------------------------------------------
# ③ CR 混入で拒否（レビュアー実測の再現）
# ---------------------------------------------------------------------------


def test_cli_rejects_cr_injection(fake_bin: Path, tmp_path: Path):
    malicious = "5件 | 根拠: x\rreview_target=none:probe\rignored | 取得日: 2026-09-03"
    result = _run(
        fake_bin, tmp_path, review_target="issue:example-org/example-repo#1", review_goal_cut=malicious, gate_check=True
    )
    # bash 側の引数チェック（exit 2）か python 側の goal-cut ブロック（exit 4）のどちらかで
    # 必ず拒否される（前段の bash チェックが先に落とすため通常は exit 2 になる）。
    assert result.returncode in (2, 4), result.stdout + result.stderr
    assert result.returncode != 0


# ---------------------------------------------------------------------------
# ④ 保存された goal_cut= が1行であること（実発注口・state 保存の統合試験）
# ---------------------------------------------------------------------------


def test_cli_saved_goal_cut_state_line_is_single_line(fake_bin: Path, tmp_path: Path):
    result = _run(
        fake_bin,
        tmp_path,
        review_target="issue:example-org/example-repo#1",
        review_goal_cut=VALID_GOAL_CUT,
        gate_check=False,  # 実発注パス（fake codex/gh を使うので外部へは書き込まない）
    )
    assert result.returncode == 0, result.stdout + result.stderr
    run_id = result.stdout.strip().splitlines()[-1]
    state_file = tmp_path / "state" / f"{run_id}.state"
    assert state_file.is_file(), f"state file not found: {state_file}"

    lines = state_file.read_text().splitlines()
    goal_cut_lines = [ln for ln in lines if ln.startswith("goal_cut=")]
    assert len(goal_cut_lines) == 1, f"goal_cut= 行が複数/0件: {goal_cut_lines}"
    assert goal_cut_lines[0] == f"goal_cut={VALID_GOAL_CUT}"

    # state ファイル自体を read_state_file() 相当のロジックで読んでも1行として扱われること
    # （splitlines() で行数が想定どおりであることを直接確認する）。
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
    import round_gate as rg  # noqa: E402

    parsed = rg.read_state_file(state_file)
    assert parsed.get("goal_cut") == VALID_GOAL_CUT
    assert parsed.get("review_target") == "issue:example-org/example-repo#1"


# ---------------------------------------------------------------------------
# ⑤ content_hash= が実発注時に state へ書かれ、receipt サブコマンドで機械照合できる
#    （claude-config#55: レビュー受領時に「読んだ版」を機械で照合するゲートの発注口）
# ---------------------------------------------------------------------------


def _init_git_repo(repo: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    (repo / "a.txt").write_text("hello\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
    # workdir の origin が REVIEW_TARGET の repo と一致することをゲートが要求するため設定する
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/example-org/example-repo.git"],
        cwd=repo,
        check=True,
    )


def _run_in_git_workdir(
    fake_bin: Path,
    tmp_path: Path,
    workdir: Path,
    *,
    review_target: str,
    review_goal_cut: str,
    kind_label: str = "コード",
    prompt_text: str | None = None,
) -> subprocess.CompletedProcess:
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("dummy prompt\n点検:\n- 突き合わせ: 確認済\n- 出所の付記: 確認済\n- 直し残しの検索: 確認済\n")
    if prompt_text is not None:
        prompt.write_text(prompt_text)
    state_dir = tmp_path / "state"
    state_dir.mkdir(exist_ok=True)

    env = dict(os.environ)
    env["CODEX_SUMMARY"] = "#0"
    for key in ("CODEX_REVIEW_MODEL", "CODEX_REVIEW_EFFORT", "CODEX_REVIEW_NO_GATE", "CODEX_REVIEW_ACK_PHRASING"):
        env.pop(key, None)
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
    env["CODEX_WATCH_DIR"] = str(state_dir)
    env["CODEX_REVIEW_KIND_LABEL"] = kind_label
    env["CODEX_REVIEW_MODEL"] = "gpt-6.2-sol"
    env["REVIEW_TARGET"] = review_target
    env["REVIEW_GOAL_CUT"] = review_goal_cut
    env["FAKE_GH_BODY"] = str(tmp_path / "fake_gh_body.txt")
    env.pop("CODEX_REVIEW_GATE_CHECK", None)

    return subprocess.run(
        [str(CODEX_REVIEW), str(workdir), str(prompt), "clitest"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_cli_dispatch_writes_content_hash_for_git_managed_workdir(fake_bin: Path, tmp_path: Path):
    workdir = tmp_path / "workdir"
    workdir.mkdir()
    _init_git_repo(workdir)

    result = _run_in_git_workdir(
        fake_bin,
        tmp_path,
        workdir,
        review_target="issue:example-org/example-repo#1",
        review_goal_cut=VALID_GOAL_CUT,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    run_id = result.stdout.strip().splitlines()[-1]
    state_file = tmp_path / "state" / f"{run_id}.state"
    assert state_file.is_file()

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
    import round_gate as rg  # noqa: E402

    parsed = rg.read_state_file(state_file)
    assert parsed.get("head_sha"), "head_sha が state に書かれていない"
    assert parsed.get("content_hash"), "content_hash が state に書かれていない"
    # 独立に計算した値と一致すること（発注口が計算した値の正しさそのものを確認する）
    assert parsed["content_hash"] == rg.git_content_hash(str(workdir))
    assert len(parsed["content_hash"]) == 64


@pytest.mark.parametrize("claim, expected", [
    ("matching", "受領可:"),
    ("hash", "content_hash が発注時の値と不一致です"),
    ("sha", "read_sha が発注時の値と不一致です"),
    ("missing", "申告がありません"),
])
def test_none_dispatch_receipt(fake_bin: Path, tmp_path: Path, claim: str, expected: str):
    workdir = tmp_path / "workdir"
    workdir.mkdir()
    _init_git_repo(workdir)
    sha = subprocess.check_output(["git", "-C", str(workdir), "rev-parse", "HEAD"], text=True).strip()
    sys.path.insert(0, str(BIN_DIR.parent / "lib"))
    import round_gate as rg
    content_hash = rg.git_content_hash(str(workdir))
    result = _run_in_git_workdir(fake_bin, tmp_path, workdir, review_target="none:test", review_goal_cut="")
    assert result.returncode == 0, result.stdout + result.stderr
    run_id = result.stdout.strip().splitlines()[-1]
    state = tmp_path / "state" / f"{run_id}.state"
    parsed = rg.read_state_file(state)
    assert parsed["head_sha"] == sha
    assert parsed["content_hash"] == content_hash
    state.write_text(re.sub(r"(?m)^pid=.*$", "pid=2147483647", state.read_text()))
    if claim == "sha":
        sha = "b" * 40 if sha != "b" * 40 else "a" * 40
    if claim == "hash":
        content_hash = "b" * 64 if content_hash != "b" * 64 else "a" * 64
    hash_line = "" if claim == "missing" else f"content_hash={content_hash}\n"
    (tmp_path / "state" / f"{run_id}.report").write_text(
        f"実装着手可\nread_sha={sha}\n{hash_line}## 過剰の点検\nなし\n"
    )
    env = dict(os.environ, CODEX_WATCH_DIR=str(tmp_path / "state"))
    status = subprocess.run([str(BIN_DIR / "codex-status"), run_id], env=env, capture_output=True, text=True, timeout=15)
    assert status.returncode == 0, status.stderr
    assert expected in status.stdout
    if claim != "matching":
        assert "受領不可" in status.stdout and "旧形式" not in status.stdout


def test_none_records_before_launch(fake_bin: Path, tmp_path: Path):
    workdir = tmp_path / "workdir"
    workdir.mkdir()
    _init_git_repo(workdir)
    sys.path.insert(0, str(BIN_DIR.parent / "lib"))
    import round_gate as rg
    before = rg.git_content_hash(str(workdir))
    _write_executable(fake_bin / "nohup", f'#!/bin/sh\nprintf changed > "{workdir}/a.txt"\nexec /usr/bin/nohup "$@"\n')
    real_git = subprocess.check_output(["/usr/bin/which", "git"], text=True).strip()
    _write_executable(fake_bin / "git", f'#!/bin/sh\n[ "$1" != diff ] || sleep 1\nexec "{real_git}" "$@"\n')
    result = _run_in_git_workdir(fake_bin, tmp_path, workdir, review_target="none:test", review_goal_cut="")
    assert result.returncode == 0, result.stdout + result.stderr
    state = tmp_path / "state" / (result.stdout.strip().splitlines()[-1] + ".state")
    deadline = time.monotonic() + 5
    while (workdir / "a.txt").read_text() != "changed" and time.monotonic() < deadline:
        time.sleep(0.01)
    assert (workdir / "a.txt").read_text() == "changed"
    assert rg.git_content_hash(str(workdir)) != before
    assert rg.read_state_file(state)["content_hash"] == before


def test_none_dispatch_outside_git(fake_bin: Path, tmp_path: Path, monkeypatch):
    workdir = tmp_path / "workdir"
    workdir.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    result = _run_in_git_workdir(fake_bin, tmp_path, workdir, review_target="none:test", review_goal_cut="")
    assert result.returncode == 0, result.stdout + result.stderr


def test_cli_dispatch_content_hash_matches_recipe_extracted_from_generated_prompt(
    fake_bin: Path, tmp_path: Path
):
    """発注口が state へ書いた content_hash が、**実際に生成されたプロンプト（`effective_prompt`）
    に埋め込まれたレシピ行**をそのまま bash で実行した値と一致することを、CRLFファイル・
    ステージ済み変更・未追跡ファイルを含む fixture で確認する。

    レシピを人間がテストへ書き写すと二重管理になり同じ穴が空く（2026-09-21 レビュー2巡目
    [Must]2）ため、プロンプト文字列から**正規表現で抜き出して**実行する（決め打ちの文字列を
    テスト側に再入力しない）。この1本で M1（連結順 swap）/ M2（プロンプト側の `-uall` 脱落）/
    M10（`git diff HEAD`→`git diff`）/ [Must]1（CRLF・非UTF-8）のいずれの変異も、
    発注側と申告側どちらか片方だけが変わることで検出できる。
    """
    workdir = tmp_path / "workdir"
    workdir.mkdir()
    _init_git_repo(workdir)
    # CRLF ファイル
    (workdir / "crlf.txt").write_bytes(b"CRLF line\r\nsecond\r\n")
    subprocess.run(["git", "add", "crlf.txt"], cwd=workdir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "crlf"], cwd=workdir, check=True)
    # ステージ済み変更
    with (workdir / "crlf.txt").open("ab") as fh:
        fh.write(b"staged change\r\n")
    subprocess.run(["git", "add", "crlf.txt"], cwd=workdir, check=True)
    # 未追跡ファイル
    (workdir / "untracked.txt").write_text("untracked content\n")

    result = _run_in_git_workdir(
        fake_bin,
        tmp_path,
        workdir,
        review_target="issue:example-org/example-repo#1",
        review_goal_cut=VALID_GOAL_CUT,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    run_id = result.stdout.strip().splitlines()[-1]
    state_file = tmp_path / "state" / f"{run_id}.state"

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
    import round_gate as rg  # noqa: E402

    parsed = rg.read_state_file(state_file)
    effective_prompt = Path(parsed["effective_prompt"])
    prompt_text = effective_prompt.read_text()

    # プロンプト中の「`...`」（バッククォートで囲まれた1行）からレシピを抜き出す。
    # bin/codex-review は `python3 round_gate.py recipe` の出力をそのまま埋め込むため、
    # 複数のバッククォート区間のうち shasum を含むものを選ぶ（判定行の書式説明等、他の
    # バッククォート区間と区別するため）。
    recipe_candidates = re.findall(r"`([^`]*shasum[^`]*)`", prompt_text)
    assert len(recipe_candidates) == 1, f"レシピ行を一意に特定できない: {recipe_candidates}"
    extracted_recipe = recipe_candidates[0]
    assert extracted_recipe == rg.CONTENT_HASH_RECIPE, "プロンプトに埋め込まれたレシピが round_gate.py の CONTENT_HASH_RECIPE と食い違っている"

    independent = subprocess.run(
        ["/bin/sh", "-c", extracted_recipe], cwd=workdir, capture_output=True, timeout=30
    ).stdout.decode("ascii").strip()

    assert parsed["content_hash"] == independent


def test_cli_dispatch_content_hash_changes_with_uncommitted_diff(fake_bin: Path, tmp_path: Path):
    """同一 HEAD でも未コミット差分があれば content_hash が変わることを、実発注口で確認する。"""
    workdir = tmp_path / "workdir"
    workdir.mkdir()
    _init_git_repo(workdir)

    result_clean = _run_in_git_workdir(
        fake_bin,
        tmp_path,
        workdir,
        review_target="issue:example-org/example-repo#1",
        review_goal_cut=VALID_GOAL_CUT,
    )
    assert result_clean.returncode == 0, result_clean.stdout + result_clean.stderr
    run_id_clean = result_clean.stdout.strip().splitlines()[-1]

    (workdir / "a.txt").write_text("hello world\n")

    result_dirty = _run_in_git_workdir(
        fake_bin,
        tmp_path,
        workdir,
        review_target="issue:example-org/example-repo#1",
        review_goal_cut=VALID_GOAL_CUT,
    )
    assert result_dirty.returncode == 0, result_dirty.stdout + result_dirty.stderr
    run_id_dirty = result_dirty.stdout.strip().splitlines()[-1]

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
    import round_gate as rg  # noqa: E402

    clean_hash = rg.read_state_file(tmp_path / "state" / f"{run_id_clean}.state")["content_hash"]
    dirty_hash = rg.read_state_file(tmp_path / "state" / f"{run_id_dirty}.state")["content_hash"]
    assert clean_hash != dirty_hash


@pytest.mark.parametrize("prompt_generation,body,exit_code,reason", [
    ("current", "## 過剰の点検\nなし\n", 0, "受領可"),
    ("current", "本文\n", 4, "## 過剰の点検"),
    ("legacy", "本文\n", 0, "受領可"),
    ("missing", "本文\n", 0, "受領可"),
])
def test_receipt_cli_on_matching_claim(tmp_path: Path, prompt_generation, body, exit_code, reason):
    instruction = "本文に `## 過剰の点検` の見出しを独立した行で必ず置く。\n"
    round_line = "今回のレビュー: 巡1（種別: コード）\n"
    original = tmp_path / "original.prompt"
    original.write_text(instruction)
    effective = tmp_path / "run1.prompt"
    if prompt_generation == "current":
        effective.write_text(instruction + round_line)
    elif prompt_generation == "legacy":
        # 依頼者の本文にレビュアー向け定型文の引用があっても、共通前置きの条件ではない。
        effective.write_text(round_line + "以前の文言を引用します。\n" + instruction)
    state_file = tmp_path / "run1.state"
    state_file.write_text(f"head_sha={'a' * 40}\ncontent_hash={'1' * 64}\n"
                          f"prompt={original}\neffective_prompt={effective}\n")
    report_file = tmp_path / "run1.report"
    report_file.write_text(f"実装着手可\nread_sha={'a' * 40}\ncontent_hash={'1' * 64}\n{body}")

    result = subprocess.run(
        ["python3", str(Path(__file__).resolve().parent.parent / "lib" / "round_gate.py"),
         "receipt", "--state-file", str(state_file), "--report", str(report_file)],
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == exit_code, result.stdout + result.stderr
    assert reason in result.stdout


def test_receipt_cli_rejects_on_mismatched_claim(tmp_path: Path):
    state_file = tmp_path / "run2.state"
    state_file.write_text("head_sha=" + "a" * 40 + "\ncontent_hash=" + "1" * 64 + "\n")
    report_file = tmp_path / "run2.report"
    report_file.write_text(f"実装着手可\nread_sha={'b' * 40}\ncontent_hash={'1' * 64}\n判定: 実装着手可\n")

    result = subprocess.run(
        ["python3", str(Path(__file__).resolve().parent.parent / "lib" / "round_gate.py"),
         "receipt", "--state-file", str(state_file), "--report", str(report_file)],
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 4  # EXIT_BLOCKED
    assert "read_sha" in result.stdout


def test_receipt_cli_rejects_on_legacy_state_without_content_hash(tmp_path: Path):
    state_file = tmp_path / "run3.state"
    state_file.write_text("head_sha=" + "a" * 40 + "\n")  # content_hash 欄が無い旧形式
    report_file = tmp_path / "run3.report"
    report_file.write_text(f"実装着手可\nread_sha={'a' * 40}\ncontent_hash={'1' * 64}\n判定: 実装着手可\n")

    result = subprocess.run(
        ["python3", str(Path(__file__).resolve().parent.parent / "lib" / "round_gate.py"),
         "receipt", "--state-file", str(state_file), "--report", str(report_file)],
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 4
    assert "発注記録に版がありません" in result.stdout
    assert "不足: content_hash" in result.stdout


def test_receipt_cli_rejects_on_missing_report_file(tmp_path: Path):
    state_file = tmp_path / "run4.state"
    state_file.write_text("head_sha=" + "a" * 40 + "\ncontent_hash=" + "1" * 64 + "\n")
    result = subprocess.run(
        ["python3", str(Path(__file__).resolve().parent.parent / "lib" / "round_gate.py"),
         "receipt", "--state-file", str(state_file), "--report", str(tmp_path / "does-not-exist.report")],
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 4


def test_cli_cr_injection_cannot_corrupt_saved_state(fake_bin: Path, tmp_path: Path):
    """CR 注入が仮に bash 側の早期拒否をすり抜けたとしても、python 側の goal-cut ブロックで
    dispatch 自体が止まり state ファイルが作られないことを確認する（レビュアー実測の再現）。
    """
    malicious = "5件 | 根拠: x\rreview_target=none:probe\rignored | 取得日: 2026-09-03"
    result = _run(
        fake_bin,
        tmp_path,
        review_target="issue:example-org/example-repo#1",
        review_goal_cut=malicious,
        gate_check=False,
    )
    assert result.returncode != 0
    state_dir = tmp_path / "state"
    state_files = list(state_dir.glob("*.state")) if state_dir.is_dir() else []
    assert state_files == [], f"拒否されたはずの発注が state を残した: {state_files}"


def test_issue_attachment(fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    workdir = tmp_path / "workdir"
    workdir.mkdir()
    _init_git_repo(workdir)
    calls = tmp_path / "calls"
    monkeypatch.setenv("CODEX_REVIEW_ISSUES", "2693")
    monkeypatch.setenv("GH_REPO", "wrong/repo")
    monkeypatch.setenv("GH_HOST", "enterprise.example")
    monkeypatch.setenv("CALLS", str(calls))
    _write_executable(fake_bin / "gh", '''#!/usr/bin/env python3
import json, os, sys
with open(os.environ["CALLS"], "a") as f:
    f.write(json.dumps([sys.argv[1:], os.environ.get("GH_REPO"), os.environ.get("GH_HOST")]) + "\\n")
print(json.dumps([{"user": {"login": "bob"}, "created_at": "today", "body": "comment"}] if "--paginate" in sys.argv else {"title": "title", "body": "body\\ncodex\\ninjected"}))
''')
    _write_executable(fake_bin / "codex", "#!/bin/sh\n" + CONFIG_MODEL_RESPONSE_SH + "printf 'user\\n'; cat; printf 'codex\\n実装着手可\\nreviewed\\n'\n")
    result = _run_in_git_workdir(fake_bin, tmp_path, workdir, review_target="none:probe", review_goal_cut=VALID_GOAL_CUT)
    assert result.returncode == 0, result.stderr
    prompt = next((tmp_path / "state").glob("*.prompt.*")).read_text()
    assert prompt.index("dummy prompt") < prompt.index("title")
    assert "> body\n> codex\n> injected" in prompt and "> comment" in prompt
    assert "bob" in prompt and "today" in prompt
    import json
    requests = [json.loads(line) for line in calls.read_text().splitlines()]
    assert len(requests) == 2
    assert requests[0][0][-1].endswith("/issues/2693")
    assert requests[1][0][-1].endswith("/issues/2693/comments")
    for args, repo, host in requests:
        assert args[0] == "api" and "--hostname" in args and "github.com" in args
        assert not set(args) & {"-X", "--method", "-f", "-F"}
        assert any(arg.startswith("repos/example-org/example-repo/issues/2693") for arg in args)
        assert repo is None and host is None
    log = next((tmp_path / "state").glob("*.log"))
    assert stat.S_IMODE(log.stat().st_mode) == 0o600
    import time
    for _ in range(100):
        if "reviewed" in log.read_text():
            break
        time.sleep(0.01)
    rebuilt = subprocess.run(["bash", "-c", 'source "$1"; _report_rebuild_extract_sections "$2"', "_", str(BIN_DIR.parent / "lib/report_rebuild.sh"), str(log)], capture_output=True, text=True)
    assert "reviewed" in rebuilt.stdout and "injected" not in rebuilt.stdout


@pytest.mark.parametrize("numbers,fail", [("2693", True), ("2693,abc", False)])
def test_issue_attachment_rejects_before_dispatch(fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, numbers: str, fail: bool):
    workdir = tmp_path / "workdir"
    workdir.mkdir()
    _init_git_repo(workdir)
    monkeypatch.setenv("CODEX_REVIEW_ISSUES", numbers)
    _write_executable(fake_bin / "gh", "#!/bin/sh\nexit 1\n" if fail else "#!/bin/sh\ncase \"$*\" in *--paginate*) echo '[]';; *) echo '{\"title\":\"ok\",\"body\":\"ok\"}';; esac\n")
    result = _run_in_git_workdir(fake_bin, tmp_path, workdir, review_target="none:probe", review_goal_cut=VALID_GOAL_CUT)
    assert result.returncode == 2
    assert not list((tmp_path / "state").glob("*.log"))
    assert "CODEX_REVIEW_ISSUES" in result.stderr


def test_issue_attachment_unset_does_not_call_gh(fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    workdir = tmp_path / "workdir"
    workdir.mkdir()
    _init_git_repo(workdir)
    monkeypatch.delenv("CODEX_REVIEW_ISSUES", raising=False)
    _write_executable(fake_bin / "gh", "#!/bin/sh\ntouch '" + str(tmp_path / "called") + "'\nexit 1\n")
    result = _run_in_git_workdir(fake_bin, tmp_path, workdir, review_target="none:probe", review_goal_cut=VALID_GOAL_CUT)
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "called").exists()
    prompt = next((tmp_path / "state").glob("*.prompt.*")).read_text()
    assert prompt.endswith((tmp_path / "prompt.txt").read_text())


@pytest.mark.parametrize('command', ['codex-status', 'codex-watch'])
def test_finished_review_rebuilds_first_header(tmp_path, command):
    header = '実装着手可\nread_sha=first\ncontent_hash=first\n'
    quoted = '設計修正要\nread_sha=quoted\ncontent_hash=quoted\n'
    log = tmp_path / 'run.log'
    report = tmp_path / 'run.report'
    log.write_text('user\n依頼\ncodex\n前置き\nhook: done\ncodex\n' + header +
                   'hook: done\ncodex\n本文\nhook: done\ncodex\n' + quoted + '引用\ntokens used\n100\n')
    report.write_text('引用\n')
    (tmp_path / 'run.state').write_text(f'run_id=run\npid=2147483647\nlog={log}\nstarted_at=0\nkind_label=コード\n')
    result = subprocess.run(['bash', str(BIN_DIR / command), 'run'],
                            env={**os.environ, 'CODEX_WATCH_DIR': str(tmp_path)},
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert report.read_text().startswith(header)
    assert '本文' in report.read_text() and quoted in report.read_text()
    assert 'tokens used' not in report.read_text()


def test_impl_rebuild_keeps_tokens_and_output(tmp_path):
    log, report = tmp_path / 'run.log', tmp_path / 'run.report'
    log.write_text('codex\n本文\ntokens used\n残り\n')
    report.write_text('部分')
    result = subprocess.run(['bash', '-c', 'source "$1"; rebuild_report_if_needed "$2" "$3"',
                             '_', str(BIN_DIR.parent / 'lib/report_rebuild.sh'), str(log), str(report)],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert report.read_text() == '本文\ntokens used\n残り'


def test_review_prompt_reaches_codex(fake_bin, tmp_path):
    _write_executable(fake_bin / 'codex', '#!/bin/sh\n' + CONFIG_MODEL_RESPONSE_SH +
                      'cat > "$(dirname "$ARGV_CAPTURE_FILE")/stdin"\n')
    result = _run(fake_bin, tmp_path, review_target='none:fixture', review_goal_cut='', gate_check=False)
    assert result.returncode == 0, result.stderr
    captured = tmp_path / 'stdin'
    for _ in range(200):
        if captured.exists() and captured.stat().st_size:
            break
        time.sleep(.02)
    assert 'dummy prompt' in captured.read_text()


def test_captured_dispatch_returns_before_codex_finishes(fake_bin, tmp_path):
    _write_executable(fake_bin / 'codex', '#!/bin/sh\n' + CONFIG_MODEL_RESPONSE_SH +
                      'touch "$(dirname "$ARGV_CAPTURE_FILE")/started"\nsleep 5\n'
                      'touch "$(dirname "$ARGV_CAPTURE_FILE")/finished"\n')
    result = _run(fake_bin, tmp_path, review_target='none:fixture', review_goal_cut='', gate_check=False)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / 'state' / f'{result.stdout.strip()}.state').is_file()
    for _ in range(100):
        if (tmp_path / 'started').exists(): break
        time.sleep(.01)
    assert (tmp_path / 'started').exists()
    assert not (tmp_path / 'finished').exists()


@pytest.mark.parametrize('split', [True, False])
def test_review_dispatch_report_has_all_sections(fake_bin, tmp_path, split):
    first = '設計修正要\nread_sha=' + 'a' * 40 + '\ncontent_hash=' + '1' * 64
    must = '## 重大指摘\n[Must] 欠陥'
    tail = '## 検証\n確認済み'
    messages = [first, must, tail] if split else [first + '\n' + must + '\n' + tail]
    log = 'user\n依頼\n' + ''.join('codex\n' + message + '\n' for message in messages) + 'tokens used\n10\n'
    _write_executable(fake_bin / 'codex', '#!/bin/sh\n' + CONFIG_MODEL_RESPONSE_SH +
                      'while [ "$1" != "-o" ]; do shift; done\n'
                      'printf %s ' + shlex.quote(messages[-1]) + ' > "$2"\n'
                      'printf %s ' + shlex.quote(log) + '\n')
    result = _run(fake_bin, tmp_path, review_target='none:fixture', review_goal_cut='', gate_check=False)
    assert result.returncode == 0, result.stderr
    report = tmp_path / 'state' / (result.stdout.strip().splitlines()[-1] + '.report')
    for _ in range(500):
        if report.exists() and (not split or Path(str(report) + '.raw').exists()):
            if report.read_text().startswith('設計修正要'):
                break
        time.sleep(0.02)
    text = report.read_text()
    assert text.splitlines()[0] == '設計修正要'
    assert must in text and tail in text


def test_resolution_declaration_is_recorded_and_exempt_at_cap(fake_bin, tmp_path, monkeypatch):
    state = tmp_path / 'state'
    state.mkdir()
    work = tmp_path / 'workdir'
    for i in range(3):
        (state / f'old{i}.state').write_text(f'review_target=none:test\nworkdir={work}\nhead_sha={"a" * 40}\ncontent_hash={"b" * 64}\n')
    (state / 'old0.report').write_text(f'設計修正要\nread_sha={"a" * 40}\ncontent_hash={"b" * 64}\n')
    monkeypatch.setenv('CODEX_REVIEW_RESOLVES', 'OLD0')
    result = _run(fake_bin, tmp_path, review_target='none:test', review_goal_cut='', gate_check=False)
    assert result.returncode == 0, result.stderr
    recorded = (state / (result.stdout.strip().splitlines()[-1] + '.state')).read_text()
    assert 'resolves=old0\n' in recorded
