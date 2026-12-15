import csv
import os
from datetime import datetime, timedelta
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


def run(tmp, run_id, body, mode='workspace-write', log='done\n', raw=None):
    report = tmp / f'{run_id}.report'
    report.write_text(body)
    if raw is not None:
        Path(str(report) + '.raw').write_text(raw)
    logfile = tmp / f'{run_id}.log'
    logfile.write_text(log)
    (tmp / f'{run_id}.state').write_text(f'pid=2147483647\nlog={logfile}\nstarted_at=1\nmode={mode}\nrequested_model=terra\n')
    return subprocess.run(['bash', str(ROOT / 'bin/codex-watch'), run_id],
                          env={**os.environ, 'CODEX_WATCH_DIR': str(tmp)},
                          capture_output=True, text=True, timeout=10)


def rows(tmp):
    path = tmp / 'stops.tsv'
    return list(csv.reader(path.open(), delimiter='\t')) if path.exists() else []


@pytest.mark.parametrize('body,kind', [
    ('停止: 見込み超過\n', '見込み超過'), ('**未完了: DB 接続**\n', '準備不足'),
    ('未完了: 判断が必要\n', '判断待ち'), ('未完了: その他\n', 'その他'), ('', '報告なし'),
])
def test_stops(tmp_path, body, kind):
    result = run(tmp_path, 'one', body)
    assert result.returncode == 0 and 'EXIT:' in result.stdout
    assert rows(tmp_path)[0][1::3] == ['one', kind]


@pytest.mark.parametrize('body', ['完了\n停止: 見込み超過なし\n未完了\n', '完了: 未完了ではない\n', 'OK\n', '完了\n'])
def test_success_is_not_stop(tmp_path, body):
    assert run(tmp_path, 'one', body).returncode == 0
    assert rows(tmp_path) == []


def test_raw_review_filtered(tmp_path):
    run(tmp_path, 'raw', '完了\n', raw='未完了: 認証\n')
    run(tmp_path, 'review', '未完了: 判断\n', mode='read-only')
    run(tmp_path, 'filtered', '', log='This content was flagged for possible cybersecurity risk\n')
    assert [(r[1], r[4]) for r in rows(tmp_path)] == [('raw', '準備不足')]


def test_every_third_and_duplicate(tmp_path):
    for i in range(2):
        run(tmp_path, f'other{i}', '未完了: DB 接続\n')
    for i in range(1, 7):
        result = run(tmp_path, str(i), '未完了: 判断\n')
        assert ('対策の候補' in result.stdout) == (i in (3, 6))
        assert '対策の候補' not in run(tmp_path, str(i), '未完了: 判断\n').stdout
    assert len(rows(tmp_path)) == 8


def test_cumulative_and_overrun(tmp_path):
    old = (datetime.now().astimezone() - timedelta(days=8)).isoformat()
    (tmp_path / 'stops.tsv').write_text(f'{old}\told\tmodel\t1\tその他\n')
    assert '対策の候補' not in run(tmp_path, 'new', '未完了: x').stdout
    assert '対策の候補' in run(tmp_path, 'next', '未完了: x').stdout
    for i in range(3):
        assert '対策の候補' not in run(tmp_path, f'over{i}', '停止: 見込み超過').stdout


def test_write_failure_keeps_exit(tmp_path):
    (tmp_path / 'stops.tsv').mkdir()
    result = run(tmp_path, 'one', '未完了: 判断')
    assert result.returncode == 0 and 'EXIT:' in result.stdout and '台帳: 書けず' in result.stdout


def test_empty_final_report_with_progress_log(tmp_path):
    result = run(tmp_path, 'progress', '', log='codex\n途中経過\ntokens used\n123\n')
    assert result.returncode == 0
    assert (tmp_path / 'progress.report').read_text().strip()
    assert rows(tmp_path)[0][4] == '報告なし'
    assert (tmp_path / 'progress.report.raw').read_text() == ''
    import sys
    import time
    sys.path.insert(0, str(ROOT / 'lib'))
    from receipt_gate import previous_terra_stop
    state = tmp_path / 'progress.state'
    state.write_text(state.read_text() + f'workdir={tmp_path}\nstarted_at={int(time.time()) - 1}\n')
    assert previous_terra_stop(tmp_path, tmp_path)
