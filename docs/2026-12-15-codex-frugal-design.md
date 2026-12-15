実装見込み **5ファイル・約80行（追加＋削除）**。共通の前置き1か所、起動口2か所、既存の起動口試験2か所。

# Codex の出力と出し直しを減らす設計

**推奨**　既存の前置きに共通の1文を入れ、決まりの部分読みと試験・ログの出力の絞り込みを既定にする。出し直しには既存の見込み・再開の仕組みを使う。両方の改善を実測して採否を決める。

## 基準値

2026-12-15 08:45:34 JST に指定どおり `python3 _measure_in/<script> $(ls ~/.codex-watch/*-2026121[45]-*.log)` を2本実行。629本で出力 228,347,156（スクリプト上の `total_bytes`）。本数は12/14が564本、12/15が65本。以降は同じ629本を起動時刻で固定した。元報告627本のファイル一覧は手元になく、差の2本は特定できない。

08:49:48 JST の再取得では全629本（updater-index 571本、他58本）で 228,715,029。内訳は `cat` 80,521,901（35.2%）、`rg` 51,965,471（22.7%）、`sed -n` 33,091,046（14.5%）、`grep` 17,196,055（7.5%）、`aws` 4,782,377（2.1%）、`pnpm` 2,312,743（1.0%）。対象名別は SKILL.md 394回、CLAUDE.md 266回、track-work-on-github.md 171回、verify-checks-by-breaking.md 125回、think-before-coding.md 81回。再現は下の `all/exec` と `all/targets`。

全629本の `tokens used` は全区間合計57,565,779、各 run の末尾だけなら56,563,175、集計行なし4本。updater-index のみなら全区間54,819,439、末尾53,858,387、集計行なし3本（`all/restarts`、同時取得）。停止や resume の途中を落とさない全区間を比較に使う。これは CLI の表示値で、利用枠や課金の実測値には換算しない。

元の2本はそのまま [出力別](../evidence/codex-exec-sizes.py)・[対象別](../evidence/codex-cat-targets.py) として保存した。出力の単位は改行込みの文字数。コマンドに含む文字列で分類し、対象名は末尾のファイル名候補を取るため、複合コマンドの出力を個別ファイルや試験に配分できない。元報告の試験8%は再現できず、今回のコマンド分類を比較に使う。採取中の run が伸びると同じ一覧でも値が動く。

## 丸読みの出所

2026-12-15 08:47 JST に4本の `~/.codex-watch/<run>.log`・原依頼・rollout を確認。ログ行はコマンド、rollout 行は起動時に渡された指示の位置。

| run・再現位置 | 読んだファイルと、読む理由 |
| --- | --- |
| `0-dd4-roster1214-20261214-171355-43635` 174、674行 | `cat CLAUDE.md` と `cat .claude/rules/track-work-on-github.md`。原依頼に名指しはない。rollout 8行の updater-index の AGENTS.md が前者の着手前の確認と後者の作業記録を指示。現在の AGENTS.md 9–10行と CLAUDE.md 72行にもある。 |
| `3002-codex-perm-readonly3-20261214-102628-76886` 102、581、1591行 | `~/.agents/skills/commit/SKILL.md` は原依頼にパス指定がなく、commit のため選んだと読める。rollout 5行に掲載。PJ の `.agents/skills/test-design/SKILL.md` と `~/.claude/rules/think-before-coding.md` は rollout 8行の指示にもあり、同じ `cat` にまとめて読んでいる。 |
| `3406-audit-dev-1215-20261215-001459-28115` 65行 | `cat .claude/skills/missing-audit/SKILL.md`。原依頼10行の明示指定（rollout 12行）。 |
| `3280-design-r1-20261214-170700-47177` 316行 | レビューでも `cat CLAUDE.md` と共通の `think-before-coding.md`。rollout 8行に規則、12行に起動口のリポジトリ内文書の読み取り許可。既存の `~/.agents` 抑止ではこの読み取りは減らない。 |

上の4本は rollout 5行のスキル一覧が各11件。許可リストは掲載を絞る。掲載された説明や作業の指示をもとに、Codex が別のツール呼び出しで本文を読む。再現するには `log` に表のログのパスを入れ、`PYTHONPATH=lib python3 -c 'import sys; from pathlib import Path; from codex_rollout import codex_sessions, find_rollout, log_header; print(find_rollout(codex_sessions(), log_header(Path(sys.argv[1]))[2]))' "$log"` で rollout を特定し、表の行だけを `sed -n` で開く。共有するのは行番号とファイル名だけ。[起動口の許可リスト設計](2026-11-18-launch-skill-allowlist-design.md)

## 出し直し

08:49:48 JST、updater-index の実装452本・レビュー119本のうち **出し直し候補156本**（実装156、レビュー0）。前回報告の先頭を既存の台帳の分類で読むと、見込み超過62、判断待ち20、準備不足13、報告なし5、その他56。見込み超過の出し直しでまた見込み超過になったのは18本。別ラベルで根拠が取れない後続は実装26・レビュー2。同じ run 内の resume は12回で、新規 run には足さない（下の `all/restarts`）。

この過去の参考集計の定義は同じ作業場所・同じ起動口で前後24時間以内の連続2本、前回が停止・未完了・空報告、ラベル一致（`-c1` 等の明示的な再開接尾辞を除く）か、後続の有効な `前回の止まり:` が前回 ID を指すか同じ課題番号。通常の別巡や別作業場所への分割、起動前の拒否はこの値に含まれない。同じ課題の別作業を拾う余地があり、因果を確定した件数ではない。

停止誤り・依頼不足を前回の先頭行または後続のメモで明記した候補は、表記を限定した検索では各0本。依頼で区切ったものは1本（`3002-codex-perm-readonly2-20261214-102452-48676`、原報告先頭）。不明分は台帳の区分に残す。事例は `3414-devdep-C-20261214-081440-57409`（見込み超過）と後続 C2 の原依頼2行目（見込みと範囲を変更）、`3415-audit-shared-1-20261214-090146-58783` と後続 shared-2 の原依頼2行目（権限が不足、準備して再発注）。見込み超過の理由記入と区切りの resume は既に起動口にある。準備不足を文章で直せるとは見積もらない。

## 手段の比較と実装案

7段は各行で上から当てる。①需要は出力と出し直しの実測で確認。②既存の前置き・受領・resume・計測を先に検討。③標準ライブラリは集計に使う。④CLI 標準は効果の境界を表で確認。⑤既存依存の追加利用は不要。⑥差し込む指示は1文。⑦新しい検査・自動再発注のコードは不要。

| 候補・到達段 | 減る見込み | 量・失敗時・戻し方 |
| --- | --- | --- |
| **既存の両起動口の自動前置き（②、文は⑥）** | `cat` の決まり、広すぎる `rg`／`sed -n`、成功時の試験・ログ出力。初回入力のスキル説明は対象外。同じ調査を小分けにする呼出しを抑える。 | 5ファイル約80行。指示が弱ければ削減せず、強すぎれば必須手順の読み落とし。既存の起動前検査への依存を増やさず、前置きの差分を戻す。 |
| updater-index の AGENTS.md の着手節に参照範囲を記す（②） | PJ の CLAUDE.md と rules の出力。候補Aの導入後も同じ読み方が残るときに検討。 | 1ファイル約6行。範囲が狭いと必須節が外れる。着手節の差分を戻す。 |
| CLI の `tool_output_token_limit`／`project_doc_max_bytes`（④） | 前者は文脈への出力格納量、後者は自動で渡すプロジェクト指示の量。前者がこのログの出力計数を減らすかは未確認。 | 起動口2ファイル約6行。失敗の所在や必須指示まで切れ得るため見送り。起動時の設定上書きを外す。0.177.4 の [公式スキーマ](https://github.com/openai/codex/blob/rust-v0.177.4/codex-rs/core/config.schema.json#L9669-L9674) と [プロジェクト指示の上限](https://github.com/openai/codex/blob/rust-v0.177.4/codex-rs/core/config.schema.json#L9538-L9552)。 |
| **出し直しに既存の `codex-prompt-header --restart`・受領・resume を使う（②）** | 発注前に対象を `git grep` で数える。見込み超過後は報告を受けた頼む側が再発注前に対象と行数を数え直し、超過分の要件の出所を確かめ、見込みか範囲を変える。`--restart` の `前回の止まり:` に理由と変更を記す。上限を上げる際に出所がない要件は外す案を本人に示す。再超過18本が点検先。 | 0ファイル0行。見込み判断が外れれば既存の停止が働く。追加の自動制御なし。既存フラグと見込み記載で運用を戻せる。 |
| 停止理由全般の起動前必須化／自動再発注（①で見送り） | 「その他56」は原因が混在し、減る本数を見積もれない。理由なしの区切りには既存の resume がある。 | 仮に1ファイル約20行／3ファイル約80行。外部待ちの無限再試行や無関係の依頼の拒否が起き得る。追加の判定・再起動を外す。 |

変更箇所は [実装の前置き](../bin/codex-impl#L393) と [レビューの前置き](../bin/codex-review#L290)。両方が既に読む [共通シェル](../bin/_codex_common.sh) に文を置き、初回に1度だけ差し込む。同じ会話の resume には再注入しない。文案「依頼や適用規則が読むよう求める文書は節の指定がなくても必要な指示を確認し、全文確認の指示に従い、それ以外は作業に必要な箇所を `rg -n` と `sed -n` で読む。試験・ログの長い出力は書き込み可能なら一時ファイルへ保存し、書けなければ出力を絞って直接確認し、いずれも終了コードと失敗箇所・必要な前後を確認する。独立した短い確認はまとめて呼ぶ。」試験の証跡、権限、受領・停止条件は既存どおり適用する。

両起動口で差し込み1回・原依頼保持・レビュー時の既存のスキル抑止と必須の受領行を、近くの起動口試験で検証。節を指定せず CLAUDE.md の確認を求める AGENTS.md を与え、CLAUDE.md の必須指示が読める文面を確認し、一時ファイルに書けないレビューでも直接確認して終了コードと失敗箇所を確認できる文面を検査する。差し込みを外す変異と二重に入れる変異で検査が赤になることを確かめる。失敗箇所と終了コードを拾えるかは、小さな失敗試験を実機に渡して確認する。設計レビューは取りまとめ側が別系統で1巡行い、[Must] 解消後に実装する。

両起動口の `codex exec` に毎回 `-c 'service_tier="default"'` を渡す（resume を含む）。アプリの `/fast` が設定を再書込みしても起動時の指定で普通を選ぶ。0.177.4 の[スキーマ](https://github.com/openai/codex/blob/rust-v0.177.4/codex-rs/core/config.schema.json#L9619-L9622)は `default` を指定可能とし、[定義](https://github.com/openai/codex/blob/rust-v0.177.4/codex-rs/protocol/src/config_types.rs#L546-L550)は明示的な通常速度とする。[`-c`](https://github.com/openai/codex/blob/rust-v0.177.4/codex-rs/utils/cli/src/config_override.rs#L1-L8) は同版の CLI の設定上書き機能。既存の起動口試験で両起動口・resume の引数と、設定側が fast の場合にも上書きされることを確認し、指定を外す変異で赤になることを確かめる。7段は CLI 標準の④。

### 速さ優先の設定を起動前に戻す

両起動口は起動時（自動 resume を含む）に `$CODEX_HOME/config.toml`、無指定なら `~/.codex/config.toml` を確認する。最上位の `service_tier = "fast"` または `"priority"` の行だけを削除し、同じディレクトリに元のバイト列の控えを保存してから一時ファイルで原子的に置き換える。通常の設定や対象行以外のバイトはそのまま保つ。復旧経路には既存の Python の標準ライブラリを使う（③）。

復旧したときは控えのパスを標準エラーに1行で知らせる。読み書きに失敗したときは警告を1行出し、CLI の通常速度の指定で続ける。自動 resume の標準エラーは既存の実行ログに記録する。

## 導入後の判定と再現

従来の参考集計は 0.177.4 の updater-index 476本（実装373、レビュー103）。08:49:51 JST の基準は出力193,566,315、`cat` 65,760,955、文書の主要5名合計19,012,444、出し直し候補133本（実装100本あたり35.7、うち見込み超過55、再超過17）、resume 12、全区間46,149,973 tokens（`matched` の3ファイル）。5名は SKILL.md、CLAUDE.md、think-before-coding.md、track-work-on-github.md、verify-checks-by-breaking.md。

導入前後は同じ CLI 版・PJ・作業の種類（実装／レビューの種別）・モデルで層を分け、同じ期間長の完了・停止・打切りを含む全 run を比較する。適用の境界は起動口の導入 commit と起動時刻で固定し、state の新しい印は足さない。各 run は既存 rollout の最後の `total_token_usage` の `input_tokens` と `output_tokens` を使い、resume は同じ会話の累計を二重加算しない。取得不能は件数を示し、欠損や層の不一致で比較不能なら採否保留。各層の run あたり入力・出力の平均と総数、run 本数・出し直し率を示す。対象ファイル別・コマンド別出力と下記の旧集計は参考値で、採否に使わない。対応する層で入力＋出力の run あたり平均が減り、run 本数が増加に転じず、実装・レビューの出し直し率とレビューの受取拒否・打切り率が悪化しない場合に採用する。

出し直しの紐付けは両期間共通で、同じ実パスの作業場所・同じ起動口、24時間以内の連続 run、再開接尾辞を除くラベル一致のみ。依頼文・`前回の止まり:`・理由語・課題番号は使わず、ラベルが違うものは未紐付けとして別に示す。実装は前回の停止・未完了・空報告の後続を数え、レビューは既存 `check_receipt` の `rejected` の後続と、打切り（停止・未完了・空報告）の後続を別に数える。両方に該当したら打切りに分類し重複させない。通常の別巡は別ラベルとして扱い、同一ラベルの別巡を拾う限界を示す。

決定論の試験: 同じ層・同じ run 本数で、入力100・出力20の run を `cat` から `sed` に変えてもトークンが100・20のままなら「減っていない」。前回レビューが受取拒否、後続が同じ作業場所・ラベル・24時間以内ならレビュー受取拒否後の出し直し1件、打切り0件。依頼文だけを書き換えた同じ組も同じ結果。前回が打切りなら打切り1件、正常受領なら0件。これらの判定を反転、受取拒否を除外、依頼文で紐付ける変異で各試験が赤になることを確認する。

以下のスクリプトは元報告の再現用であり、出し直しの旧定義や `focus_total` は新しい採否判定に使わない。

次は Bash でリポジトリのルートから実行する。出力はローカルで読む。元報告を別の一覧で再現する場合は同じ `measure` にログ一覧を渡す。時刻は各 `measure` の起動時、ハッシュは同じ順序にしたファイル名一覧のもの。08:51:44 JST の再試行で629本の一覧と出し直し集計は一致し、出力は228,736,231に増えた。08:51:44 に続けて採った比較用476本では一覧と3集計が一致した。

```bash
set -eu
export LC_ALL=C
out=$(mktemp -d)
design=docs/2026-12-15-codex-frugal-design.md
logs=() matched=()
for log in ~/.codex-watch/*-2026121[45]-*.log; do
  [[ ${log##*/} =~ -(2026121[45]-[0-9]{6})-[0-9]+\.log$ ]] || continue
  [[ ${BASH_REMATCH[1]} > 20261215-084534 ]] && continue
  logs+=("$log")
  state="${log%.log}.state"
  if rg -q '^cli_version=0\.177\.4$' "$state" && rg -q '^workdir=.*/updater/updater-index(/|$)' "$state"; then
    matched+=("$log")
  fi
done
sed -n '/^```python$/,/^```$/p' "$design" | sed '1d;$d' > "$out/restarts.py"
measure() {
  local dir=$1; shift
  mkdir -p "$dir"
  printf '%s\n' "${@##*/}" | sort > "$dir/run-list"
  wc -l < "$dir/run-list"
  shasum -a 256 "$dir/run-list"
  date '+%F %T %Z'
  python3 evidence/codex-exec-sizes.py "$@" > "$dir/exec"
  python3 - "$@" > "$dir/targets" <<'PY'
from runpy import run_path

sizes = run_path('evidence/codex-cat-targets.py')['agg']
names = ('SKILL.md', 'CLAUDE.md', 'think-before-coding.md',
         'track-work-on-github.md', 'verify-checks-by-breaking.md')
# 15位より下がっても比較する5名の合計を取る。
print('focus_total', sum(sizes[name] for name in names))
PY
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=lib python3 "$out/restarts.py" "$@" > "$dir/restarts"
}
measure "$out/all" "${logs[@]}"
measure "$out/matched" "${matched[@]}"
printf '%s\n' "$out"
```

```python
from collections import Counter
from pathlib import Path
import re
import sys

from receipt_gate import RESTART_FIELD
from round_gate import read_state_file
from stop_ledger import classify

root = Path.home() / 'updater/updater-index'
runs, totals, retries = [], Counter(), Counter()
for log in map(Path, sys.argv[1:]):
    state = read_state_file(log.with_suffix('.state'), strict=True)
    report = log.with_suffix('.report')
    raw = report.with_suffix('.report.raw')
    source = raw if raw.exists() else report
    first = ''
    if source.exists():
        with source.open(errors='replace') as stream:
            first = next((line.strip() for line in stream if line.strip()), '')
    label = re.sub(r'-\d{8}-\d{6}-\d+$', '', log.stem)
    base = re.sub(r'-(?:c\d+|retry\d*|redo\d*|resume\d*|again\d*)$', '', label)
    work = Path(state['workdir'])
    scope = 'updater' if work == root or root in work.parents else 'other'
    kind = 'review' if 'review_target' in state else 'impl'
    totals[scope, kind, state['cli_version']] += 1
    values = []
    with log.open(errors='replace') as stream:
        for line in stream:
            if line.rstrip() == 'tokens used':
                value = next(stream, '').strip().replace(',', '')
                if value.isdecimal():
                    values.append(int(value))
    totals[scope, 'tokens/all'] += sum(values)
    totals[scope, 'tokens/last'] += values[-1] if values else 0
    totals[scope, 'token summaries'] += len(values)
    totals[scope, 'no token summary'] += not values
    totals[scope, 'resume'] += int(state.get('continue_count') or 0)
    prompt = Path(state['prompt'])
    notes = [line.removeprefix(RESTART_FIELD).strip()
             for line in prompt.read_text(errors='replace').splitlines()
             if line.startswith(RESTART_FIELD)] if prompt.is_file() else []
    note = notes[0] if len(notes) == 1 and notes[0] not in ('', 'なし') else ''
    runs.append((int(state['started_at']), log.stem, work, scope, kind, base, first, note))

previous = {}
for start, run, work, scope, kind, base, first, note in sorted(runs):
    old = previous.get((work, kind))
    previous[work, kind] = start, run, base, first
    if not old or start - old[0] > 86400 or (reason := classify(old[3])) is None:
        continue
    issue = base.partition('-')[0]
    linked = note and (old[1] in note or (issue.isdecimal() and issue != '0'
                                         and issue == old[2].partition('-')[0]))
    if base != old[2] and not linked:
        totals[scope, kind, 'unlinked after stop'] += 1
        continue
    retries[scope, kind, reason] += 1
    if reason == classify(first) == '見込み超過':
        totals[scope, 'repeated overrun'] += 1
    text = old[3] + '\n' + note
    for tag, pattern in {
        '明記された停止誤り': r'止まる必要|停止する必要|止まりは誤|止まったのは誤|誤って止|誤判定',
        '明記された依頼不足': r'(?:依頼文|依頼|指示).{0,12}(?:欠け|不明確|曖昧|記載がな|書いていな|漏れ|不足)',
        '依頼した区切り': r'依頼どおり|依頼通り|着手前で停止',
    }.items():
        totals[scope, tag] += bool(re.search(pattern, text))
    print(scope, kind, reason, old[1], run)

print('totals', sorted(totals.items()))
print('restarts', sorted(retries.items()))
```
