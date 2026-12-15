#!/usr/bin/env bash
# codex-review / codex-impl / codex-status / codex-watch 共有ロジック（単一ソース）。
#
# 経緯:
# - 2026-09-08 codex レビュー巡1 [Must]1+2: 当初 ~/.codex/config.toml を自前 awk で
#   パースして実効値を推定していたが、TOML の字句規則（シングルクォート・`#` を含む値・
#   CRLF 等）を実装しておらず食い違いが構成された。config.toml 解析はやめ、codex 起動
#   ログのヘッダーから読む方式へ変更した。
# - 2026-09-08 codex レビュー巡2 [Must]1: 起動スクリプト側でヘッダー出力を待ってから
#   run id を返す設計は、待機中に中断すると codex プロセスだけが state 無しで残る。
#   起動時は待たず requested_* のみを即時に書き、以降は「読み手側」（codex-status /
#   codex-watch）が毎回ログから read 時に導出する方式へ変更した。
# - 2026-09-08 codex レビュー巡2 [Must]2: ヘッダー区間の特定が「任意の2本目の
#   `--------`」で打ち切っていたため、プロンプト本文中の偽ヘッダー風テキストを
#   誤検出することが構成された。`^OpenAI Codex v` 行の直後が `--------` である
#   場合に限りヘッダー区間へ入る方式へ厳密化した。
# - 2026-09-08 codex レビュー巡3（族2巡で打ち切り・ユーザー裁定「縮小してマージ」）:
#   文字列の形で「これは実ヘッダーだ」と同定する方式は、レビュー側で
#   `extract_codex_log_header tests/test_codex_model_effort.py`（ログでも codex の
#   出力でもない任意のテキストファイル）に値を返させることが実際に構成された
#   （＝文字列の形による同定は実効値の保証にならない。~/.claude/rules/
#   verify-checks-by-breaking.md・PJ no-denylist-checks.md と同型の限界）。
#   これ以上「もう一段厳密にする」パッチを重ねず、次の3点で機構を増やさずに縮小した:
#     ① **呼び出し側の表示から「実効値」という言い切りを外す**（codex-status /
#        codex-watch。「ログ先頭のヘッダー（参考・run 同一性は未検証）」と名乗る）
#     ② **先頭200行しか読まない**（巨大ログでの走査コストを打ち切る。1行目が
#        一致しなければ1行読んだだけで即 unresolved に抜ける）
#     ③ **1行目が `^OpenAI Codex v` で始まらないファイルは即 unresolved**
#        （state の `log=` が指すファイル以外を渡された場合の素通りを塞ぐ最小限の対策。
#        「run/session の同一性を証明する」までは踏み込まない＝別 issue 候補）

CODEX_FRUGAL_PREFACE='依頼や適用規則が読むよう求める文書は節の指定がなくても必要な指示を確認し、全文確認の指示には従い、それ以外は作業に必要な箇所を rg -n と sed -n で読み、試験・ログの長い出力は書けるなら一時ファイルに保存して失敗行と必要な前後だけを読み、書けなければ出力を絞って直接確認し、いずれも終了コードと失敗箇所を確認し、独立した短い確認はまとめて呼ぶ。'
CODEX_STANDARD_TIER='service_tier="default"'

restore_codex_standard_tier() {
  local config="${CODEX_HOME:-$HOME/.codex}/config.toml" backup
  if backup="$(python3 - "$config" 2>/dev/null <<'PY'
import os
from pathlib import Path
import re
import stat
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
import tomllib

path = Path(sys.argv[1]).resolve()
try:
    mode = path.stat().st_mode
except FileNotFoundError:
    sys.exit(0)
if not stat.S_ISREG(mode):
    sys.exit(1)
original = path.read_bytes()
if tomllib.loads(original.decode()).get("service_tier") not in ("fast", "priority"):
    sys.exit(0)

# Confirm the removed line was the root key, even if a multiline string looks like it.
pattern = rb'(?m)^[ \t]*service_tier[ \t]*=[ \t]*"(fast|priority)"[ \t]*(?:#[^\r\n]*)?(?:\r?\n|\Z)'
for match in re.finditer(pattern, original):
    updated = original[:match.start()] + original[match.end():]
    try:
        remaining = tomllib.loads(updated.decode())
    except tomllib.TOMLDecodeError:
        continue
    if "service_tier" not in remaining:
        break
else:
    sys.exit(1)
if not os.access(path, os.W_OK):
    sys.exit(1)

with TemporaryDirectory(prefix=".codex-config-", dir=path.parent) as directory:
    staged = Path(directory) / path.name
    staged.write_bytes(updated)
    staged.chmod(stat.S_IMODE(mode))
    with NamedTemporaryFile(prefix=path.name + ".bak.", dir=path.parent, delete=False) as backup:
        backup.write(original)
    if path.read_bytes() != original:
        sys.exit(1)
    staged.replace(path)
print(repr(backup.name))
PY
)"; then
    [[ -z "$backup" ]] || printf 'Codex の設定が速さ優先になっていたので普通に戻しました（控え: %s）\n' "$backup" >&2
  else
    printf '警告: Codex の設定を確認・復旧できません（%q）。通常速度を明示して続けます。\n' "$config" >&2
  fi
}

# Claude の PID と起動時刻で run を索引付けする。
codex_index_claude() {
  local pid=$$ command started epoch dir
  while pid="$(ps -o ppid= -p "$pid" 2>/dev/null | tr -d '[:space:]')" && [[ "$pid" =~ ^[0-9]+$ ]] && (( pid > 0 )); do
    command="$(ps -o comm= -p "$pid" 2>/dev/null)" || break
    command="${command#"${command%%[![:space:]]*}"}"
    command="${command%"${command##*[![:space:]]}"}"
    if [[ "${command##*/}" == claude ]]; then
      started="$(LC_ALL=C ps -o lstart= -p "$pid" 2>/dev/null)" || return 1
      epoch="$(LC_ALL=C python3 -c 'import datetime,sys; print(int(datetime.datetime.strptime(sys.argv[1].strip(), "%a %b %d %H:%M:%S %Y").timestamp()))' "$started")" || return 1
      dir="$STATE_DIR/by-claude/$pid-$epoch"
      mkdir -p "$dir" && : > "$dir/$RUN_ID" || return 1
      break
    fi
  done
}

check_workdir_disk_space() {
  local available output
  if output="$(LC_ALL=C df -Pk "$1" 2>/dev/null)"; then
    available="$(printf '%s\n' "$output" | awk 'NR == 2 {print $4}')"
  else
    available=""
  fi
  if [[ ! "$available" =~ ^[0-9]+$ ]]; then
    echo "警告: 空き容量を取得できません: $1" >&2
    return 0
  fi
  if (( 10#$available < 10485760 )); then
    echo "拒否: 空き容量が不足しています: ${available} KiB ($1)" >&2
    return 2
  fi
}

# 改行相当の文字を空白へ潰す（state は1行1キー形式のため、値に改行が混じると
# 偽の行を注入できる）。「\n\r\t の3文字だけを列挙する」実装は、Python の
# str.splitlines() が行境界とみなす別の文字（\v \f \x1c-\x1e \x85     等）を
# 見逃す（round_gate.py の is_single_line() が既に踏んだ問題と同型）。ロジックを
# 二重管理せず、同じ判定源（round_gate.is_single_line）を呼ぶ。
_codex_common_round_gate_py() {
  local here
  here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  printf '%s\n' "$here/lib/round_gate.py"
}

sanitize_single_line() {
  local v="$1"
  local gate_py gate_dir
  gate_py="$(_codex_common_round_gate_py)"
  gate_dir="$(dirname "$gate_py")"
  python3 -c "
import sys
sys.path.insert(0, sys.argv[1])
from round_gate import is_single_line
v = sys.argv[2]
print(v if is_single_line(v) else ' '.join(v.splitlines()))
" "$gate_dir" "$v"
}

# state 保存と起動判定で正規化を共有する。判定時も切り詰め前の番号全体を見て、
# 保存範囲で数字が途切れる一致を採用しない。異常は一致なし (1) と区別する。
_codex_summary_normalized() {
  local summary
  summary="$(sanitize_single_line "${CODEX_SUMMARY:-}")" || return 2
  python3 -c '
import re, sys
try:
    value = sys.argv[1].strip()
    value.encode("utf-8")
    summary = value[:60]
    if sys.argv[2] in ("issue", "issue_value"):
        match = next((m for m in re.finditer(r"#[0-9]+", value) if m.end() <= len(summary)), None)
        status = 0 if match else 1
        if match and sys.argv[2] == "issue_value":
            print(match.group()[1:])
    else:
        print(summary)
        status = 0
except Exception:
    sys.exit(2)
sys.exit(status)
' "$summary" "${1:-state}"
}

# 一致なし (1) だけを拒否する。正規化・判定異常は通す。
check_codex_summary_issue() {
  local status=0
  _codex_summary_normalized issue || status=$?
  if [[ "$status" -eq 1 ]]; then
    echo '要約 CODEX_SUMMARY の先頭60字以内に課題番号 #N を入れてください（番号の無い仕事は #0）' >&2
    return 2
  fi
  return 0
}

# 起動名だけに番号を補う。正規化異常も起動は止めず #0 として扱う。
# label 自体は変換せず、ASCII 数字の境界で同じ番号があるかを見る。
codex_label_with_issue() {
  local label="$1" issue
  issue="$(_codex_summary_normalized issue_value)" || issue=0
  if [[ "$label" =~ (^|[^0-9])${issue}([^0-9]|$) ]]; then
    printf '%s\n' "$label"
  else
    printf '%s-%s\n' "$issue" "$label"
  fi
}

# 任意の説明は既存の単一行化を通し、空なら state にキー自体を書かない。
codex_summary_state() {
  local summary
  summary="$(_codex_summary_normalized)" || summary=""
  [[ -n "$summary" ]] && printf 'summary=%s\n' "$summary"
  return 0
}

# codex exec の起動ログ（stdout をそのままリダイレクトしたファイル）の**先頭200行だけ**を
# 1回読み、起動ヘッダーらしき行から model / reasoning effort を取り出す。
#
# 重要な限界（2026-09-08 レビュー巡3の裁定）: これは「文字列の形」による抽出であって
# 「実際にこの run で使われた値である」ことの証明ではない。呼び出し側は結果を
# 「実効値」と言い切って表示してはならない（「ログ先頭のヘッダー（参考・run 同一性は
# 未検証）」等、参考情報であることが分かる文言にする）。
#
# ヘッダー例（`~/.codex-watch/*.log` の実ログで確認済み。2026-09-08）:
#   OpenAI Codex v0.153.4
#   --------
#   workdir: /path/to/workdir
#   model: gpt-5.6-sol
#   provider: openai
#   approval: never
#   sandbox: read-only
#   reasoning effort: medium
#   reasoning summaries: none
#   session id: 01a0....
#   --------
#
# 判定手順（fail-closed。1つでも条件を満たさなければ unresolved に倒す）:
#   1. 先頭に続く Codex 自身のログ行（`<ISO時刻>Z ERROR|WARN|INFO `）だけを読み飛ばし、
#      その次の行が `^OpenAI Codex v` に一致すること（一致しなければ即座に unresolved を返す＝
#      任意のテキストファイルを渡されても、ほぼ何も読まずに弾く。Codex 0.171.0 は skill の
#      読み込み失敗を見出しより前に ERROR 行で出すため、1行目固定だと実ログの大半を読めない）
#   2. その**直後**が `--------` であること
#   3. 開始区切りの直後から、`^model: ` / `^reasoning effort: ` の行頭一致だけを採用する
#   4. 200行以内に次の `--------` で区間が閉じること（閉じなければ unresolved）
#
# $1 = ログファイルパス
# stdout: "<model>\t<model_source>\t<effort>\t<effort_source>"
#   source は cli_log|unresolved。unresolved のとき値は "unresolved" を返す。
extract_codex_log_header() {
  local log_file="$1"
  local model="" effort="" line state=0
  local line_no=0 skipped=0
  local max_lines=200

  if [[ -f "$log_file" ]]; then
    while (( line_no < max_lines )) && IFS= read -r line; do
      line_no=$((line_no + 1))

      if (( state == 0 )); then
        # 先頭に続く Codex 自身のログ行（<ISO時刻>Z ERROR|WARN|INFO）だけ読み飛ばす（lib/codex_rollout.py の log_header と同じ規則）。
        if [[ "$line" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z[[:space:]]+(ERROR|WARN|INFO)[[:space:]] ]]; then
          # 読み飛ばした行は見出しの200行の上限に数えない（Python 側と起点をそろえる）。読み飛ばしにも同じ上限を置く。
          skipped=$((skipped + 1)); (( skipped > max_lines )) && break
          line_no=$((line_no - 1))
          continue
        fi
        if [[ "$line" =~ ^"OpenAI Codex v" ]]; then
          state=1
          continue
        fi
        # ログ行の次が見出しでなければ、ここで即座に読むのをやめる（fail-closed）。
        break
      fi

      case "$state" in
        1)
          if [[ "$line" == "--------" ]]; then
            state=2
          else
            # ヘッダー行の直後が区切りでない＝実ヘッダーではない候補として棄却する
            # （fail-closed。unresolved のまま終える）。
            break
          fi
          ;;
        2)
          if [[ "$line" == "--------" ]]; then
            state=3
            break
          fi
          if [[ "$line" =~ ^"model: "(.+)$ ]]; then
            model="${BASH_REMATCH[1]}"
          elif [[ "$line" =~ ^"reasoning effort: "(.+)$ ]]; then
            effort="${BASH_REMATCH[1]}"
          fi
          ;;
      esac
    done < "$log_file"
  fi

  local model_source effort_source
  if [[ "$state" == "3" && -n "$model" ]]; then
    model_source="cli_log"
  else
    model="unresolved"
    model_source="unresolved"
  fi
  if [[ "$state" == "3" && -n "$effort" ]]; then
    effort_source="cli_log"
  else
    effort="unresolved"
    effort_source="unresolved"
  fi
  printf '%s\t%s\t%s\t%s\n' "$model" "$model_source" "$effort" "$effort_source"
}

# PJ が宣言した場合だけ gh の設定を名義ごとに隔離する。共有設定・保管庫は変更しない。
# 呼び出し元は STATE_DIR 作成直後に呼ぶ（review の gate/record にも同じ名義を使う）。
prepare_codex_github_account() {
  CODEX_GITHUB_ACCOUNT=""
  CODEX_GITHUB_CONFIG_DIR=""
  CODEX_GITHUB_ARGS=()
  local root declaration actual
  root="$(git -C "$WORKDIR" rev-parse --show-toplevel 2>/dev/null || true)"
  [[ -n "$root" ]] || return 0
  declaration="$root/.claude/codex-github-account"
  [[ -e "$declaration" || -L "$declaration" ]] || return 0
  if ! CODEX_GITHUB_ACCOUNT="$(python3 - "$declaration" <<'PYACCOUNT'
import pathlib, re, sys
try:
    account = pathlib.Path(sys.argv[1]).read_text().strip()
except (OSError, UnicodeError):
    sys.exit(1)
# GitHub login は最大39文字。空値・内部空白・複数行・資格情報らしき値を拒否。
if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", account):
    sys.exit(1)
print(account)
PYACCOUNT
)"; then
    echo 'GitHub 名義の宣言が不正です（読取可能な英数字・ハイフンの1行、1〜39文字が必要）' >&2
    return 5
  fi
  CODEX_GITHUB_CONFIG_DIR="$STATE_DIR/gh-account/$CODEX_GITHUB_ACCOUNT"
  (umask 077; mkdir -p "$CODEX_GITHUB_CONFIG_DIR")
  chmod 700 "$CODEX_GITHUB_CONFIG_DIR"
  # STATE_DIR が相対パスでも、子シェルの cwd に依存しない絶対パスを渡す。
  CODEX_GITHUB_CONFIG_DIR="$(cd "$CODEX_GITHUB_CONFIG_DIR" && pwd)"
  # 同じ名義の同時起動でも、読取側に途中のファイルを見せない。
  python3 - "$CODEX_GITHUB_CONFIG_DIR" "$CODEX_GITHUB_ACCOUNT" <<'PYCONFIG'
import os, pathlib, sys, tempfile
folder, account = sys.argv[1:]
files = {
    "hosts.yml": f"github.com:\n    users:\n        {account}:\n    user: {account}\n".encode(),
    "config.yml": b'version: "1"\n',
}
for name, data in files.items():
    fd, temporary = tempfile.mkstemp(dir=folder, prefix="." + name + ".")
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
        os.replace(temporary, pathlib.Path(folder) / name)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
PYCONFIG
  export GH_CONFIG_DIR="$CODEX_GITHUB_CONFIG_DIR"
  # gh は環境の token を保管庫より優先する。値を読まず除去し、HTTP debug も抑止する。
  unset GH_TOKEN GITHUB_TOKEN GH_ENTERPRISE_TOKEN GITHUB_ENTERPRISE_TOKEN GH_DEBUG GH_HOST
  if ! actual="$(gh api --hostname github.com user --jq .login 2>/dev/null | python3 -c '
import re, sys
value = sys.stdin.read().strip()
print(value if re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", value) else "(invalid-or-empty)")
')"; then
    printf 'GitHub 名義の検証失敗: requested=%s returned=%s (gh failed)\n' "$CODEX_GITHUB_ACCOUNT" "${actual:-(none)}" >&2
    return 5
  fi
  if [[ "$actual" != "$CODEX_GITHUB_ACCOUNT" ]]; then
    printf 'GitHub 名義の不一致: requested=%s returned=%s\n' "$CODEX_GITHUB_ACCOUNT" "$actual" >&2
    return 5
  fi
  # inherit=core/none や include_only に左右されず、子のシェルにも固定値を渡す。
  CODEX_GITHUB_ARGS=(-c "$(python3 -c 'import json,sys; print("shell_environment_policy.set.GH_CONFIG_DIR=" + json.dumps(sys.argv[1]))' "$GH_CONFIG_DIR")")
  # config.toml の set 経由で資格情報が再注入されることも防ぐ（空文字は gh が無視する）。
  local name
  for name in GH_TOKEN GITHUB_TOKEN GH_ENTERPRISE_TOKEN GITHUB_ENTERPRISE_TOKEN GH_DEBUG GH_HOST; do
    CODEX_GITHUB_ARGS+=(-c "shell_environment_policy.set.$name=\"\"")
  done
}

# 宣言ありの場合だけ、検証済み login を記録する。
codex_github_account_state() {
  [[ -n "$CODEX_GITHUB_ACCOUNT" ]] && printf 'github_account=%s\n' "$CODEX_GITHUB_ACCOUNT"
  return 0
}

# GitHub 名義と同じ PJ 宣言境界。未宣言だけが従来の dev 動作。
prepare_codex_aws_account() {
  CODEX_AWS_ACCOUNT=""
  local root declaration
  root="$(git -C "$WORKDIR" rev-parse --show-toplevel 2>/dev/null || true)"
  [[ -n "$root" ]] || return 0
  declaration="$root/.claude/codex-aws-account"
  if ! CODEX_AWS_ACCOUNT="$(python3 - "$declaration" <<'PYAWSACCOUNT'
import os, pathlib, sys
try:
    os.lstat(sys.argv[1])
except FileNotFoundError:
    sys.exit(0)
except OSError:
    sys.exit(1)
try:
    account = pathlib.Path(sys.argv[1]).read_text().strip()
except (OSError, UnicodeError):
    sys.exit(1)
if account != 'docs-ro':
    sys.exit(1)
print(account)
PYAWSACCOUNT
)"; then
    echo '拒否: AWS 名義の宣言が不正です（読取可能な docs-ro の1行が必要）' >&2
    return 5
  fi
}

# Called before dispatch. The helper returns launch state followed by any overrides.
prepare_codex_launch_skills() {
  local workdir="$1" suppressed="$2" mode="${CODEX_SKILLS_FILTER-on}" memories="${CODEX_MEMORIES-off}"
  local overrides override helper
  CODEX_LAUNCH_SKILLS_STATE=
  shift 2
  if [[ -n "${CODEX_WATCH_CODEX+x}" ]]; then
    case "$CODEX_WATCH_CODEX" in
      /*) ;;
      *) echo "CODEX_WATCH_CODEX は絶対パスで指定してください" >&2; return 2 ;;
    esac
    case "$CODEX_WATCH_CODEX" in
      *$'\n'*|*$'\r'*) echo "CODEX_WATCH_CODEX に改行は使えません" >&2; return 2 ;;
    esac
  fi
  case "$mode" in
    on|off) ;;
    *) echo "CODEX_SKILLS_FILTER: on または off を指定してください" >&2; return 2 ;;
  esac
  case "$memories" in
    off|keep) ;;
    *) echo "CODEX_MEMORIES: off または keep を指定してください" >&2; return 2 ;;
  esac
  if [[ "$mode" == off ]]; then
    if [[ -n "${CODEX_SKILLS_ALLOW:-}" ]]; then
      echo "CODEX_SKILLS_ALLOW: CODEX_SKILLS_FILTER=off と併用できません" >&2
      return 2
    fi
  fi
  helper="$(dirname "${BASH_SOURCE[0]}")/../lib/codex_launch_skills.py"
  overrides="$(python3 "$helper" "$workdir" "$suppressed" "$memories" "$mode" "$@")" || {
    [[ "$mode" == off ]] || return 2
    overrides=$'cli_version=不明\nlaunch_skills_filter=off\nexecutable='"${CODEX_WATCH_CODEX:-codex}"
  }
  while IFS= read -r override; do
    case "$override" in
      cli_version=*|launch_skills_filter=*) CODEX_LAUNCH_SKILLS_STATE+="$override"$'\n' ;;
      executable=*) CODEX_LAUNCH_EXECUTABLE="${override#executable=}"
        CODEX_LAUNCH_SKILLS_STATE+="codex_path=$CODEX_LAUNCH_EXECUTABLE"$'\n' ;;
      *) CODEX_CLI_ARGS+=(-c "$override") ;;
    esac
  done <<< "$overrides"
  CODEX_LAUNCH_SKILLS_STATE="${CODEX_LAUNCH_SKILLS_STATE%$'\n'}"
}
