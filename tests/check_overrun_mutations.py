"""Use the routing mutation harness to record both source diffs and executed lines."""
from pathlib import Path
from tempfile import mkdtemp

import check_routing_record_mutations as runner

runner.FILE = 'lib/receipt_gate.py'
runner.TEST_FILE = 'tests/test_codex_impl_browser.py'
OVERRUN_CHECK = "return bool(re.fullmatch(r'停止:見込み超過(?:[（(].*|[。.])?', re.sub(r'\\s+', '', re.sub(r'^[\\s*_`#>]*(?:(?:[-+]|\\d+[.)])\\s+)?|[\\s*_`#>]+$', '', first).replace('：', ':'))))"
runner.CASES = [
    ('M1-raw', 'stream = raw.open(', 'stream = report.open(', 'overrun_refusal and raw',
     'stream = report.open', '組み直し前の報告を無視'),
    ('M2-review', "if 'review_target' in state or not state.get('workdir'):", "if not state.get('workdir'):",
     'overrun_refusal and review', "if not state.get('workdir')", 'レビューを直前の実装扱い'),
    ('M3-any-past', 'latest = max(', 'latest = min(', 'overrun_positive and newer',
     'latest = min', '直前でなく過去の停止を参照'),
    ('M4-position', 'if line.startswith(RESTART_FIELD)', 'if RESTART_FIELD in line',
     'overrun_refusal and indented', 'if RESTART_FIELD in line', '行頭以外の理由を受理'),
    ('M5-path-alias', "Path(state['workdir']).resolve()", "Path(state['workdir'])", 'overrun_refusal and alias',
     "if Path(state['workdir']) !=", '実パス照合を字面の比較へ変更'),
    ('M6-report-line', OVERRUN_CHECK, 'return OVERRUN_STOP in report.read_text()',
     'overrun_positive and later-line', 'return OVERRUN_STOP in', '先頭から本文へ停止行を移した報告を拒否'),
    ('M7-fail-closed', 'except (OSError, ValueError, KeyError, RuntimeError):\n        return False',
     'except (OSError, ValueError, KeyError, RuntimeError):\n        return True',
     'overrun_positive and unreadable', 'return True', '読めない報告を停止扱い'),
    ('M8-decoration', OVERRUN_CHECK, "return first.replace('：', ':').startswith(OVERRUN_STOP)",
     'overrun_refusal and bold', 'return first.replace', '前後の飾りを残す'),
    ('M9-wide-colon', OVERRUN_CHECK, OVERRUN_CHECK.replace(".replace('：', ':')", ''),
     'overrun_refusal and wide-colon', 'return bool(re.fullmatch', '全角コロンを残す'),
    ('M10-exact-match', OVERRUN_CHECK, "return re.sub(r'\\s+', '', first).replace('：', ':') == '停止:見込み超過'",
     'overrun_refusal and mixed-suffix', "== '停止:見込み超過'", '末尾に補足がある停止行を見逃す'),
    ('M11-space', "r'\\s+', ''", "r'(?!)', ''", 'overrun_refusal and wide-space', "r'(?!)'", '空白除去を無効化'),
    ('M12-bullet', r'(?:(?:[-+]|\d+[.)])\s+)?', '', 'overrun_refusal and bullet-minus', 'return bool(re.fullmatch', '箇条書き除去を無効化'),
    ('M13-prefix', 're.fullmatch(', 're.match(', 'overrun_positive and denial', 'return bool(re.match', '先頭一致に戻す'),
    ('M14-first-line', "next((line.rstrip('\\r\\n') for line in stream if line.strip()), '')", "stream.readline().rstrip('\\r\\n')", 'overrun_refusal and stopped', 'stream.readline()', '空行を飛ばさない'),
    ('M15-ascii-paren', '[（(]', '[（]', 'overrun_refusal and suffix-ascii', '[（]', '半角括弧の補足を見逃す'),
]

if __name__ == '__main__':
    runner.OUT = Path(mkdtemp(prefix='codex-overrun-mutations-'))
    print(runner.OUT, flush=True)
    runner.main()
