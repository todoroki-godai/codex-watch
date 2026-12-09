"""Record implementation stops and suggest a response at every third occurrence."""
import csv
import fcntl
import sys
from datetime import datetime, timedelta
from pathlib import Path

from receipt_gate import is_overrun, normalize_first
from round_gate import read_state_file

HINTS = {
    '準備不足': '起動口の事前確認に足す',
    '判断待ち': '依頼文に判断の既定値を書く・頭の一文の見直し',
    '報告なし': '報告と記録を読んで型を分ける',
    'その他': '報告と記録を読んで型を分ける',
}


def classify(first):
    if not first:
        return '報告なし'
    if is_overrun(first):
        return '見込み超過'
    first = normalize_first(first)
    if not first.startswith('未完了'):
        return None
    if any(word in first.lower() for word in ('db', '接続', '認証', '見つからない')):
        return '準備不足'
    if any(word in first for word in ('確認', '判断', 'どちら')):
        return '判断待ち'
    return 'その他'


def main(state_path, report_path, run_id, now):
    state_path, report_path = Path(state_path), Path(report_path)
    state = read_state_file(state_path, strict=True)
    if state.get('mode') != 'workspace-write':
        return
    raw = Path(str(report_path) + '.raw')
    try:
        report = (raw if raw.exists() else report_path).read_text(encoding='utf-8')
    except FileNotFoundError:
        report = ''
    kind = classify(next((line for line in report.splitlines() if line.strip()), ''))
    if not kind:
        return
    current = datetime.fromtimestamp(int(now)).astimezone()
    with (state_path.parent / 'stops.tsv').open('a+', encoding='utf-8', newline='') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.seek(0)
        rows = list(csv.reader(stream, delimiter='\t'))
        if any(row[1] == run_id for row in rows):
            return
        count = 1 + sum(row[4] == kind and current - timedelta(days=7) <= datetime.fromisoformat(row[0]) <= current for row in rows)
        elapsed = max(0, int(now) - int(state['started_at']))
        csv.writer(stream, delimiter='\t', lineterminator='\n').writerow(
            [current.isoformat(), run_id, state.get('requested_model', ''), elapsed, kind])
        stream.flush()
    if kind != '見込み超過' and count % 3 == 0:
        print(f' 止まりの型「{kind}」が {count} 件目（型は推定）。対策の候補: {HINTS[kind]}', end='')


if __name__ == '__main__':
    main(*sys.argv[1:])
