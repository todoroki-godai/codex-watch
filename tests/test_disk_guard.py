import os
from pathlib import Path
import subprocess
import pytest

ROOT = Path(__file__).resolve().parents[1]

@pytest.mark.parametrize(('value', 'code', 'word'), [
    ('10485760', 0, ''), ('10485759', 2, '10485759'),
    ('invalid', 0, '警告'), ('fail', 0, '警告'), ('', 0, '警告'),
])
def test_df(tmp_path, value, code, word):
    df = tmp_path / 'df'
    df.write_text('#!/bin/sh\n' + ('exit 1\n' if value == 'fail' else
                  f"printf 'Filesystem 1024-blocks Used Available Capacity Mounted\\n/dev/x 10 0 {value} 0%% /\\n'\n"))
    df.chmod(0o755)
    env = dict(os.environ, PATH=str(tmp_path) + os.pathsep + os.environ['PATH'])
    result = subprocess.run(['bash', '-c', f'source "{ROOT}/bin/_codex_common.sh"; check_workdir_disk_space "$1"', '_', str(tmp_path)], capture_output=True, text=True, env=env)
    assert result.returncode == code
    assert word in result.stderr
    assert len(result.stderr.splitlines()) == (1 if word else 0)

@pytest.mark.parametrize('entry', ['codex-impl', 'codex-review'])
def test_launcher_rejects_before_other_work(tmp_path, entry):
    df = tmp_path / 'df'
    df.write_text("#!/bin/sh\nprintf 'Filesystem blocks Used Available Capacity Mounted\\n/dev/x 10 0 123 0%% /\\n'\n")
    df.chmod(0o755)
    prompt = tmp_path / 'prompt'
    prompt.write_text('直しの出所: なし\n見込み量: 1ファイル・1行\nいま起きている件数: 1件\n設計レビュー: 対象外（試験）\n共通部品: 新規\n削れるか: 削れるものなし（試験）\n')
    env = dict(os.environ, PATH=str(tmp_path) + os.pathsep + os.environ['PATH'], CODEX_WATCH_DIR=str(tmp_path / 'state'))
    result = subprocess.run([str(ROOT / 'bin' / entry), str(tmp_path), str(prompt)], capture_output=True, text=True, env=env)
    assert result.returncode == 2
    assert '123' in result.stderr
    assert len(result.stderr.splitlines()) == 1
    assert not (tmp_path / 'state').exists()
