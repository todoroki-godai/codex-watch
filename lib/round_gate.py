#!/usr/bin/env python3
"""巡数ゲート v3（台帳駆動） — codex-review 発注前に巡数を判定する。

設計正本: design-gate-v3.md（scratchpad。この実装はそこに書かれた仕様のみを実装する）。

契約の要旨（詳細は各関数の docstring）:
- 巡の単位は「同一 target × 同一 HEAD SHA」（state dir のヘッダ束ねで判定）。
- 前身の巡数は env REVIEW_PREDECESSOR + 本文の継承行（PR番号のみ抽出）から辿って合算する。
- ゲートが本文から読むのは継承 PR 番号と承認行の巡番号・総上限。
  巡数そのものを本文の表やコードブロックから数えることはしない（design 注記どおり）。
  「本文の巡数と台帳の巡数、大きい方を採る」は、承認行が明示する巡番号 vs 台帳(state dir) の
  比較として実装する（承認行は人間が書いた「その時点の巡番号」の記録なので、state dir 消失時の
  フォールバックとして機能する）。
- 判定は fail-closed。gh/git 呼び出し失敗・循環・過深は「判定不能」として拒否する。

このモジュールは純粋関数（parse_*, decide, ledger からの計算）と I/O 関数（gh api / git を呼ぶもの）を
分離してある。テストは純粋関数だけを対象にし、gh/codex/LLM は一切呼ばない。
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

# ---------------------------------------------------------------------------
# 定数・正規表現（design-gate-v3.md §3 のとおり。ここだけが正）
# ---------------------------------------------------------------------------

RE_INHERIT = re.compile(r"前身[^#]*PR[^#]*#([0-9]+)")
RE_ADJUDICATED_SPLIT = re.compile(r"切り出し（本人裁定[:：][^）\n]*[^\s）][^）\n]*）・設計0巡・コード0巡から")
RE_APPROVAL = re.compile(r"巡[ \t]*([0-9]+)[ \t]*の人間承認")
RE_TOTAL_CAP = re.compile(r"総上限[:：][^0-9]*([0-9]+)")

RE_TARGET = re.compile(r"^(pr|issue):([A-Za-z0-9_.\-]+)/([A-Za-z0-9_.\-]+)#([0-9]+)$")
RE_NONE_TARGET = re.compile(r"^none:(.*)$", re.DOTALL)

# goal-cut ゲート（review.md 入口条件⑥の機械 enforce）。厳密形式一致の allowlist 型
# （悪い書き方を列挙する denylist 型にはしない＝回避手段が無限に構成できて収束しないため）。
RE_GOAL_CUT = re.compile(
    r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([^|]*?)\s*\|\s*根拠:\s*(\S[^|]*?)\s*\|\s*取得日:\s*(\d{4})-(\d{2})-(\d{2})\s*$"
)
GOAL_CUT_EXAMPLE = (
    "記入例: 30.04分/周 | 根拠: pitfall #588 の実測（2026-08-26 cider-power-lp・5回中5回打ち切り） | "
    "取得日: 2026-08-26"
)

MAX_REVIEW_ROUNDS = 3
MAX_CHAIN_DEPTH = 5
MAX_NONE_DISPATCHES = 3
MAX_SAME_HEAD_DISPATCHES = 3  # 同一 target × 同一 HEAD（＝同一巡）内で許される発注本数の上限

# exit code 契約
EXIT_PASS = 0
EXIT_USAGE = 2
EXIT_BLOCKED = 4
EXIT_INDETERMINATE = 5


class Indeterminate(Exception):
    """判定不能。fail-closed で拒否する（reason を保持）。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# ---------------------------------------------------------------------------
# ターゲット
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Target:
    kind: str  # "pr" | "issue"
    owner: str
    repo: str
    number: int

    def key(self) -> str:
        return f"{self.kind}:{self.owner}/{self.repo}#{self.number}"

    def repo_slug(self) -> str:
        return f"{self.owner}/{self.repo}"


def parse_target(raw: str) -> Target:
    """`pr:owner/repo#N` / `issue:owner/repo#N` を厳密にパースする。

    改行を含む値は state への行注入になるため拒否する（既存 codex-review の踏襲）。
    """
    if raw is None or raw == "":
        raise Indeterminate("REVIEW_TARGET が空です")
    if "\n" in raw:
        raise Indeterminate("REVIEW_TARGET に改行を含められません")
    m = RE_TARGET.match(raw)
    if not m:
        raise Indeterminate(
            f"REVIEW_TARGET の形式が不正です（pr:owner/repo#N or issue:owner/repo#N）: {raw!r}"
        )
    kind, owner, repo, number = m.groups()
    return Target(kind=kind, owner=owner, repo=repo, number=int(number))


def is_none_target(raw: str) -> str | None:
    """`none:<理由>` なら理由を返す。理由が空なら Indeterminate。"""
    if raw is None:
        return None
    m = RE_NONE_TARGET.match(raw)
    if not m:
        return None
    reason = m.group(1).strip()
    if not reason:
        raise Indeterminate("none: の理由が空です")
    if "\n" in raw:
        raise Indeterminate("REVIEW_TARGET に改行を含められません")
    return reason


# ---------------------------------------------------------------------------
# goal-cut ゲート（review.md 入口条件⑥）
# ---------------------------------------------------------------------------
#
# 背景: 「目的の物差しで成果物がいくら削るか」を仕分けの単位にする（review.md ⑥）はずが、
# 文章のルールなので読み飛ばせば発火せず、5巡＋実装6回を費やして最後に撤去する事故が起きた
# （2026-09-03）。ここではその判定を発注口1つで機械的に fail-closed にする。


# goal-cut が 0 でも発注を認める唯一の口（review.md「必須ゲートは巡数上限より優先する」の機械化）。
#
# なぜ要るか: 設計文書・指示文書は定義上コードを1行も変えないため、目的の物差し（実装が入ったか等）
# では**必ず 0** になる。一方 review.md は「実装に着手する直前に、種別=設計 の発注行を確認する。
# 0件なら着手不可」「指示文書は行数が小さくても必ずレビューを1巡入れる」を必須ゲートとして課す。
# ⑥の 0 ブロックだけを機械化すると、この2つの必須ゲートが構造的に通過不能になり、
# review.md 本文の優先順位（必須ゲート > ⑥）と矛盾する（2026-09-03 実測: #608 の設計レビューが
# 発注できず停止）。
#
# 抜け道にしないための設計:
# - 値は下記の**固定集合のみ**。自由記述を認めない（「必須ゲートだから」と書けば通る形にしない）
# - 集合は review.md が名指ししている必須ゲートに限る。増やすときは review.md 側に対応する
#   条項があることを確認する
# - 0 以外の goal-cut には影響しない。形式検査（数値・単位・根拠・取得日）も従来どおり全て適用する
# - 使った事実は state の `mandatory_gate=` に残り、巡行の記録から後で数えられる
MANDATORY_GATES = {
    # 実装に着手する直前に必要な、別系統による設計レビュー1巡
    "design-review-before-implementation",
    # rules / SKILL.md / CLAUDE.md / agent 定義など、挙動を変える指示文書のレビュー1巡
    "instruction-doc-review",
    # コードと指示文書に課される「書き手と別系統のレビューを最低1本」
    "independent-lineage",
}


@dataclass(frozen=True)
class GoalCutCheck:
    status: str  # "ok" | "not_applicable" | "blocked"
    message: str
    value: str  # 元の raw 値（state への記録用。invalid でも保持する）


def is_single_line(value: str) -> bool:
    """value が「1行であること」（state の1行1キー形式が前提とする不変条件）を満たすかを判定する。

    `\\n` だけを名指しで拒否すると `\\r` 等の別の行境界文字で state に偽の行を注入できる
    （2026-09-03 codex レビュー実測: `\\r` を挟んだ値が `read_state_file()` の
    `text.splitlines()` で複数行に分解され、後続の `review_target=` を上書きした）。
    ここでは Python の `str.splitlines()` が行境界とみなす文字集合全体（`\\n` `\\r` `\\r\\n`
    `\\v` `\\f` `\\x1c`-`\\x1e` `\\x85` `\\u2028` `\\u2029`）を対象にする「1行であること」という
    正の性質の検査にする（個別文字の列挙は回避手段が無限に構成できて収束しないため禁止）。
    空文字列は単一行として扱う（`splitlines()` は `""` を `[]` にするため特別扱いが要る）。
    """
    return value == "" or value.splitlines() == [value]


def check_mandatory_gate(raw: str) -> tuple[str, str]:
    """REVIEW_MANDATORY_GATE を検査し `(値, エラー文)` を返す（エラー文が空なら通過）。

    未指定は通過（値は空文字）。指定された場合は `MANDATORY_GATES` の固定集合に完全一致すること。
    「1行であること」は state への行注入防止のため goal-cut と同じ条件を課す。
    """
    value = (raw or "").strip()
    if not is_single_line(raw or ""):
        return "", "REVIEW_MANDATORY_GATE に改行相当の文字を含められません（1行であること）。"
    if not value:
        return "", ""
    if value not in MANDATORY_GATES:
        allowed = " / ".join(sorted(MANDATORY_GATES))
        return "", (
            f"REVIEW_MANDATORY_GATE の値が不正です: {value!r}。"
            f"指定できるのは review.md が名指しする必須ゲートのみです: {allowed}"
        )
    return value, ""


def check_goal_cut(raw: str, mandatory_gate: str = "") -> GoalCutCheck:
    """REVIEW_GOAL_CUT を検査する（実発注 pr:/issue: のみ呼び出し側が使う）。

    受理する形式（厳密一致）: `<数値><単位> | 根拠: <再現手段または出所> | 取得日: YYYY-MM-DD`
    単位部は非空必須（目的の物差しが特定できない値を通さないため）。単位の種類は固定しない
    （目的文によって単位が変わるため `分/周` に固定しない。2026-09-03 codex レビュー Must2で
    「単位部は空でもよい」から「非空必須」へ訂正）。
    """
    value = raw or ""
    if not is_single_line(value):
        return GoalCutCheck(
            "blocked",
            f"REVIEW_GOAL_CUT に改行相当の文字を含められません（1行であること）。{GOAL_CUT_EXAMPLE}",
            value,
        )
    if not value.strip():
        return GoalCutCheck(
            "blocked",
            "REVIEW_GOAL_CUT が未記入です。この成果物が目的文の物差しでいくら削るかを記入してください。"
            f"{GOAL_CUT_EXAMPLE}",
            value,
        )
    m = RE_GOAL_CUT.match(value)
    if not m:
        return GoalCutCheck(
            "blocked",
            "REVIEW_GOAL_CUT の形式が不正です。期待する形式: "
            f"<数値><単位> | 根拠: <出所> | 取得日: YYYY-MM-DD。{GOAL_CUT_EXAMPLE}",
            value,
        )
    number_str, unit, _basis, year, month, day = m.groups()
    if not unit.strip():
        return GoalCutCheck(
            "blocked",
            "REVIEW_GOAL_CUT に単位が必要です（例: 分/周・件・時間 等。目的の物差しが分かる単位を"
            f"書いてください）。{GOAL_CUT_EXAMPLE}",
            value,
        )
    try:
        number = float(number_str)
    except ValueError:
        return GoalCutCheck(
            "blocked", f"REVIEW_GOAL_CUT の数値部が不正です: {number_str!r}。{GOAL_CUT_EXAMPLE}", value
        )
    if number == 0 and mandatory_gate not in MANDATORY_GATES:
        return GoalCutCheck(
            "blocked",
            "REVIEW_GOAL_CUT が0です。目的の物差しで0の成果物は発注せず issue へ落としてください"
            "（review.md 入口条件⑥）。"
            "review.md が必須と定めるゲート（実装着手前の設計レビュー1巡・指示文書のレビュー1巡・"
            "系統独立レビュー）のための発注に限り、REVIEW_MANDATORY_GATE にその名前を指定すれば"
            f"発注できます: {' / '.join(sorted(MANDATORY_GATES))}",
            value,
        )
    try:
        datetime.date(int(year), int(month), int(day))
    except ValueError:
        return GoalCutCheck(
            "blocked",
            f"REVIEW_GOAL_CUT の取得日が日付として不正です: {year}-{month}-{day}。{GOAL_CUT_EXAMPLE}",
            value,
        )
    return GoalCutCheck("ok", f"REVIEW_GOAL_CUT: 通過（{value}）", value)


# ---------------------------------------------------------------------------
# 本文パース（純粋関数。gh を呼ばない）
# ---------------------------------------------------------------------------


def parse_inherited_pr_numbers(body: str) -> list[int]:
    """継承行から前身 PR 番号を抽出する（順序保持・重複除去）。"""
    seen: list[int] = []
    for m in RE_INHERIT.finditer(body or ""):
        if re.match(r"[ \t]*から" + RE_ADJUDICATED_SPLIT.pattern, body[m.end():]):
            continue
        n = int(m.group(1))
        if n not in seen:
            seen.append(n)
    return seen


def parse_approval_rounds(body: str) -> list[int]:
    """承認行が宣言する巡番号の一覧（例: 「巡3の人間承認」→ [3]）。"""
    return [int(m.group(1)) for m in RE_APPROVAL.finditer(body or "")]


def parse_total_cap(body: str) -> int | None:
    """承認行が宣言する総上限。複数あれば最大値（最新の承認が上限を引き上げた場合を許容）。"""
    caps = [int(m.group(1)) for m in RE_TOTAL_CAP.finditer(body or "")]
    return max(caps) if caps else None


def body_own_round(body: str) -> int:
    """本文が示す「own target の巡数」= 承認行が宣言する巡番号の最大値。無ければ0。"""
    rounds = parse_approval_rounds(body)
    return max(rounds) if rounds else 0


# ---------------------------------------------------------------------------
# 受領時 SHA / 内容ハッシュ突合（claude-config#55）
# ---------------------------------------------------------------------------
#
# review.md「本文に読んだ commit SHA と、未コミット差分または対象ファイル集合の内容ハッシュを
# 必須記載させ、欠落・不一致なら受領せず取り直す」の機械 enforce。人間の手順としてのみ
# 存在していたため、2026-09-09 にレビュアーが作り直し前の版を読み [Must] 8件中7件が
# 既に直っているコードへの指摘、という事故が実際に起きた（出所は同 rule 本文）。
#
# 判定に使うのは実体の同一性（commit SHA そのものと、対象ファイル集合の内容ハッシュ）で、
# 名前・文字列パターン・構文形では判定しない（`no-denylist-checks.md`）。fail-closed:
# 期待値の欠落（旧形式 state）・申告欠落・不一致・例外のいずれでも受領不可（rejected）にする。

RE_RECEIPT_READ_SHA = re.compile(r"^read_sha=([0-9a-fA-F]{40})\s*$", re.MULTILINE)
RE_RECEIPT_CONTENT_HASH = re.compile(r"^content_hash=([0-9a-fA-F]{64})\s*$", re.MULTILINE)
# 1行目は既存の判定行契約。申告はプロンプトで指定する2・3行目だけを読む。


def split_receipt_lines(text: str) -> list[str]:
    """LF / CRLF だけを区切りにする。単独CRや他の制御文字は検査用に残す。"""
    if not text:
        return []
    lines = text.split("\n")
    return [line[:-1] if i < len(lines) - 1 and line.endswith("\r") else line
            for i, line in enumerate(lines)]


def parse_receipt_claim(report_text: str) -> tuple[str | None, str | None]:
    """2行目の read_sha と3行目の content_hash を読む。位置ずれは欠落扱い。"""
    lines = split_receipt_lines(report_text or "")
    m_sha = RE_RECEIPT_READ_SHA.fullmatch(lines[1]) if len(lines) > 1 else None
    m_hash = RE_RECEIPT_CONTENT_HASH.fullmatch(lines[2]) if len(lines) > 2 else None
    sha = m_sha.group(1).lower() if m_sha else None
    content_hash = m_hash.group(1).lower() if m_hash else None
    return sha, content_hash


EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


@dataclass(frozen=True)
class ReceiptCheck:
    status: str  # "ok" | "rejected"
    reason: str


def check_verdict_line(report_text: str) -> ReceiptCheck:
    """1行目の形式と報告内の制御文字を検査する。検査自体の例外は受領を妨げない。"""
    try:
        lines = split_receipt_lines(report_text)
        if any((ord(c) < 32 and c != "\t") or 0x7f <= ord(c) <= 0x9f
               or c in "\u2028\u2029" for line in lines for c in line):
            return ReceiptCheck("rejected", "LF / CRLF / 水平タブ以外の制御文字を除いて出し直してください。")
        first = lines[0] if lines else ""
        if first in ("実装着手可", "設計修正要"):
            return ReceiptCheck("ok", "")
        prefix = "判定保留: "
        if first.startswith(prefix) and first[len(prefix):].strip():
            return ReceiptCheck("ok", "")
        return ReceiptCheck(
            "rejected",
            "1行目を「実装着手可」「設計修正要」「判定保留: <理由>」のいずれかにして"
            "出し直してください（保留の理由は同じ行に必要です）。",
        )
    except Exception:
        return ReceiptCheck("ok", "")


def has_overkill_section(report_text: str) -> bool:
    """本文の見出しと非空行だけを検査する。記載の正しさは自己申告で迂回可能。"""
    in_section = False
    fence = ""
    for line in split_receipt_lines(report_text)[3:]:
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            continue
        if marker:
            fence = marker[1]
            continue
        if re.fullmatch(r"={3,}\s+(?:[A-Z0-9_-]+\s+)*DONE\s+={3,}|[A-Z0-9_-]+-DONE", line.strip()):
            break
        if re.match(r"^ {0,3}#{1,6}(?:[ \t]|$)", line):
            in_section = line.rstrip(" \t") == "## 過剰の点検"
        elif in_section and line.strip():
            return True
    return False


def overkill_required(effective_prompt: str) -> bool:
    """発注時の共通前置きに必須の指示がある run だけを対象にする。"""
    if not effective_prompt:
        return False
    # 発注済みの依頼文も読むため、codex-review が出した当時の文言を使う。
    instruction = "本文に `## 過剰の点検` の見出しを独立した行で必ず置く。"
    try:
        with Path(effective_prompt).open(encoding="utf-8") as prompt:
            for line in prompt:
                if line.startswith("今回のレビュー: "):
                    break  # 以降は巡ごとの補足と依頼者が渡した本文
                if line.startswith(instruction):
                    return True
    except (OSError, UnicodeError):
        pass  # 前置きを確認できない履歴は従来の受領条件で照合する
    return False


def check_receipt(
    expected_head_sha: str, expected_content_hash: str, report_text: str, *, effective_prompt: str = "",
) -> ReceiptCheck:
    """レビュー本文が申告した「読んだ版」を、発注時に固定した値と機械で突合する。

    SHA・内容ハッシュは欠落・不一致・例外で rejected（従来の fail-closed）。
    一致した報告には1行目の形式検査も行い、その検査だけの例外は fail-open とする。
    発注時の前置きで過剰の点検を要求した run は、有効な本文行がないと rejected。
    """
    try:
        if not expected_head_sha or not expected_content_hash:
            missing = "、".join(name for name, value in (
                ("head_sha", expected_head_sha), ("content_hash", expected_content_hash),
            ) if not value)
            return ReceiptCheck(
                "rejected",
                f"停止。レビューの発注記録に版がありません（不足: {missing}）。"
                "CODEX_REVIEW_NO_GATE を外して取り直してください。",
            )
        if expected_content_hash.lower() == EMPTY_SHA256:
            return ReceiptCheck("rejected", "照合不能: 発注時の content_hash が空入力の値です（計算失敗または旧形式 state）。再発注してください。")
        claimed_sha, claimed_hash = parse_receipt_claim(report_text)
        if claimed_sha is None or claimed_hash is None:
            lines = split_receipt_lines(report_text or "")
            previews = [
                "".join(c if c.isprintable() else " " for c in lines[i][:60])
                if len(lines) > i else "（行なし）"
                for i in (1, 2)
            ]
            return ReceiptCheck(
                "rejected",
                "2行目=read_sha= / 3行目=content_hash= の申告がありません。"
                f" 実際の2行目: {previews[0]} / 実際の3行目: {previews[1]}",
            )
        if claimed_hash == EMPTY_SHA256:
            return ReceiptCheck("rejected", "照合不能: 申告された content_hash が空入力の値です（計算失敗）。")
        if claimed_sha != expected_head_sha.lower():
            return ReceiptCheck(
                "rejected",
                f"read_sha が発注時の値と不一致です（申告={claimed_sha} 期待={expected_head_sha}）。",
            )
        if claimed_hash != expected_content_hash.lower():
            return ReceiptCheck(
                "rejected",
                f"content_hash が発注時の値と不一致です（申告={claimed_hash} 期待={expected_content_hash}）。",
            )
        verdict = check_verdict_line(report_text)
        if verdict.status == "rejected":
            return verdict
        if overkill_required(effective_prompt) and not has_overkill_section(report_text):
            return ReceiptCheck("rejected", "本文に `## 過剰の点検` の見出しと空でない行を書いて出し直してください。")
        return ReceiptCheck("ok", "受領可: read_sha/content_hash が発注時の値と一致しました。")
    except Exception as e:  # fail-closed: 想定外の例外も受領不可にする
        return ReceiptCheck("rejected", f"照合不能: {e}")


# content_hash の「唯一の正」となるシェルレシピ。発注側（round_gate.py の `git_content_hash`）と
# 申告側（レビュアーのサンドボックス。プロンプトへ `recipe` サブコマンドの出力をそのまま埋め込む）が
# **文字列として同一のコマンドを実行する**ことで、Python 側と shell 側で別々に手順を実装したことに
# よる食い違いを構造的に無くす（2026-09-21 tacchi レビュー2巡目 [Must]2: 手順が二重管理になり
# `content_hash_from_texts` の連結順 swap・`-uall` 脱落・`git diff HEAD`→`git diff` のいずれの
# 変異も検出できなかった指摘への対応）。
#
# 各要素:
# - `git rev-parse HEAD`: 成功時の入力を必ず非空にし、対象の HEAD を含める。
# - `git status --porcelain -uall`: 追跡ファイルの状態変化（add/削除/リネーム含む）と、
#   未追跡ファイルの**存在**をパスの一覧として拾う（中身は拾わない）。
# - `git diff HEAD`: 追跡ファイルの**内容差分**（ステージ済み・未ステージ双方、HEAD との差分）。
# - `git ls-files -o --exclude-standard -z | xargs -0 -r git hash-object`: 未追跡ファイルの
#   **中身**を git blob ハッシュ（追加ファイルの中身が変わっても `git status`/`git diff HEAD` の
#   どちらにも出ない＝未追跡ファイルの中身の取りこぼしへの対処。2026-09-21 [Must]3①）。
#   index には触れない（`git add` しない）。`-r`（GNU xargs 互換。macOS xargs は既定で
#   空入力なら実行しないため実害はないが、Linux 実行系でも空入力時に `git hash-object` を
#   引数なしで起動して標準入力待ちに陥らないよう明示する）。
# - `shasum -a 256`: 生バイトのまま sha256 する（Python 側の `subprocess.run(text=True)` は
#   universal newlines で `\r\n`→`\n` を畳むため、CRLF を含む差分でこの手順と食い違っていた
#   ＝2026-09-21 [Must]1）。この手順を Python 側でも `/bin/sh -c` へそのまま渡して実行するため、
#   Python 側は生バイトの解釈を一切行わない。
#
# 既知の対象外（意図的な仕様。2026-09-21 [Must]3②③）:
# - `.gitignore` 対象のファイルは検出しない（`--exclude-standard` の定義どおり。無視ファイルの
#   中身は差分の対象外という通常の git の意味論に従う）
# - submodule 内部の未コミット差分は検出しない（親の `git diff HEAD` は submodule を
#   `Subproject commit <sha>` の1行としてしか扱わないため）。submodule のコミット自体が
#   変われば通常どおり検出される
# && は個別の git、pipefail は内外のパイプの失敗を伝播する。
# 成功するまで出力を保留するため、失敗した部分入力のハッシュを表示しない。
CONTENT_HASH_RECIPE = (
    "bash -o pipefail -c '"
    'hash=$( { git rev-parse HEAD && git status --porcelain -uall && git diff HEAD && '
    'git ls-files -o --exclude-standard -z | xargs -0 -r git hash-object; } '
    '| shasum -a 256) && echo "${hash%% *}"'
    "'"
)


# ---------------------------------------------------------------------------
# 台帳（state dir）
# ---------------------------------------------------------------------------


def read_state_file(path: Path, *, strict: bool = False) -> dict[str, str]:
    """1行1キー形式の state ファイルを dict にする。壊れた行は無視する。"""
    out: dict[str, str] = {}
    try:
        text = path.read_text()
    except OSError:
        if strict:
            raise
        return out
    for line in text.splitlines():
        if "=" not in line:
            continue
        k, _, v = line.partition("=")
        out[k] = v
    return out


def ledger_head_shas_for_target(
    state_dir: Path, target_key: str, *, kind_label: str | None = None,
) -> list[tuple[float, str]]:
    """state dir を走査し、target に一致する state ファイルの (started_at, head_sha) を
    started_at 昇順で返す（head_sha 未記録のエントリは除外＝v2 以前の state）。
    """
    entries: list[tuple[float, str]] = []
    if kind_label is None and not state_dir.is_dir():
        return entries
    # 種別指定時だけ読み取り失敗を伝播する。総上限側の既存の読み方は維持する。
    paths = (state_dir.glob("*.state") if kind_label is None else
             (p for p in state_dir.iterdir() if p.name.endswith(".state")))
    for p in sorted(paths):
        d = read_state_file(p, strict=kind_label is not None)
        if d.get("review_target") != target_key:
            continue
        if kind_label is not None:
            recorded_kind = d.get("kind_label", "コード")
            if recorded_kind not in ("設計", "コード"):
                raise ValueError(f"種別を数えられません: {p}")
            if recorded_kind != kind_label:
                continue
        head = d.get("head_sha")
        if not head:
            continue
        try:
            started = float(d.get("started_at", "0"))
        except ValueError:
            started = 0.0
        entries.append((started, head))
    entries.sort(key=lambda t: t[0])
    return entries


def ledger_own_round(
    state_dir: Path, target_key: str, head_sha: str, *, kind_label: str | None = None,
) -> int:
    """この HEAD で発注したら何巡目になるか（同一 HEAD の既存発注があればその巡、無ければ新規=len+1）。"""
    distinct: list[str] = []
    for _started, head in ledger_head_shas_for_target(state_dir, target_key, kind_label=kind_label):
        if head not in distinct:
            distinct.append(head)
    if head_sha in distinct:
        return distinct.index(head_sha) + 1
    return len(distinct) + 1


def missing_preview_checks(prompt: str, round_no: int) -> list[str]:
    """節と項目の有無だけを検査する。自己申告・迂回可能で、内容の正しさは見ない。"""
    required = ["突き合わせ", "出所の付記"]
    if round_no >= 2:
        required.append("直し残しの検索")
    sections: list[set[str]] = []
    current: set[str] | None = None
    for line in prompt.splitlines():
        if line.startswith("点検:") or re.fullmatch(r"## 点検\s*", line):
            current = set()
            sections.append(current)
        elif re.match(r"#{1,6}\s", line):
            current = None
        elif current is not None:
            for item in required:
                prefix = f"- {item}:"
                if line.startswith(prefix) and line[len(prefix):].strip():
                    current.add(item)
    # 別々の節の断片は合算しない。完全な節が1つあれば受理する。
    best = max(sections, key=lambda section: len(section), default=set())
    return [item for item in required if item not in best]


def canonical_resolution(state_dir: Path, run_id: str) -> str:
    matches = [p.stem for p in state_dir.glob("*.state") if p.stem.lower() == run_id.lower()]
    return matches[0] if len(matches) == 1 else ""


def resolution_check(state_dir: Path, run_id: str, workdir: str, current: Path | None = None) -> bool:
    # 自己申告。新論点は検出できず、同時発注はロックしないため同じ例外を使える。
    if not re.fullmatch(r"[A-Za-z0-9_:-][A-Za-z0-9_.:-]{0,159}", run_id):
        return False
    try:
        run_id = canonical_resolution(state_dir, run_id)
        if not run_id:
            return False
        d = read_state_file(state_dir / f"{run_id}.state")
        if not d.get("review_target") or not workdir or not d.get("workdir"):
            return False
        if normalize_workdir(d["workdir"]) != normalize_workdir(workdir):
            return False
        with (state_dir / f"{run_id}.report").open(newline="") as report_file:
            report = report_file.read()
        if report.splitlines()[0].strip() != "設計修正要" or check_receipt(
            d.get("head_sha", ""), d.get("content_hash", ""), report,
            effective_prompt=d.get("effective_prompt", ""),
        ).status != "ok":
            return False
        uses = [p for p in state_dir.glob("*.state") if canonical_resolution(state_dir, read_state_file(p).get("resolves", "")) == run_id]
        if current is None:
            return not uses
        return bool(uses) and current == min(uses, key=lambda p: (read_state_file(p).get("started_at", ""), p.name))
    except (OSError, UnicodeError, IndexError, ValueError):
        return False


def same_head_dispatch_count(state_dir: Path, target_key: str, head_sha: str) -> int:
    """同一 target × 同一 HEAD（＝同一巡）に対する既存の発注本数（state ファイル数）。

    「同一 target × 同一 HEAD は同一巡に束ねる」（design §1）こと自体は変えない。ここは
    その**同一巡の中で何本まで発注してよいか**という別の不変条件（review-round-cap.md
    「確定した集合へ出すぶんは1巡」＝通常はレビュアー集合2本程度）を守るための独立カウント。
    束ね判定を変えると total_round の計算まで壊れるため、意図的に別関数にしてある。
    """
    count = 0
    if not state_dir.is_dir() or not head_sha:
        return count
    for p in state_dir.glob("*.state"):
        d = read_state_file(p)
        if d.get("review_target") == target_key and d.get("head_sha") == head_sha:
            if dispatch_produced_nothing(d) or resolution_check(state_dir, d.get("resolves", ""), d.get("workdir", ""), p):
                continue
            count += 1
    return count


def dispatch_produced_nothing(d: dict[str, str]) -> bool:
    """その発注が「1文字も返さずに終わった」＝レビューが実行されなかったか。

    数えるのは**レビューが実行された回数**であって発注を試みた回数ではない。外部モデルの
    容量エラーや起動失敗（PATH 不備等）で codex が即死すると report が空のまま state だけ
    残る。これを上限に数えると、外部が不調な日は空振りだけで上限を食いつぶし、
    **レビューを一切通せなくなる**（2026-08-31 実測: 容量エラー2本 + 起動失敗1本で上限到達）。

    「数えない」と判定するのは次の**両方**が成り立つときだけ:

    1. report が存在しない、または 0 バイト
    2. その発注のプロセスが既に生きていない

    **実行中（プロセス生存）は report 未生成でも数える**。ここを数えないと、並行に
    無制限へ発注できる抜け道になる。

    判定できないものは**数える側（厳しい側）へ倒す**: pid / report が state に無い旧形式、
    pid が数値でない、`os.kill` が PermissionError を返す（＝別ユーザーの生存プロセス）。
    PID 再利用で「死んでいるのに生きている」と誤判定した場合も数える側に倒れるため、
    誤りは常に上限を厳しくする方向にしか働かない。
    """
    report = d.get("report", "")
    if not report:
        return False  # 報告先が分からない＝判定不能。数える
    try:
        if Path(report).stat().st_size > 0:
            return False  # 出力がある＝レビューは成立した
    except OSError:
        pass  # 存在しない＝空と同じ扱い
    pid_raw = d.get("pid", "")
    if not pid_raw.isdigit():
        return False  # pid 不明＝判定不能。数える
    try:
        os.kill(int(pid_raw), 0)
    except ProcessLookupError:
        return True  # 死んでいて出力なし＝レビュー不成立
    except OSError:
        return False  # PermissionError 等は生存とみなす
    return False  # 生存中


def normalize_workdir(workdir: str) -> str:
    """末尾スラッシュ・`.`/`..`・symlink 経由の差で同一 workdir が別物に見えるのを防ぐ
    （none: 上限の回避経路）。`os.path.realpath` で symlink・相対要素を解決してから
    正規化する（`normpath` だけでは symlink 先が実体と同一でも別パス扱いになる）。
    実在しないパス（テストの仮想 workdir 等）は realpath がそのまま返すため normpath へフォールバックする。
    """
    if not workdir:
        return workdir
    return os.path.realpath(workdir)


def none_dispatch_count(state_dir: Path, workdir: str) -> int:
    """同一 workdir の none: 発注の累計件数（workdir は正規化して比較する）。"""
    count = 0
    if not state_dir.is_dir():
        return count
    target_workdir = normalize_workdir(workdir)
    for p in state_dir.glob("*.state"):
        d = read_state_file(p)
        if normalize_workdir(d.get("workdir", "")) != target_workdir:
            continue
        rt = d.get("review_target", "")
        if rt.startswith("none:") and not resolution_check(state_dir, d.get("resolves", ""), d.get("workdir", ""), p):
            count += 1
    return count


# ---------------------------------------------------------------------------
# 前身チェーンの合算 / 総巡数
# ---------------------------------------------------------------------------
#
# 種別ごとのdistinct HEADを数え、旧承認Nは保存済み種別と同種実績で検証する。

def ledger_own_round_for_predecessor(state_dir: Path, target_key: str, *, kind_label: str | None = "コード") -> int:
    """target が過去に消化した巡数（台帳のみ。distinct HEAD 数。新規 HEAD の加算はしない）。"""
    distinct: list[str] = []
    for _started, head in ledger_head_shas_for_target(state_dir, target_key, kind_label=kind_label):
        if head not in distinct:
            distinct.append(head)
    return len(distinct)


class _UnsupportedApproval(Indeterminate):
    """Saved approval evidence cannot support kind-specific counting."""


def _selected_rounds(target, state_dir, fetch_body, env_predecessors=None,
                     pending_new_head=None, *, kind_label="コード", **kwargs):
    try:
        return _target_total_rounds(target, state_dir, fetch_body, env_predecessors,
                                    pending_new_head, kind_label=kind_label, **kwargs), False
    except _UnsupportedApproval:
        # Restart the entire chain: never mix legacy and kind-specific nodes.
        return _target_total_rounds(target, state_dir, fetch_body, env_predecessors,
                                    pending_new_head, kind_label=None), True


def target_total_rounds(target, state_dir, fetch_body, env_predecessors=None,
                        pending_new_head=None, *, kind_label="コード", **kwargs) -> int:
    return _selected_rounds(target, state_dir, fetch_body, env_predecessors,
                            pending_new_head, kind_label=kind_label, **kwargs)[0]


def _target_total_rounds(
    target: Target,
    state_dir: Path,
    fetch_body,
    env_predecessors: list[Target] | None = None,
    pending_new_head: str | None = None,
    *,
    kind_label: str | None = "コード",
    _validate_approvals: bool = True,
    _visited: set[str] | None = None,
    _depth: int = 0,
) -> int:
    """target が消化した（または、これから消化しようとしている）総巡数を返す。

    - `pending_new_head` は depth 0（今まさにゲート判定している target 自身）にのみ渡す。
      その HEAD が台帳に無ければ「これから発注される1巡」として +1 する。同一 HEAD が既に
      台帳にあれば束ねて加算しない（同一 target × 同一 HEAD は同一巡）。
    - 前身は ①env_predecessors（depth 0 の target にのみ適用） ②本文の継承行（PR番号のみ）の
      和集合を辿る。孫以降は本文の継承行のみで辿る。循環・深さ5超は Indeterminate。
    """
    if kind_label not in (None, "設計", "コード"):
        raise Indeterminate("不正なレビュー種別です")
    visited = _visited if _visited is not None else set()
    key = target.key()
    if key in visited:
        raise Indeterminate(f"判定不能: 継承チェーンが循環しています（{key}）")
    if _depth > MAX_CHAIN_DEPTH:
        raise Indeterminate("判定不能: 継承チェーンが深すぎます（5超）")
    visited.add(key)

    body = fetch_body(target)

    if kind_label is None:
        # Keep trust-boundary failures even when approval evidence is incomplete.
        ledger_head_shas_for_target(state_dir, key, kind_label="コード")
    own_count = ledger_own_round_for_predecessor(state_dir, key, kind_label=kind_label)
    if pending_new_head is not None:
        heads = [h for _s, h in ledger_head_shas_for_target(state_dir, key, kind_label=kind_label)]
        distinct: list[str] = []
        for h in heads:
            if h not in distinct:
                distinct.append(h)
        own_count = len(distinct) if pending_new_head in distinct else len(distinct) + 1

    predecessors: list[Target] = list(env_predecessors or []) if _depth == 0 else []
    for n in parse_inherited_pr_numbers(body):
        predecessors.append(Target(kind="pr", owner=target.owner, repo=target.repo, number=n))

    pred_total = 0
    for pred in predecessors:
        pred_total += _target_total_rounds(
            pred, state_dir, fetch_body, None, None, kind_label=kind_label,
            _validate_approvals=_validate_approvals, _visited=visited, _depth=_depth + 1
        )

    ledger_total = own_count + pred_total
    if kind_label is None:
        return max(ledger_total, body_own_round(body))
    if _validate_approvals:
        for n in sorted(set(parse_approval_rounds(body))):
            kinds = set()
            for path in sorted(state_dir.glob("*.state")):
                saved = read_state_file(path, strict=True)
                if saved.get("review_target") != key:
                    continue
                recorded = saved.get("round", "")
                kind = saved.get("kind_label", "コード")
                if kind not in ("設計", "コード"):
                    raise Indeterminate(f"{key}: 保存済み種別が不正です")
                if not re.fullmatch(r"[0-9]+", recorded) or int(recorded) < 1:
                    raise _UnsupportedApproval(f"{key}: 承認N={n}の保存済みroundが不正です")
                if int(recorded) == n:
                    if not saved.get("head_sha"):
                        raise _UnsupportedApproval(f"{key}: 承認N={n}の候補HEADがありません")
                    kinds.add(kind)
            # An approval for the next dispatch cannot have a saved round=N
            # yet. Attribute only that one new HEAD to the requested kind;
            # never use pending work to repair deficient existing evidence.
            if (not kinds and pending_new_head is not None
                    and pending_new_head not in distinct
                    and 3 <= n <= 5 and ledger_total == n):
                continue
            if len(kinds) != 1:
                raise _UnsupportedApproval(f"{key}: 承認N={n}を一意に帰属できません（候補種別{len(kinds)}）")
            attributed = next(iter(kinds))
            completed = _target_total_rounds(
                target, state_dir, fetch_body, env_predecessors, None,
                kind_label=attributed, _validate_approvals=False,
            )
            if completed < n:
                raise _UnsupportedApproval(f"{key}: 承認N={n}の{attributed}実績{completed}が不足しています")
    return ledger_total


# ---------------------------------------------------------------------------
# 判定
# ---------------------------------------------------------------------------


@dataclass
class Decision:
    status: str  # "pass" | "blocked" | "indeterminate"
    exit_code: int
    total_round: int
    message: str


def decide(total_for_decision: int, body: str, prerelease_context: dict | None = None) -> Decision:
    if total_for_decision <= 2:
        return Decision("pass", EXIT_PASS, total_for_decision, f"巡{total_for_decision}: 通過")

    if 3 <= total_for_decision <= MAX_REVIEW_ROUNDS and prerelease_context:
        cap = prerelease_context['record']['total_cap']
        if total_for_decision <= cap:
            return Decision("pass", EXIT_PASS, total_for_decision, f"巡{total_for_decision}: 公開前のPJ裁定で通過")
    if total_for_decision <= MAX_REVIEW_ROUNDS:
        approvals = parse_approval_rounds(body)
        cap = parse_total_cap(body)
        if not approvals:
            return Decision(
                "blocked",
                EXIT_BLOCKED,
                total_for_decision,
                f"巡{total_for_decision}: 承認行（巡Nの人間承認）が本文に必要です",
            )
        if cap is None or total_for_decision > cap:
            return Decision(
                "blocked",
                EXIT_BLOCKED,
                total_for_decision,
                f"巡{total_for_decision}: 承認済み総上限（{cap}）を超えています",
            )
        return Decision(
            "pass", EXIT_PASS, total_for_decision, f"巡{total_for_decision}: 承認済み（総上限{cap}）で通過"
        )

    # 上限超過は本文の内容にかかわらず停止する。
    return Decision(
        "blocked",
        EXIT_BLOCKED,
        total_for_decision,
        f"巡{total_for_decision}: 上限{MAX_REVIEW_ROUNDS}巡を超えています。縮小して入れる／切り出す（本人裁定の切り出し行で0巡から）／撤回のどれかを人間が決めてください（4巡目は出しません）",
    )


# ---------------------------------------------------------------------------
# 巡行の書式（design §3・§4。純粋関数）
# ---------------------------------------------------------------------------

ROUND_ROW_HEADER = "| 巡 | 種別 | 発注日時 | 対象 SHA | レビュアー | 実測入力トークン | 族タグ |"
ROUND_ROW_SEP = "|---|---|---|---|---|---|---|"
ROUND_SECTION_TITLE = "## 巡の履歴"
MEASURING_PLACEHOLDER = "計測中"


def render_round_row(
    round_no: int,
    kind: str,
    dt_iso: str,
    sha7: str,
    reviewer: str,
    tokens: str = MEASURING_PLACEHOLDER,
    family_tag: str = "-",
) -> str:
    return f"| {round_no} | {kind} | {dt_iso} | {sha7} | {reviewer} | {tokens} | {family_tag} |"


def render_inherit_line(pred_pr: int, design_k: int, code_m: int) -> str:
    return f"前身 PR #{pred_pr} で 設計{design_k}巡・コード{code_m}巡 消化済み（継承）。"


def append_round_row(body: str, row: str) -> str:
    """本文の「## 巡の履歴」セクション末尾に巡行を差し込む。セクションが無ければ末尾に新設する。

    差し込みは「セクション末尾」＝次の `## ` 見出し（または本文末尾）の直前。既存の表があれば
    そのすぐ下に追記し、無ければヘッダ+セパレータごと新設する。
    """
    lines = body.splitlines()
    title_idx = None
    for i, line in enumerate(lines):
        if line.strip() == ROUND_SECTION_TITLE:
            title_idx = i
            break

    if title_idx is None:
        # セクションが無い: 末尾に新設する
        new_section = [
            "",
            ROUND_SECTION_TITLE,
            "",
            ROUND_ROW_HEADER,
            ROUND_ROW_SEP,
            row,
        ]
        return body.rstrip("\n") + "\n" + "\n".join(new_section) + "\n"

    # セクション末尾（次の "## " 見出しの直前 or 本文末尾）を探す
    end_idx = len(lines)
    for i in range(title_idx + 1, len(lines)):
        if lines[i].startswith("## "):
            end_idx = i
            break

    # そのセクション内に表があるかを確認する
    has_table = any(
        lines[i].strip() == ROUND_ROW_HEADER for i in range(title_idx, end_idx)
    )

    insert_at = end_idx
    # 末尾の空行の直前に差し込む（見出し直前の空行を保つ）
    while insert_at > title_idx + 1 and lines[insert_at - 1].strip() == "":
        insert_at -= 1

    new_lines = list(lines)
    if has_table:
        new_lines[insert_at:insert_at] = [row]
    else:
        new_lines[insert_at:insert_at] = ["", ROUND_ROW_HEADER, ROUND_ROW_SEP, row]
    return "\n".join(new_lines) + ("\n" if body.endswith("\n") else "")


def row_present(body: str, row: str) -> bool:
    """PATCH 前後で自分の追記行が本文に実在するかを確認する（同時編集の上書き消失対策）。"""
    return row in body


def backfill_measuring_row(body: str, round_no: int, tokens_value: str) -> tuple[str, bool]:
    """「計測中」のままの巡行を実測値へ置換する。対象行が見つかれば (新本文, True)、
    見つからなければ (元本文, False)。
    """
    pattern = re.compile(
        rf"^\|\s*{re.escape(str(round_no))}\s*\|(.*)\|\s*{re.escape(MEASURING_PLACEHOLDER)}\s*\|(.*)\|$",
        re.MULTILINE,
    )
    m = pattern.search(body)
    if not m:
        return body, False
    old_row = m.group(0)
    new_row = old_row.replace(MEASURING_PLACEHOLDER, tokens_value, 1)
    return body[: m.start()] + new_row + body[m.end() :], True


# ---------------------------------------------------------------------------
# トークン backfill 突合（design §5。純粋関数 + 薄い I/O ラッパー）
# ---------------------------------------------------------------------------

RE_SESSION_ID = re.compile(r"^session id: ([0-9a-zA-Z-]+)\s*$", re.MULTILINE)
RE_TOTAL_TOKEN_USAGE = re.compile(r'"total_token_usage":\s*(\{[^}]*\})')


def extract_session_id(log_text: str) -> str | None:
    m = RE_SESSION_ID.search(log_text or "")
    return m.group(1) if m else None


def find_rollout_jsonl(sessions_dir: Path, session_id: str) -> Path | None:
    if not session_id:
        return None
    for root in (sessions_dir, sessions_dir.parent / "archived_sessions"):
        matches = sorted(root.glob(f"**/rollout-*{session_id}*.jsonl"))
        if matches:
            return matches[0]
    return None


def extract_total_tokens_from_jsonl(text: str) -> int | None:
    """jsonl 本文中の最後の total_token_usage.total_tokens を返す（そのセッションの最終累計）。"""
    last = None
    for m in RE_TOTAL_TOKEN_USAGE.finditer(text or ""):
        try:
            obj = json.loads(m.group(1))
        except json.JSONDecodeError:
            continue
        if "total_tokens" in obj:
            last = obj["total_tokens"]
    return last


def compute_backfill_value(log_text: str, sessions_dir: Path) -> tuple[str, str]:
    """(tokens_value_str, note) を返す。取得できなければ `計測不能: <理由>` を tokens_value に入れる。"""
    session_id = extract_session_id(log_text)
    if not session_id:
        return "計測不能: session id を log から取得できません", "no_session_id"
    jsonl_path = find_rollout_jsonl(sessions_dir, session_id)
    if jsonl_path is None:
        return f"計測不能: rollout jsonl が見つかりません（session {session_id}）", "no_jsonl"
    try:
        text = jsonl_path.read_text()
    except OSError as e:
        return f"計測不能: rollout jsonl を読めません（{e}）", "read_error"
    tokens = extract_total_tokens_from_jsonl(text)
    if tokens is None:
        return f"計測不能: rollout jsonl にトークン数がありません（session {session_id}）", "no_token_field"
    return str(tokens), "ok"


# ---------------------------------------------------------------------------
# I/O（gh / git）— テスト対象外。main() からのみ使う
# ---------------------------------------------------------------------------


def git_head_sha(workdir: str) -> str:
    try:
        out = subprocess.run(
            ["git", "-C", workdir, "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Indeterminate(f"判定不能: git rev-parse に失敗しました（{e}）") from e
    if out.returncode != 0:
        raise Indeterminate(f"判定不能: git rev-parse HEAD が失敗しました: {out.stderr.strip()}")
    return out.stdout.strip()


def git_remote_repo(workdir: str) -> tuple[str, str] | None:
    """workdir の origin から owner/repo を返す。git 管理外・remote 無しは None。"""
    try:
        out = subprocess.run(
            ["git", "-C", workdir, "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    url = out.stdout.strip()
    # git@github.com:owner/repo.git / https://github.com/owner/repo.git / https://github.com/owner/repo
    m = re.search(r"github\.com[:/]([^/]+)/([^/.]+?)(?:\.git)?$", url)
    if not m:
        return None
    return m.group(1), m.group(2)


RE_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")


def git_content_hash(workdir: str) -> str:
    """`CONTENT_HASH_RECIPE` を workdir で実行し、内容ハッシュ（sha256）を取得する。

    レビュアーのサンドボックス側にも**文字列として同一の** `CONTENT_HASH_RECIPE` を実行させ、
    申告値と突合する（`bin/codex-review` が `python3 round_gate.py recipe` の出力をそのまま
    プロンプトへ埋め込む）。ここで Python 側が生バイトのまま `/bin/sh -c` へ丸投げすることで、
    `subprocess.run(text=True)` の universal newlines（CRLF→LF）や、Python 側だけ別ロジックで
    手順を再実装したことによる二重管理の食い違いを構造的に無くす（2026-09-21 レビュー[Must]1/2）。
    """
    try:
        out = subprocess.run(
            ["/bin/sh", "-c", CONTENT_HASH_RECIPE],
            cwd=workdir,
            capture_output=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Indeterminate(f"判定不能: content_hash の計算に失敗しました（{e}）") from e
    if out.returncode != 0:
        raise Indeterminate(
            f"判定不能: content_hash の計算に失敗しました (rc={out.returncode}) "
            f"stderr={out.stderr!r}"
        )
    try:
        value = out.stdout.decode("ascii").strip()
    except UnicodeDecodeError as e:
        raise Indeterminate(f"判定不能: content_hash の出力が ASCII として読めません（{e}）") from e
    if value == EMPTY_SHA256:
        raise Indeterminate("判定不能: content_hash が空入力の値です（計算失敗）")
    if not RE_SHA256_HEX.match(value):
        raise Indeterminate(f"判定不能: content_hash の出力が sha256 の形式ではありません: {value!r}")
    return value


def gh_fetch_body(target: Target) -> str:
    cmd = [
        "gh",
        target.kind,
        "view",
        str(target.number),
        "-R",
        target.repo_slug(),
        "--json",
        "body",
        "-q",
        ".body",
    ]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Indeterminate(f"判定不能: gh {target.kind} view に失敗しました（{e}）") from e
    if out.returncode != 0:
        raise Indeterminate(
            f"判定不能: gh {target.kind} view #{target.number} が失敗しました: {out.stderr.strip()}"
        )
    return out.stdout


def gh_patch_body(target: Target, new_body: str) -> None:
    """PR/issue の本文を丸ごと置換する（gh api PATCH）。呼び出し側が read-modify-write する。"""
    resource = "pulls" if target.kind == "pr" else "issues"
    cmd = [
        "gh",
        "api",
        f"repos/{target.repo_slug()}/{resource}/{target.number}",
        "-X",
        "PATCH",
        "--input",
        "-",
    ]
    payload = json.dumps({"body": new_body})
    try:
        out = subprocess.run(cmd, input=payload, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"gh api PATCH に失敗しました（{e}）") from e
    if out.returncode != 0:
        raise RuntimeError(f"gh api PATCH #{target.number} が失敗しました: {out.stderr.strip()}")


def gh_edit_body_with_row(target: Target, row: str, fetch_body=gh_fetch_body, patch_body=gh_patch_body) -> bool:
    """read-modify-write で巡行を1本追記する。PATCH 後に自分の行が実在するか確認する。"""
    body = fetch_body(target)
    new_body = append_round_row(body, row)
    patch_body(target, new_body)
    confirm = fetch_body(target)
    return row_present(confirm, row)


def retry_pending_backfills(
    state_dir: Path,
    target: Target,
    sessions_dir: Path,
    fetch_body=gh_fetch_body,
    patch_body=gh_patch_body,
) -> list[dict]:
    """target 向けの state のうち、round 記録済みで未 backfill のものを探し、ログから
    トークン数が取得できればいま本文へ反映する（design §4「前行が計測中なら retry」）。
    """
    results: list[dict] = []
    if not state_dir.is_dir():
        return results
    for p in sorted(state_dir.glob("*.state")):
        d = read_state_file(p)
        if d.get("review_target") != target.key():
            continue
        if d.get("backfilled") == "1":
            continue
        round_no = d.get("round")
        log_path = d.get("log")
        if not round_no or not log_path:
            continue
        try:
            log_text = Path(log_path).read_text()
        except OSError:
            continue
        tokens_value, note = compute_backfill_value(log_text, sessions_dir)
        if note != "ok":
            continue  # まだ計測不能。次回に持ち越す
        body = fetch_body(target)
        new_body, found = backfill_measuring_row(body, int(round_no), tokens_value)
        if found:
            patch_body(target, new_body)
            with p.open("a") as fh:
                fh.write("backfilled=1\n")
        results.append({"run_id": p.stem, "round": round_no, "found": found, "tokens": tokens_value})
    return results


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


DEFAULT_STATE_DIR = os.environ.get("CODEX_WATCH_DIR", str(Path.home() / ".codex-watch"))
DEFAULT_SESSIONS_DIR = str(Path.home() / ".codex" / "sessions")


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="codex-review 巡数ゲート")
    sub = p.add_subparsers(dest="cmd", required=True)

    gate = sub.add_parser("gate", help="判定のみ行う（副作用なし）")
    gate.add_argument("--target", default=os.environ.get("REVIEW_TARGET", ""))
    gate.add_argument("--workdir", required=True)
    gate.add_argument("--state-dir", default=DEFAULT_STATE_DIR)
    gate.add_argument("--predecessor", default=os.environ.get("REVIEW_PREDECESSOR", ""))
    gate.add_argument("--no-gate-reason", default=os.environ.get("CODEX_REVIEW_NO_GATE", ""))
    gate.add_argument("--goal-cut", default=os.environ.get("REVIEW_GOAL_CUT", ""))
    gate.add_argument(
        "--mandatory-gate",
        default=os.environ.get("REVIEW_MANDATORY_GATE", ""),
        help="goal-cut が0でも発注を認める必須ゲート名（review.md が名指しするものに限る）",
    )
    gate.add_argument("--prerelease-record", default=os.environ.get("REVIEW_PRERELEASE_RECORD", ""))
    gate.add_argument("--kind-label", default=os.environ.get("CODEX_REVIEW_KIND_LABEL", ""))
    gate.add_argument("--snapshot", default="")
    gate.add_argument("--reserve-run-id", default="")
    gate.add_argument("--json", action="store_true")

    record = sub.add_parser("record", help="gate 通過後、巡行を本文へ追記する")
    record.add_argument("--state-file", required=True)
    record.add_argument("--sessions-dir", default=DEFAULT_SESSIONS_DIR)
    record.add_argument("--json", action="store_true")

    backfill = sub.add_parser("backfill", help="単一 run のトークン実測値を backfill する")
    backfill.add_argument("--state-file", required=True)
    backfill.add_argument("--sessions-dir", default=DEFAULT_SESSIONS_DIR)
    backfill.add_argument("--json", action="store_true")

    content_hash = sub.add_parser("content-hash", help="workdir の内容ハッシュ（未コミット差分込み）を計算する")
    content_hash.add_argument("--workdir", required=True)

    receipt = sub.add_parser("receipt", help="レビュー受領時に read_sha/content_hash を機械照合する")
    receipt.add_argument("--state-file", required=True)
    receipt.add_argument("--report", required=True)
    receipt.add_argument("--json", action="store_true")

    sub.add_parser("recipe", help="content_hash の唯一の正となるシェルレシピを1行で出力する")

    return p


def parse_predecessor_env(raw: str) -> list[Target]:
    out: list[Target] = []
    for chunk in (raw or "").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        out.append(parse_target(chunk))
    return out


def run_gate(
    target_raw: str,
    workdir: str,
    state_dir: Path,
    predecessor_env_raw: str,
    no_gate_reason: str,
    fetch_body=gh_fetch_body,
    goal_cut: str = "",
    mandatory_gate: str = "",
    prerelease_record: str = "",
    kind_label: str = "",
    resolves: str = "",
) -> dict:
    """判定のみを行い、副作用（body 追記・state 書込）は行わない。呼び出し側（bash）が
    exit code を見て dispatch の可否を決め、通過時に record を別途呼ぶ。

    `goal_cut`（REVIEW_GOAL_CUT）は review.md 入口条件⑥の機械 enforce。実発注（pr:/issue:）
    にのみ必須で、`none:` ターゲットと `CODEX_REVIEW_NO_GATE` bypass は対象外（後者は値を
    そのまま戻り値へ含め state に残せるようにする）。

    ただし「1行であること」（state への行注入防止）は bypass・none: を含めて常に適用する。
    これは goal-cut の内容要件（review.md ⑥）ではなく state ファイル形式そのものの安全条件
    なので、内容検査を迂回できる bypass でも迂回させない（2026-09-03 codex レビュー Must1）。
    """
    goal_cut_value = goal_cut or ""
    mandatory_gate_value, mandatory_gate_error = check_mandatory_gate(mandatory_gate)
    if mandatory_gate_error:
        # 不正な値は「未指定」に倒さず即 blocked にする（typo が黙って通常ゲートへ落ちると、
        # 使ったつもりの例外が効かないまま 0 で止まり、原因が読めなくなる）。
        return {
            "status": "blocked",
            "exit_code": EXIT_BLOCKED,
            "message": mandatory_gate_error,
            "record_target": "",
            "goal_cut": goal_cut_value,
            "goal_cut_status": "blocked",
            "mandatory_gate": "",
        }
    if not is_single_line(goal_cut_value):
        return {
            "status": "blocked",
            "exit_code": EXIT_BLOCKED,
            "message": (
                f"REVIEW_GOAL_CUT に改行相当の文字を含められません（1行であること）。{GOAL_CUT_EXAMPLE}"
            ),
            "record_target": "",
            "goal_cut": goal_cut_value,
            "goal_cut_status": "blocked",
        }

    # 空白のみの理由（例: `CODEX_REVIEW_NO_GATE=" "`）は「理由必須」の実質的な迂回になるため、
    # strip 後に空なら bypass を成立させない（理由なしと同じ扱いで通常ゲートへ進む）。
    if no_gate_reason and no_gate_reason.strip() and prerelease_record:
        raise Indeterminate("公開前特例とbypassは同時利用できません")
    if no_gate_reason and no_gate_reason.strip():
        return {
            "status": "bypass",
            "exit_code": EXIT_PASS,
            "message": f"CODEX_REVIEW_NO_GATE により巡数ゲートを迂回します: {no_gate_reason}",
            "reason": no_gate_reason,
            "record_target": "bypass",
            "goal_cut": goal_cut or "",
            "goal_cut_status": "not_applicable",
        }

    if not target_raw:
        return {
            "status": "usage_error",
            "exit_code": EXIT_USAGE,
            "message": "REVIEW_TARGET が指定されていません（pr:owner/repo#N / issue:owner/repo#N / none:<理由>）",
            "record_target": "",
            "goal_cut": goal_cut or "",
            "goal_cut_status": "not_applicable",
        }

    none_reason = is_none_target(target_raw)
    if none_reason is not None:
        n = none_dispatch_count(state_dir, workdir)
        if n >= MAX_NONE_DISPATCHES and not resolution_check(state_dir, resolves, workdir):
            return {
                "status": "blocked",
                "exit_code": EXIT_BLOCKED,
                "message": f"none: 発注は同一 workdir で累計{MAX_NONE_DISPATCHES}件までです（現在{n}件）",
                "record_target": "",
                "goal_cut": goal_cut or "",
                "goal_cut_status": "not_applicable",
            }
        return {
            "status": "pass",
            "exit_code": EXIT_PASS,
            "message": f"none: 発注（{n + 1}件目）: {none_reason}",
            "none_reason": none_reason,
            "record_target": f"none:{none_reason}",
            "goal_cut": goal_cut or "",
            "goal_cut_status": "not_applicable",
        }

    target = parse_target(target_raw)

    remote = git_remote_repo(workdir)
    if remote is None:
        # git 管理外の対象は「台帳のみ・本文追記なし」モード。巡数ゲート自体は動かす
        # （リポジトリ照合はスキップ）。
        head_sha = None
    else:
        if remote != (target.owner, target.repo):
            return {
                "status": "blocked",
                "exit_code": EXIT_BLOCKED,
                "message": (
                    f"REVIEW_TARGET の repo（{target.repo_slug()}）と workdir の origin"
                    f"（{remote[0]}/{remote[1]}）が一致しません"
                ),
                "record_target": "",
                "goal_cut": goal_cut or "",
                "goal_cut_status": "not_evaluated",
            }
        head_sha = git_head_sha(workdir)

    # goal-cut ゲート（review.md 入口条件⑥）。実発注（pr:/issue:）は必須・巡数判定より前に検査する。
    goal_cut_check = check_goal_cut(goal_cut, mandatory_gate_value)
    if goal_cut_check.status == "blocked":
        return {
            "status": "blocked",
            "exit_code": EXIT_BLOCKED,
            "message": goal_cut_check.message,
            "record_target": "",
            "goal_cut": goal_cut_check.value,
            "goal_cut_status": "blocked",
            "mandatory_gate": mandatory_gate_value,
        }

    env_predecessors = parse_predecessor_env(predecessor_env_raw)
    # 束ね判定用の HEAD（git 管理外は head_sha=None のため束ねができない＝台帳のみモードで
    # 毎回新規1巡として扱う。target_total_rounds に None を渡すと own_count に加算されないため、
    # ここではダミーの一意な擬似 HEAD を都度生成しない代わりに "unmanaged" 固定値を使い、
    # 同一セッション内の複数発注は束ねない（git 管理外は既知の限界として許容する）。
    pending_head = head_sha if head_sha is not None else "unmanaged"

    # 同一巡（同一 target × 同一 HEAD）の中での発注本数の上限（review-round-cap.md
    # 「確定した集合へ出すぶんは1巡」）。束ね判定（total_round の計算）自体は変えず、
    # 束ねられた同一巡の中で無制限に発注できてしまう抜け道だけを別途塞ぐ。
    existing_same_head = same_head_dispatch_count(state_dir, target.key(), pending_head)
    if existing_same_head >= MAX_SAME_HEAD_DISPATCHES and not resolution_check(state_dir, resolves, workdir):
        return {
            "status": "blocked",
            "exit_code": EXIT_BLOCKED,
            "message": (
                f"同一巡での発注上限（{MAX_SAME_HEAD_DISPATCHES}本）に達しています。"
                "HEAD を進めるか、次巡として人間承認を取ること"
            ),
            "record_target": "",
            "goal_cut": goal_cut_check.value,
            "goal_cut_status": "ok",
        }

    total, legacy_rounds = _selected_rounds(target, state_dir, fetch_body, env_predecessors, pending_head,
                                kind_label=kind_label or "コード")

    body = fetch_body(target)
    # Ordinary rounds use the same kind-specific count as the prompt and state.
    # Strict dispatch history belongs only to the prerelease exception.
    decision = decide(total, body)
    evidence = {}
    # Human approval is evaluated first: policy/API failures cannot stop it.
    if decision.status != "pass" and prerelease_record:
        try:
            from prerelease import evaluate
            evidence = evaluate(target, workdir, state_dir, body, total,
                                prerelease_record, kind_label, legacy_rounds=legacy_rounds)
            decision = decide(total, body, evidence)
        except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired, Indeterminate) as error:
            decision.message += "。公開前特例不成立: " + str(error)

    return {
        "authority": evidence.get("authority", "human" if total >= 3 and decision.status == "pass" else "ordinary"),
        "prerelease_evidence": evidence,
        "prerelease_checked_at": datetime.datetime.now(datetime.timezone.utc).isoformat() if evidence else "",
        "history_round": total if evidence else None,
        "status": decision.status,
        "exit_code": decision.exit_code,
        "message": decision.message,
        "total_round": total,
        "target": target.key(),
        "target_kind": target.kind,
        "head_sha": head_sha,
        # blocked でも record_target を出す: 万一 bash 側が exit code を無視しても
        # record が「巡数超過ブロック中の対象」に誤って書き込まないよう、blocked 時は空にする。
        "record_target": target.key() if decision.status == "pass" else "",
        "goal_cut": goal_cut_check.value,
        "goal_cut_status": "ok",
    }


def record_round(
    state_file: Path,
    sessions_dir: Path,
    fetch_body=gh_fetch_body,
    patch_body=gh_patch_body,
) -> dict:
    """gate 通過後、実際に発注した RUN_ID の state を見て巡行を本文へ追記する。

    state ファイルに `review_target=` / `round=` / `head_sha=` / `kind=` / `reviewer=` が
    書かれている前提（bash 側が gate の JSON 出力を使って書く）。git 管理外・none:・bypass は
    本文追記なし（台帳のみ）で正常終了扱いにする。
    """
    d = read_state_file(state_file)
    target_key = d.get("review_target", "")
    if not target_key or target_key.startswith("none:") or target_key == "bypass":
        return {"status": "skipped", "reason": "本文追記の対象外（none/bypass/未設定）"}

    m = RE_TARGET.match(target_key)
    if not m:
        return {"status": "skipped", "reason": f"review_target の形式が不正です: {target_key}"}
    kind, owner, repo, number = m.groups()
    target = Target(kind=kind, owner=owner, repo=repo, number=int(number))

    round_no = d.get("round")
    if not round_no:
        return {"status": "skipped", "reason": "round が state にありません"}

    row = render_round_row(
        int(round_no),
        d.get("kind_label", "コード"),
        d.get("started_at_human", ""),
        (d.get("head_sha") or "")[:7],
        d.get("reviewer", "codex"),
    )

    if d.get("authority") == "project_prerelease":
        row += f" <!-- dispatch_id={d['run_id']} -->"
    ok = False
    err = None
    for attempt in range(2):
        try:
            ok = gh_edit_body_with_row(target, row, fetch_body, patch_body)
        except RuntimeError as e:
            err = str(e)
            ok = False
        if ok:
            break
    if not ok:
        return {"status": "failed", "reason": err or "PATCH 後に追記行が確認できませんでした", "row": row}

    with state_file.open("a") as fh:
        fh.write(f"round_row_written=1\n")

    retry_results = retry_pending_backfills(state_file.parent, target, sessions_dir, fetch_body, patch_body)
    return {"status": "ok", "row": row, "retried_backfills": retry_results}


def backfill_one(state_file: Path, sessions_dir: Path, fetch_body=gh_fetch_body, patch_body=gh_patch_body) -> dict:
    """単一 run の巡行をトークン実測値で backfill する。"""
    d = read_state_file(state_file)
    target_key = d.get("review_target", "")
    if not target_key or target_key.startswith("none:") or target_key == "bypass":
        return {"status": "skipped", "reason": "本文追記の対象外（none/bypass/未設定）"}
    m = RE_TARGET.match(target_key)
    if not m:
        return {"status": "skipped", "reason": f"review_target の形式が不正です: {target_key}"}
    kind, owner, repo, number = m.groups()
    target = Target(kind=kind, owner=owner, repo=repo, number=int(number))

    round_no = d.get("round")
    log_path = d.get("log")
    if not round_no or not log_path:
        return {"status": "skipped", "reason": "round または log が state にありません"}
    try:
        log_text = Path(log_path).read_text()
    except OSError as e:
        return {"status": "skipped", "reason": f"log を読めません（{e}）"}

    tokens_value, note = compute_backfill_value(log_text, sessions_dir)
    if note != "ok":
        return {"status": "not_yet", "reason": tokens_value}

    body = fetch_body(target)
    new_body, found = backfill_measuring_row(body, int(round_no), tokens_value)
    if not found:
        return {"status": "row_not_found", "tokens": tokens_value}
    patch_body(target, new_body)
    with state_file.open("a") as fh:
        fh.write("backfilled=1\n")
    return {"status": "ok", "tokens": tokens_value}


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)

    if args.cmd == "gate":
        state_dir = Path(args.state_dir)
        lock = None
        try:
            if args.reserve_run_id:
                import fcntl
                from prerelease import RE_ID
                if not RE_ID.fullmatch(args.reserve_run_id):
                    raise Indeterminate("予約IDが不正です")
                lock = (state_dir / '.prerelease.lock').open('a')
                fcntl.flock(lock, fcntl.LOCK_EX)
                # Distinct HEAD counting must not allow concurrent reservations
                # to reuse the same send snapshot. Completed state/ID pairs are
                # historical evidence; only an outstanding reservation blocks.
                for pending in state_dir.glob('*.reservation'):
                    if pending.with_suffix('.state').exists():
                        continue
                    saved = read_state_file(pending, strict=True)
                    if saved.get('review_target') == args.target:
                        raise Indeterminate("送信前の正本再照合: 未完了の予約があります")
            result = run_gate(
                args.target,
                args.workdir,
                state_dir,
                args.predecessor,
                args.no_gate_reason,
                goal_cut=args.goal_cut,
                mandatory_gate=args.mandatory_gate,
                prerelease_record=args.prerelease_record,
                kind_label=args.kind_label,
                resolves=os.environ.get("CODEX_REVIEW_RESOLVES", ""),
            )
            if args.reserve_run_id:
                snapshot = json.loads(args.snapshot)
                keys = ('authority', 'prerelease_evidence', 'total_round', 'head_sha', 'record_target')
                if result['status'] != 'pass' or result.get('authority') != 'project_prerelease' or any(
                    result.get(key) != snapshot.get(key) for key in keys
                ):
                    raise Indeterminate("送信前の正本再照合が不一致です。再判定してください")
                reservation = state_dir / (args.reserve_run_id + '.reservation')
                with reservation.open('x') as stream:
                    stream.write(f"run_id={args.reserve_run_id}\nreview_target={args.target}\nauthority={result['authority']}\nround={result['total_round']}\nprerelease_evidence={json.dumps(result['prerelease_evidence'], ensure_ascii=False)}\n")
            # どの分岐で返っても state に残せるよう、通過側の dict にも必ず載せる。
            result.setdefault("mandatory_gate", check_mandatory_gate(args.mandatory_gate)[0])
        except (Indeterminate, OSError, ValueError) as e:
            result = {"status": "indeterminate", "exit_code": EXIT_INDETERMINATE, "message": str(e)}
        finally:
            if lock is not None:
                lock.close()
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print(result["message"])
        return result["exit_code"]

    if args.cmd == "record":
        try:
            result = record_round(Path(args.state_file), Path(args.sessions_dir))
        except Indeterminate as e:
            result = {"status": "indeterminate", "message": e.reason}
        exit_code = EXIT_PASS if result.get("status") in ("ok", "skipped") else EXIT_BLOCKED
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print(result.get("message") or result.get("status"))
        return exit_code

    if args.cmd == "backfill":
        try:
            result = backfill_one(Path(args.state_file), Path(args.sessions_dir))
        except Indeterminate as e:
            result = {"status": "indeterminate", "message": e.reason}
        exit_code = EXIT_PASS if result.get("status") in ("ok", "skipped", "not_yet") else EXIT_BLOCKED
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print(result.get("message") or result.get("status"))
        return exit_code

    if args.cmd == "content-hash":
        try:
            print(git_content_hash(args.workdir))
            return EXIT_PASS
        except Indeterminate as e:
            print(e.reason, file=sys.stderr)
            return EXIT_INDETERMINATE

    if args.cmd == "receipt":
        d = read_state_file(Path(args.state_file))
        try:
            with Path(args.report).open(newline="") as report_file:
                report_text = report_file.read()
        except OSError:
            report_text = ""  # ファイル不在も「申告なし」と同じ扱い（check_receipt が rejected にする）
        result = check_receipt(
            d.get("head_sha", ""), d.get("content_hash", ""), report_text,
            effective_prompt=d.get("effective_prompt", ""),
        )
        exit_code = EXIT_PASS if result.status == "ok" else EXIT_BLOCKED
        if args.json:
            print(json.dumps({"status": result.status, "reason": result.reason}, ensure_ascii=False))
        else:
            print(result.reason if result.status == "ok" else f"受領不可: {result.reason}")
        return exit_code

    if args.cmd == "recipe":
        print(CONTENT_HASH_RECIPE)
        return EXIT_PASS

    return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
