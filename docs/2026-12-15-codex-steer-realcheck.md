# 途中送信の実機確認

Codex の認証が済んだ発注側の Bash で、リポジトリ直下から以下を実行する。結果欄に `run=$(…)` の起動直後の案内が1回出ることも確認する。CLI の版と出力は最後に表示する一時ディレクトリに残る。

普段使っている初期化済みの `CODEX_HOME` を使う。追加スキルは指定せず、既定の許可一覧で絞り込みを確認する。同名のスキルが複数ある環境で追加指定すると、自動確認を起動する前に判定が止まる。

```bash
(
  set -euo pipefail
  export PATH="$PWD/bin:$PATH"
  check_dir=$(mktemp -d /tmp/codex-steer-real.XXXXXX)
  echo "確認ファイル $check_dir"
  export CODEX_WATCH_DIR="$check_dir/state"
  mkdir "$check_dir/work"
  codex --version | tee "$check_dir/version"
  cat > "$check_dir/prompt" <<'PROMPT'
直しの出所: なし
設計レビュー: 対象外（実機での試験）
いま起きている件数: 1件
見込み量: 1ファイル・1行
共通部品: 起動口
見込み: 5分

無害な通信試験。まず作業先で `touch ready; for n in $(seq 1 90); do test ! -e release || exit 0; sleep 1; done; exit 1` を1回実行し、終了まで待つ。待機中に追記された指示を読み、その回答を最初の待機後メッセージに書く。報告1行目は「完了」。他の作業は不要。
PROMPT
  run=$(CODEX_IMPL_TRANSPORT=app-server CODEX_IMPL_MODEL=luna CODEX_SUMMARY='#0 途中送信の実機確認' \
    CODEX_IMPL_NO_BROWSER=1 CODEX_IMPL_ALLOW_MAIN=1 CODEX_IMPL_ALLOW_MISSING_NODE_MODULES=1 \
    CODEX_SKILLS_FILTER=on CODEX_SKILLS_AUTOVERIFY=on CODEX_SKILLS_ALLOW= \
    codex-impl "$check_dir/work" "$check_dir/prompt")
  [[ "$run" =~ ^[0-9][a-zA-Z0-9_-]+$ ]]
  for n in $(seq 1 120); do
    [[ ! -f "$check_dir/work/ready" || ! -f "$CODEX_WATCH_DIR/$run.steer" ]] || break
    sleep 1
  done
  test -f "$check_dir/work/ready"
  cp "$CODEX_WATCH_DIR/$run.steer" "$check_dir/target.json"
  nonce=$(python3 -c 'import secrets; print(secrets.token_hex(12))')
  codex-watch send "$run" "この文字列を逆順にして最初の待機後メッセージに書いてください。文字列 $nonce" \
    | tee "$check_dir/send"
  grep -Fxq '受付済み（既読は未確認）' "$check_dir/send"
  touch "$check_dir/work/release"
  codex-watch "$run" 180 300 | tee "$check_dir/watch"
  test "$(grep -c '^途中で送る:' "$check_dir/watch")" = 1
  grep -q '^VERDICT:' "$check_dir/watch"
  grep -xEq 'launch_skills_filter=on(:autoverified)?' "$CODEX_WATCH_DIR/$run.state"
  codex-runlog "$run" > "$check_dir/runlog.jsonl"
  codex-tokens --days 1 > "$check_dir/tokens.tsv"
  PYTHONPATH="$PWD/lib" python3 - "$check_dir" "$run" "$nonce" <<'PY'
import hashlib, json, sys
from pathlib import Path
from codex_rollout import codex_sessions, find_rollout, log_header, records

folder, run, nonce = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
_, model, thread = log_header(folder / "state" / f"{run}.log")
_, target_thread, target_turn = json.loads((folder / "target.json").read_text())["target"]
assert thread == target_thread
rollout = find_rollout(codex_sessions(), thread)
active, steered = None, False
answers, commands = [], []
usage = None
for line, timestamp, payload in records(rollout, with_metadata=True):
    kind, item = payload.get("type"), payload.get("item") or {}
    if kind == "task_started":
        active = payload["turn_id"]
    if kind == "message":
        content = "\n".join(part.get("text", "") for part in payload.get("content", []))
        if payload["role"] == "user" and nonce in content:
            assert active == target_turn
            steered = True
        if payload["role"] == "assistant" and steered and active == target_turn:
            answers.append(content)
    if kind == "item_completed" and item.get("type") == "CommandExecution":
        commands.append([line, timestamp, item["cwd"], item["exit_code"], item["command"]])
    if kind == "token_count" and payload.get("info"):
        usage = payload["info"]["total_token_usage"]

def digest(rows):
    return len(rows), hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode()).hexdigest()

assert answers and nonce[::-1] in answers[0], "元の turn の次の agentMessage を確認"
report = (folder / "state" / f"{run}.report").read_text().rstrip("\n")
assert report.splitlines()[0] == "完了"
assert digest([[target_turn, answers[-1].rstrip("\n")]]) == digest([[target_turn, report]])
columns = ("line", "timestamp", "cwd", "exit_code", "command")
runlog = [json.loads(line) for line in (folder / "runlog.jsonl").read_text().splitlines()]
assert commands and digest(commands) == digest([[row[key] for key in columns] for row in runlog])
groups = [row.split("\t") for row in (folder / "tokens.tsv").read_text().splitlines() if "\timpl\t" in row]
assert usage and len(groups) == 1 and groups[0][1] == model and groups[0][5] == "1"
assert tuple(int(groups[0][i].split("/")[1]) for i in (9, 11)) == (usage["input_tokens"], usage["output_tokens"])
print("合格", thread, target_turn, "報告", digest([[target_turn, report]]), "実行記録", digest(commands))
PY
)
```

Bash の結果欄とスクリプトが両方合格したら、別コミットとして既定を切り替える。差分には既定の試験の期待値と、exec の引数や終了処理を調べる模擬試験の方式指定も含まれる。

```bash
git apply --check docs/2026-12-15-codex-steer-default.patch &&
git apply --index docs/2026-12-15-codex-steer-default.patch &&
git commit -m 'feat(steer): 途中送信できる方式を既定にする'
```
