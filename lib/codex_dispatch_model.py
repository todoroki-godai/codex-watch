"""Resolve a launcher model before dispatch and validate Astra's launch reason."""

import os
import re
import sys
from pathlib import Path

from round_gate import is_single_line

ASTRA_MODEL = re.compile(r"gpt-\d+(?:\.\d+)*-astra(?:[-_.][a-z0-9]+)*")
MODEL_ALIASES = {"terra": "gpt-6.1-terra", "sol": "gpt-6.2-sol",
                 "astra": "gpt-6.3-astra", "luna": "gpt-6-luna"}


def valid_model(model):
    return (isinstance(model, str) and bool(model.strip()) and is_single_line(model)
            and "\0" not in model and not model.startswith("-"))


def astra_reason(model, raw, workdir):
    if not ASTRA_MODEL.fullmatch(model.strip().casefold()):
        return ""
    reason = raw.strip()
    if is_single_line(raw):
        prefix, sep, basis = reason.partition(":")
        if sep and basis.strip():
            if prefix == "本人":
                return reason
            if prefix == "sol停止":
                from receipt_gate import previous_model_stop
                state_dir = Path(os.environ.get("CODEX_WATCH_DIR") or Path.home() / ".codex-watch")
                if previous_model_stop(state_dir, workdir, "sol"):
                    return reason
    raise ValueError("Astra には CODEX_ASTRA_REASON に『本人:原文』または『sol停止:根拠』を1行で指定してください。sol停止は同じ作業場所で24時間以内の直前の実装が sol で止まって終わったとき（レビューの止まりは数えない）に限ります")


def model_reason(model, raw):
    if model == MODEL_ALIASES["luna"]:
        return ""
    try:
        raw.encode("utf-8")
    except UnicodeEncodeError:
        return None
    if not raw.strip() or not is_single_line(raw):
        return None
    return raw.strip()


def main():
    workdir, model, model_option, *_ = sys.argv[1:]
    if not model.strip():
        print(f"拒否: モデルの指定がありません。{model_option} を付けて起動し直してください。", file=sys.stderr)
        if model_option == "CODEX_REVIEW_MODEL":
            print("普段の設計・相談は sol、調べものは terra、astra は本人の指示または同じ作業場所で24時間以内の直前の実装が sol で止まって終わったとき（レビューの止まりは数えない）に使用してください。", file=sys.stderr)
        else:
            print("判断の要らない機械作業は luna、調べものは terra、普段の設計・相談は sol、astra は本人の指示または同じ作業場所で24時間以内の直前の実装が sol で止まって終わったとき（レビューの止まりは数えない）に使用してください。", file=sys.stderr)
        return 2
    if not valid_model(model):
        print(f"拒否: {model_option} には有効なモデル名を1行で指定してください。", file=sys.stderr)
        return 2
    model = MODEL_ALIASES.get(model, model)
    try:
        reason = astra_reason(model, os.environ.get("CODEX_ASTRA_REASON", ""), workdir)
    except ValueError as error:
        print(f"拒否: {error}", file=sys.stderr)
        return 2
    if model_option == "CODEX_IMPL_MODEL":
        try:
            extra_reason = model_reason(model, os.environ.get("CODEX_MODEL_REASON", ""))
        except Exception:
            print("警告: CODEX_MODEL_REASON の確認に失敗したため起動を続けます。", file=sys.stderr)
            extra_reason = ""
        if extra_reason is None:
            print("拒否: luna 以外を使うときは CODEX_MODEL_REASON に luna で足りない理由を1行書いてください（例: CODEX_MODEL_REASON='設計の判断が要る'）。判断の要らない機械作業は luna。", file=sys.stderr)
            return 2
    # Review retains its two-line protocol; impl adds the reason as line three.
    print(reason)
    print(model)
    if model_option == "CODEX_IMPL_MODEL":
        print(extra_reason)
    return 0


if __name__ == "__main__":
    sys.exit(main())
