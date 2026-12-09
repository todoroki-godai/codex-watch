"""Use the routing mutation harness to record both source diffs and executed lines."""
from pathlib import Path
from tempfile import mkdtemp

import check_routing_record_mutations as runner

runner.FILE = 'lib/receipt_gate.py'
runner.TEST_FILE = 'tests/test_codex_impl_browser.py'
OVERRUN_CHECK = r"return re.sub(r'^[\s*_`#>]+|[\s*_`#>]+$', '', first).replace('：', ':').startswith(OVERRUN_STOP)"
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
     'overrun_refusal and wide-colon', 'return re.sub', '全角コロンを残す'),
    ('M10-exact-match', OVERRUN_CHECK, OVERRUN_CHECK.replace('.startswith(OVERRUN_STOP)', ' == OVERRUN_STOP'),
     'overrun_refusal and mixed-suffix', '== OVERRUN_STOP', '末尾に補足がある停止行を見逃す'),
]

if __name__ == '__main__':
    runner.OUT = Path(mkdtemp(prefix='codex-overrun-mutations-'))
    print(runner.OUT, flush=True)
    runner.main()
