import json
import os
from pathlib import Path
import subprocess

import pytest

WATCH = Path(os.environ.get("WATCH_BIN", Path(__file__).resolve().parents[1] / "bin/codex-watch"))


@pytest.mark.parametrize("args", [
    ["ack", "run", "待ち行列に書いた 空白 $HOME; $(false)", ""],
    ["pending", "--project", "/tmp/a b"],
    ["started", "run#1", "agent id"],
])
def test_guard_forwarding(tmp_path, args):
    guard = tmp_path / "guard with space"
    guard.write_text('#!/usr/bin/env python3\nimport json, sys\nprint(json.dumps(sys.argv[1:], ensure_ascii=False))\nsys.exit(37)\n')
    guard.chmod(0o755)
    result = subprocess.run(["bash", str(WATCH), *args], env={**os.environ, "CODEX_WATCH_GUARD": str(guard)}, capture_output=True, text=True)
    assert result.returncode == 37
    assert json.loads(result.stdout) == args


def test_watch_arguments_still_use_monitor(tmp_path):
    guard = tmp_path / "guard"
    guard.write_text('#!/bin/sh\nexit 37\n')
    guard.chmod(0o755)
    result = subprocess.run(["bash", str(WATCH), "missing", "1", "2"], env={**os.environ, "CODEX_WATCH_GUARD": str(guard), "CODEX_WATCH_DIR": str(tmp_path)}, capture_output=True, text=True)
    assert result.returncode == 1
    assert "そのrun idの記録がありません: missing" in result.stdout


def test_default_guard_path(tmp_path):
    guard = tmp_path / ".claude/hooks/codex-watch-guard.py"
    guard.parent.mkdir(parents=True)
    guard.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    guard.chmod(0o755)
    env = {**os.environ, "HOME": str(tmp_path)}
    env.pop("CODEX_WATCH_GUARD", None)
    result = subprocess.run(["bash", str(WATCH), "ack", "run"], env=env, capture_output=True, text=True)
    assert (result.returncode, result.stdout) == (0, "ack\nrun\n")
