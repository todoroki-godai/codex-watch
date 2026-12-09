import json
import os
from pathlib import Path
import subprocess

import pytest

RUNLOG = Path(__file__).resolve().parents[1] / 'bin/codex-runlog'


@pytest.fixture
def runlog(tmp_path):
    watch = tmp_path / 'watch'
    sessions = tmp_path / 'codex/sessions'
    watch.mkdir()
    sessions.mkdir(parents=True)
    (watch / 'test.log').write_text('OpenAI Codex v1\n--------\nsession id: a1\n--------\n')
    rollout = sessions / 'rollout-test-a1.jsonl'
    env = dict(os.environ, HOME=str(tmp_path), CODEX_WATCH_DIR=str(watch), CODEX_HOME=str(sessions.parent))

    def run(*items):
        records = [dict(timestamp='2026-12-09T01:00:00Z', payload=dict(type=event, item=item))
                   for event, item in items]
        rollout.write_text('bad JSON\n' + '\n'.join(map(json.dumps, records)))
        result = subprocess.run([RUNLOG, 'test'], env=env, capture_output=True, text=True, check=True)
        return result.stdout.splitlines()

    return run


def test_nonzero_and_full_command(runlog):
    command = ['bash', '-c', 'printf "literal \\n"\nexit 7']
    item = dict(type='CommandExecution', command=command, cwd='/a b', exit_code=7,
                aggregated_output='hidden test results')
    lines = runlog(('item_started', item), ('item_completed', item))
    assert len(lines) == 1 and 'hidden test results' not in lines[0]
    assert json.loads(lines[0]) == dict(line=3, timestamp='2026-12-09T01:00:00Z', cwd='/a b',
                                        exit_code=7, command=command)


def test_zero_and_unknown_are_distinct(runlog):
    lines = runlog(('item_completed', dict(type='CommandExecution', exit_code=0)),
                   ('item_completed', dict(type='CommandExecution')))
    assert [(r['line'], r['exit_code'], r['cwd'], r['command']) for r in map(json.loads, lines)] == [
        (2, 0, '不明', '不明'), (3, '不明', '不明', '不明')]
