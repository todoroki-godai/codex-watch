"""Exercise the actual launcher's preflight; stop at the next stage, never launch a CLI."""
import os
import json
import hashlib
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
NEXT = '# shellcheck source=SCRIPTDIR/_codex_common.sh'
REVIEW = ('直しの出所: レビュー巡1\n受領①累計: 起点abc・1件\n'
          '受領②件数: M1=10件中1件・2026-11-09\n受領③7段: ㋑\n見込み量: 1ファイル・1行\n設計レビュー: 対象外（試験）\n共通部品: 新規\n')


@pytest.fixture
def check(tmp_path):
    # Retain the full launcher; sentinel intercepts the first subsequent stage.
    source = (ROOT / 'bin/codex-impl').read_text()
    assert source.count(NEXT) == 1
    (tmp_path / 'lib').mkdir()
    helper = tmp_path / 'lib/receipt_gate.py'
    helper_source = (ROOT / 'lib/receipt_gate.py').read_text()
    (tmp_path / 'launcher_bin').mkdir()
    launcher = tmp_path / 'launcher_bin/codex-impl'
    prompt = tmp_path / 'prompt with spaces.md'
    fake = tmp_path / 'bin'
    fake.mkdir()
    home = tmp_path / 'home'
    home.mkdir()
    for name in ('codex', 'aws', 'git', 'gh', 'nohup'):
        p = fake / name
        p.write_text('#!/bin/sh\necho UNEXPECTED_CLI >&2\nexit 99\n')
        p.chmod(0o755)

    def run(body, *, mutation=None, helper_program=None):
        text = source
        helper_text = helper_source
        if mutation:
            old, new = mutation
            assert helper_text.count(old) == 1, 'mutation must apply exactly once'
            helper_text = helper_text.replace(old, new)
            assert helper_text != helper_source, 'mutation must change the helper'
        helper.write_text(helper_program if helper_program is not None else helper_text)
        text = text.replace(NEXT, 'echo NEXT_STAGE >&2\nexit 71\n' + NEXT)
        launcher.write_text(text)
        prompt.write_bytes(body.encode() if isinstance(body, str) else body)
        result = subprocess.run(['bash', str(launcher), str(tmp_path), str(prompt)],
                                env={**os.environ, 'HOME': str(home), 'PATH': f'{fake}:{os.environ["PATH"]}'},
                                text=True, capture_output=True, timeout=5)
        assert 'UNEXPECTED_CLI' not in result.stderr
        return result
    return run


def assert_stop_snapshot(tmp_path, body, row, stderr=''):
    raw = body.encode() if isinstance(body, str) else body
    digest = hashlib.sha256(raw).hexdigest()
    snapshot = Path(row['snapshot'])
    assert snapshot.is_file(), stderr
    assert snapshot.read_bytes() == raw
    assert row['sha256'] == digest
    assert snapshot.parent == tmp_path / 'home/.codex-watch/receipt-gate-stops'
    assert snapshot.name.endswith(f'-{digest[:12]}.md')
    assert snapshot.name.startswith(row['time'][:10].replace('-', '') + 'T')
    assert snapshot.stat().st_mode & 0o777 == 0o600


# Negative cases: source and receipt contract.
@pytest.mark.parametrize('body', [
    'new implementation',
    '直しの出所: 巡3の指摘\n',
    ' 直しの出所: なし\n',
    '直しの出所：なし\n',
    '直しの出所: \t\n',
    '直しの出所: レビュー巡1\n',
    REVIEW.replace('受領②件数: M1=10件中1件・2026-11-09\n', ''),
    REVIEW.replace('受領①累計: 起点abc・1件', '受領①累計: \t'),
    REVIEW.replace('受領③7段: ㋑', '受領③7段:'),
])
def test_negative(check, body):
    r = check(body)
    assert r.returncode == 2
    assert '拒否:' in r.stderr and 'NEXT_STAGE' not in r.stderr
    for phrase in ('review-receipt.md', '①', '②', '③', '直しの出所:',
                   '受領①累計:', '受領②件数:', '受領③7段:', '自己申告', '書き忘れ'):
        assert phrase in r.stderr


@pytest.mark.parametrize('body', ['直しの出所: なし\n', REVIEW,
                                  REVIEW.replace('\n', '\r\n')])
def test_positive(check, body, tmp_path):
    r = check(body if '見込み量:' in body else body + '\n見込み量: 1ファイル・1行\nいま起きている件数: 1件\n設計レビュー: 対象外（試験）\n共通部品: 新規\n')
    assert r.returncode == 71 and [l for l in r.stderr.splitlines() if not l.startswith('注意:')] == ['NEXT_STAGE']
    assert not (tmp_path / 'home/.codex-watch').exists()


@pytest.mark.parametrize('fixture_id', [5, 7, 9])
def test_real_B_positive(check, fixture_id, tmp_path):
    body = (ROOT / f'tests/fixtures/receipt/B-{fixture_id}.md').read_text()
    r = check('直しの出所: なし\n見込み量: 1ファイル・1行\nいま起きている件数: 1件\n設計レビュー: 対象外（試験）\n共通部品: 新規\n' + body)
    assert r.returncode == 71 and [l for l in r.stderr.splitlines() if not l.startswith('注意:')] == ['NEXT_STAGE']
    assert not (tmp_path / 'home/.codex-watch').exists()


def test_accident_shape_is_rejected(check, tmp_path):
    body = ('直しの出所: なし（新規実装）\n新しい仕組みを足す\n'
            '## C. レビュー巡3の指摘を直す\n指摘を反映する。\n')
    r = check(body)
    assert r.returncode == 2 and 'NEXT_STAGE' not in r.stderr
    row = json.loads((tmp_path / 'home/.codex-watch/receipt-gate-stops.log').read_text())
    assert_stop_snapshot(tmp_path, body, row, r.stderr)


@pytest.mark.parametrize('tail,word', [
    ('## C. レビュー巡3の指摘を直す', '巡3'),
    ('指摘を反映', '指摘を反映'),
    ('\n' * 100 + '巡9', '巡9'),
])
def test_word_negative_and_private_log(check, tail, word, tmp_path):
    body = '直しの出所: なし\n本文の写しの目印\n' + tail
    r = check(body)
    assert r.returncode == 2 and 'NEXT_STAGE' not in r.stderr
    assert '出所を「レビュー…」に直し、受領の3行を書く' in r.stderr
    assert '語で見ているだけ・言い換えは通る' in r.stderr
    log = tmp_path / 'home/.codex-watch/receipt-gate-stops.log'
    rows = log.read_text().splitlines()
    assert len(rows) == 1 and '本文の写しの目印' not in rows[0]
    row = json.loads(rows[0])
    assert set(row) == {'time', 'prompt', 'match', 'snapshot', 'sha256'}
    assert row['time'] and row['match'] == word
    assert row['prompt'] == str(tmp_path / 'prompt with spaces.md')
    assert_stop_snapshot(tmp_path, body, row, r.stderr)
    # Reusing and correcting the same source path must preserve the stopped body.
    check('直しの出所: なし\n修正済み')
    assert Path(row['snapshot']).read_bytes() == body.encode()
    check('直しの出所: なし\n' + tail)
    rows = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(rows) == 2 and rows[0]['snapshot'] != rows[1]['snapshot']
    assert_stop_snapshot(tmp_path, '直しの出所: なし\n' + tail, rows[1])


def test_only_body_after_source_is_scanned(check, tmp_path):
    r = check('巡3 指摘を反映\n直しの出所: なし（巡3）\n見込み量: 1ファイル・1行\nいま起きている件数: 1件\n設計レビュー: 対象外（試験）\n共通部品: 新規\n新規実装 [Must]\n')
    assert r.returncode == 71
    assert not (tmp_path / 'home/.codex-watch/receipt-gate-stops.log').exists()


@pytest.mark.parametrize('word', ['[Should]', 'should', 'sHoUlD', 'prefixShouldSuffix'])
@pytest.mark.parametrize('position', ['after', 'source', 'before'])
def test_review_should_stops_and_records(check, tmp_path, word, position):
    if position == 'source':
        body = REVIEW.replace('レビュー巡1', f'レビュー巡1（Must1・{word}2）')
    elif position == 'before':
        body = f'メモ: {word}\n' + REVIEW
    else:
        body = REVIEW + f'採用: {word}\n'
    r = check(body)
    assert r.returncode == 2 and 'NEXT_STAGE' not in r.stderr
    assert 'レビュー由来の直しには [Must] だけを入れる。' in r.stderr
    assert '[Should] は依頼文から外して別課題の候補として頭の報告に並べる' in r.stderr
    assert '語で見ているだけ・言い換えは通る' in r.stderr
    example = r.stderr.split('受領②件数:', 1)[1].splitlines()[0]
    assert 'should' not in example.lower()
    row = json.loads((tmp_path / 'home/.codex-watch/receipt-gate-stops.log').read_text())
    assert row['match'] == word.strip('[]').removeprefix('prefix').removesuffix('Suffix')
    assert_stop_snapshot(tmp_path, body, row, r.stderr)


@pytest.mark.parametrize('body', [REVIEW + '[Must] only\n', '直しの出所: なし\n[Should]\n'])
def test_should_gate_positive_controls(check, tmp_path, body):
    r = check(body if '見込み量:' in body else body + '\n見込み量: 1ファイル・1行\nいま起きている件数: 1件\n設計レビュー: 対象外（試験）\n共通部品: 新規\n')
    assert r.returncode == 71 and [l for l in r.stderr.splitlines() if not l.startswith('注意:')] == ['NEXT_STAGE']
    assert not (tmp_path / 'home/.codex-watch').exists()


@pytest.mark.parametrize('body,old,new,expected', [
    (REVIEW + '[Should]\n', "r'Should', body, re.IGNORECASE", "r'NeverMatches', body, re.IGNORECASE", 2),
    (REVIEW + 'should\n', "r'Should', body, re.IGNORECASE", "r'Should', body, 0", 2),
    (REVIEW + '[Should]\n', "elif source[0].startswith('レビュー'):", "elif source[0].startswith('なし'):", 2),
    (REVIEW + '[Should]\n', "r'Should', body, re.IGNORECASE", "r'Should', '', re.IGNORECASE", 2),
    (REVIEW + 'prefixShouldSuffix\n', "r'Should', body, re.IGNORECASE", "r'\\bShould\\b', body, re.IGNORECASE", 2),
    (REVIEW + '文末\n[Should]\n', "r'Should', body, re.IGNORECASE", "r'Should', body.splitlines()[0], re.IGNORECASE", 2),
    ((REVIEW.replace('レビュー巡1', 'レビュー巡1（Must1・Should2）'), 'メモ: Should\n' + REVIEW),
     "r'Should', body, re.IGNORECASE",
     "r'Should', '\\n'.join(body.splitlines()[next(i for i, line in enumerate(body.splitlines()) if line.startswith('直しの出所:')) + 1:]), re.IGNORECASE", 2),
    ('直しの出所: なし\n[Should]\n', "match = re.search(r'巡[0-9]|指摘を反映',", "match = re.search(r'Should',", 71),
])
def test_should_gate_mutations(check, body, old, new, expected):
    for prompt in body if isinstance(body, tuple) else (body,):
        prompt += '\n見込み量: 1ファイル・1行\nいま起きている件数: 1件\n設計レビュー: 対象外（試験）\n共通部品: 新規\n' if '見込み量:' not in prompt else ''
        assert check(prompt).returncode == expected
        mutant = check(prompt, mutation=(old, new))
        assert mutant.returncode != expected
        assert mutant.returncode == (71 if expected == 2 else 2)


# Independent input attacks: conflicting duplicates, Unicode blank values, NUL.
@pytest.mark.parametrize('body', [
    '直しの出所: なし\n' + REVIEW,
    REVIEW + '直しの出所: なし\n',
    REVIEW + '受領②件数: \n',
    REVIEW.replace('受領②件数: M1=10件中1件・2026-11-09', '受領②件数: \u3000\u00a0'),
    '直しの出所: \u3000\n',
    REVIEW + '\x00',
    b'\xff',
])
def test_independent_input_attacks(check, body):
    r = check(body)
    assert r.returncode == 2 and 'NEXT_STAGE' not in r.stderr


# Killed mutants: a unique marker is executed inside the changed branch.
# Exit 71 proves the original exit-2 oracle would fail, rather than a syntax crash.
@pytest.mark.parametrize('body,old,new', [
    ('直しの出所: なし\n## C. レビュー巡3の指摘を直す\n',
     "reason = '出所を「レビュー…」に直し、受領の3行を書く必要があります。語で見ているだけ・言い換えは通る。'",
     "print('MUTANT_M2', file=sys.stderr); reason = ''"),
    ('直しの出所: 巡3の指摘\n',
     "reason = '直しの出所は「なし」か「レビュー」で始めてください。'",
     "print('MUTANT_M1', file=sys.stderr); reason = ''"),
    ('no header', "reason = '直しの出所: は行頭に、空でない値つきで1行だけ必要です。'",
     "print('MUTANT_SOURCE', file=sys.stderr); reason = ''"),
    ('直しの出所: レビュー巡1\n',
     "reason = 'レビューの直しには、空でない受領の3行がそれぞれ1行必要です。'",
     "print('MUTANT_RECEIPTS', file=sys.stderr); reason = ''"),
    (REVIEW.replace('受領③7段: ㋑', '受領③7段: \u3000'),
     "reason = 'レビューの直しには、空でない受領の3行がそれぞれ1行必要です。'",
     "print('MUTANT_BLANK', file=sys.stderr); reason = ''"),
])
def test_mutations_hit_and_killed(check, body, old, new):
    body += '\n見込み量: 1ファイル・1行\nいま起きている件数: 1件\n設計レビュー: 対象外（試験）\n共通部品: 新規\n' if '見込み量:' not in body else ''
    baseline = check(body)
    assert baseline.returncode == 2
    mutant = check(body, mutation=(old, new))
    assert mutant.returncode == 71
    assert 'MUTANT_' in mutant.stderr and 'NEXT_STAGE' in mutant.stderr
    assert mutant.returncode != baseline.returncode


@pytest.mark.parametrize('body', [
    '直しの出所: なし\r\n直しの出所: レビュー巡3\r\n',
    '直しの出所: なし\u2028## C. レビュー巡3の指摘を直す',
])
def test_independent_line_boundary_attacks(check, body):
    r = check(body)
    assert r.returncode == 2 and 'NEXT_STAGE' not in r.stderr


def test_log_failure_stops_launch(check, tmp_path):
    (tmp_path / 'home/.codex-watch').write_text('not a directory')
    r = check('直しの出所: なし\n指摘を反映')
    assert r.returncode == 2 and 'NEXT_STAGE' not in r.stderr


@pytest.mark.parametrize('program', ['#!/bin/sh\nexit 127\n',
                                    '#!/bin/sh\necho unexpected-exception >&2\nexit 1\n'])
def test_python_failure_stops_launch(check, tmp_path, program):
    python = tmp_path / 'bin/python3'
    python.write_text(program)
    python.chmod(0o755)
    r = check('直しの出所: なし\n')
    assert r.returncode != 0 and 'NEXT_STAGE' not in r.stderr


@pytest.mark.parametrize('body', ['直しの出所: なし\r\n指摘を反映\r\n',
                                  '直しの出所: なし\n指摘を反映\n'])
def test_snapshot_preserves_bytes(check, tmp_path, body):
    r = check(body)
    assert r.returncode == 2 and 'NEXT_STAGE' not in r.stderr
    row = json.loads((tmp_path / 'home/.codex-watch/receipt-gate-stops.log').read_text())
    assert_stop_snapshot(tmp_path, body, row, r.stderr)


@pytest.mark.parametrize('failure', ['directory', 'write'])
def test_snapshot_failure_stops_launch(check, tmp_path, failure):
    folder = tmp_path / 'home/.codex-watch'
    folder.mkdir()
    if failure == 'directory':
        (folder / 'receipt-gate-stops').write_text('not a directory')
        r = check('直しの出所: なし\n指摘を反映')
    else:
        # Deterministic write failure, including when tests run as root.
        r = check('直しの出所: なし\n指摘を反映', mutation=(
            'stream.write(prompt_bytes)', "raise OSError('injected snapshot write failure')"))
    assert r.returncode == 2 and 'NEXT_STAGE' not in r.stderr
    assert '写しの保存' in r.stderr
    assert not (folder / 'receipt-gate-stops.log').exists()


def test_snapshot_mutation_hit_and_killed(check, tmp_path):
    body = '直しの出所: なし\n指摘を反映'
    old = """with os.fdopen(os.open(snapshot, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as stream:
            stream.write(prompt_bytes)"""
    mutant = check(body, mutation=(old, "print('MUTANT_NO_SNAPSHOT', file=sys.stderr)"))
    assert mutant.returncode == 2 and 'MUTANT_NO_SNAPSHOT' in mutant.stderr
    row = json.loads((tmp_path / 'home/.codex-watch/receipt-gate-stops.log').read_text())
    with pytest.raises(AssertionError, match='MUTANT_NO_SNAPSHOT'):
        assert_stop_snapshot(tmp_path, body, row, mutant.stderr)


@pytest.mark.parametrize('program', [
    '',
    'def main():\n    print("never called")\n',
    'print("receipt-gate v1 pass sha256=" + "0" * 64)',
    'import hashlib, sys\nprint("receipt-gate v1 pass sha256=" + hashlib.sha256(open(sys.argv[-1], "rb").read()).hexdigest())\nprint("extra")',
    'import hashlib, sys\nprint("receipt-gate v2 pass sha256=" + hashlib.sha256(open(sys.argv[-1], "rb").read()).hexdigest())',
])
def test_forged_success_signal_stops(check, program):
    result = check(REVIEW, helper_program=program)
    assert result.returncode == 2 and 'NEXT_STAGE' not in result.stderr


@pytest.mark.parametrize('body,old,new', [
    (REVIEW + '受領②件数: 重複\n',
     "len(fields[key]) != 1 or not fields[key][0]",
     "len(fields[key]) < 1 or not fields[key][0]"),
    (REVIEW + '\x00', r"if '\0' in body:", "if False:"),
])
def test_independent_mutations(check, body, old, new):
    assert check(body).returncode == 2
    assert check(body, mutation=(old, new)).returncode == 71


@pytest.mark.parametrize('volume', ['見込み量：1ファイル・1行', ' 見込み量: 1ファイル・1行'])
def test_volume_guidance(check, volume):
    r = check('直しの出所: なし\n' + volume)
    assert r.returncode == 2 and '半角コロン' in r.stderr
    assert '照合に失敗' not in r.stderr and '受領①累計:' not in r.stderr


def test_volume_guidance_mentions_new_test_files(check):
    r = check('直しの出所: なし\n見込み量: 多い')
    assert r.returncode == 2 and '新しい試験ファイルも数えてください' in r.stderr


@pytest.mark.parametrize('program', ['import sys; sys.exit(1)', 'print("wrong")'])
def test_helper_failure_guidance(check, program):
    r = check(REVIEW, helper_program=program)
    assert r.returncode == 2 and '照合に失敗' in r.stderr


@pytest.mark.parametrize('field,ok', [('', False), ('共通部品: なし\n', False),
    ('共通部品: \u3000\n', False), (' 共通部品: 新規\n', False),
    ('共通部品: 新規\n共通部品: 新規\n', False), ('共通部品: なし（　）\n', False),
    ('共通部品: receipt_gate\n', True), ('共通部品: 新規\n', True),
    ('共通部品: なし（該当なし）\n', True), ('共通部品: なし判定\n', True),
    ('共通部品: なし（（））\n', False), ('共通部品: なし（ ）\n', False),
    ('共通部品: なし（()）\n', False), ('共通部品: なし（　（ ）　）\n', False)])
def test_common_part_field(check, field, ok):
    body = '直しの出所: なし\n見込み量: 1ファイル・1行\nいま起きている件数: 1件\n設計レビュー: 対象外（試験）\n' + field
    result = check(body)
    assert result.returncode == (71 if ok else 2)
    assert ('NEXT_STAGE' in result.stderr) == ok
    if not ok:
        assert result.stderr.count('\n') == 1 and '共通部品:' in result.stderr


def test_common_part_research_exempt(check):
    assert check('直しの出所: なし\n見込み量: なし（調査）\n設計レビュー: 対象外（試験）\n').returncode == 71


@pytest.mark.parametrize('field,old,new', [
    ('', "not is_research(volume[0]):\n        parts =", "(print('MUTANT', file=sys.stderr) and False):\n        parts ="),
    ('共通部品: なし\n', "parts[0] == 'なし'", "(print('MUTANT', file=sys.stderr) or False)"),
    ('調査', "not is_research(volume[0]):\n        parts =", "(print('MUTANT', file=sys.stderr) or True):\n        parts ="),
    ('共通部品: 新規\n共通部品: 新規\n', 'len(parts) != 1', "(print('MUTANT', file=sys.stderr) or len(parts) < 1)"),
    ('共通部品: \u3000\n', 'not parts[0]', "(print('MUTANT', file=sys.stderr) or False)"),
])
def test_common_part_mutations(check, field, old, new):
    research = field == '調査'
    body = '直しの出所: なし\n見込み量: ' + ('なし（調査）' if research else '1ファイル・1行') + '\nいま起きている件数: 1件\n設計レビュー: 対象外（試験）\n' + ('' if research else field)
    expected = 71 if research else 2
    assert check(body).returncode == expected
    mutant = check(body, mutation=(old, new))
    assert 'MUTANT' in mutant.stderr and mutant.returncode == (2 if research else 71)


@pytest.mark.parametrize('missing', ['いま起きている件数', '設計レビュー'])
def test_common_part_after_required_fields(check, missing):
    body = '直しの出所: なし\n見込み量: 1ファイル・1行\n'
    body += '' if missing == 'いま起きている件数' else 'いま起きている件数: 1件\n'
    body += '' if missing == '設計レビュー' else '設計レビュー: 対象外（試験）\n'
    result = check(body)
    assert result.returncode == 2 and result.stderr.startswith('拒否: ' + missing + ':')


@pytest.mark.parametrize('missing', ['いま起きている件数', '設計レビュー'])
def test_common_part_order_mutation(check, missing):
    source = (ROOT / 'lib/receipt_gate.py').read_text()
    start = source.index("    if not is_research(volume[0]):\n        parts =")
    end = source.index("  if header is None:", start)
    block = source[start:end].replace('    ', '  ', 1)
    block = block.replace("        parts =", "        print('MUTANT', file=sys.stderr)\n        parts =", 1)
    source = source[:start] + source[end:]
    anchor = "    if not reason and args.entrypoint == 'codex' and source and source[0].startswith('なし')"
    source = source.replace(anchor, block.replace("  if not is_research", "    if not reason and args.entrypoint == 'codex' and not is_research", 1) + anchor)
    body = '直しの出所: なし\n見込み量: 1ファイル・1行\n'
    body += '' if missing == 'いま起きている件数' else 'いま起きている件数: 1件\n'
    body += '' if missing == '設計レビュー' else '設計レビュー: 対象外（試験）\n'
    result = check(body, helper_program=source)
    assert 'MUTANT' in result.stderr and '共通部品:' in result.stderr


@pytest.mark.parametrize('field,old,new', [
    ('なし（（））', "re.sub(r'[（）()\\s]', '', parts[0][3:-1])", "parts[0][3:-1].strip()"),
    ('なし判定', "parts[0] == 'なし' or re.fullmatch(r'なし（.*）', parts[0]) and not re.sub(r'[（）()\\s]', '', parts[0][3:-1])", "parts[0].startswith('なし')"),
    ('なし（()）', "re.sub(r'[（）()\\s]', '', parts[0][3:-1])", "re.sub(r'[（）\\s]', '', parts[0][3:-1])"),
    ('なし（　（ ）　）', "re.sub(r'[（）()\\s]', '', parts[0][3:-1])", "re.sub(r'[（）()]', '', parts[0][3:-1])"),
])
def test_common_part_regression_mutations(check, field, old, new):
    body = '直しの出所: なし\n見込み量: 1ファイル・1行\nいま起きている件数: 1件\n設計レビュー: 対象外（試験）\n共通部品: ' + field
    mutant = check(body, mutation=(old, f"(print('MUTANT', file=sys.stderr) or {new})"))
    assert 'MUTANT' in mutant.stderr
    assert mutant.returncode == (2 if field == 'なし判定' else 71)


PATH_BASE = '直しの出所: なし\n見込み量: 1ファイル・1行\nいま起きている件数: 1件\n設計レビュー: 対象外（試験）\n共通部品: 新規\n'
IS_REF = "is_ref = bool(REF_LINE.match(line))"
EXISTS = "if not (path if path.is_absolute() else Path(workdir) / path).exists():"
RESOLVE = "Path(workdir) / path"
BOOM = ("        return missing_paths(body, workdir)", "        raise RuntimeError('boom')")
FAIL_CLOSED = ("        return [], []\n\n", "        return ['x'], []\n\n")


@pytest.fixture
def docs(tmp_path):
    (tmp_path / 'docs').mkdir()
    (tmp_path / 'docs/d.md').write_text('x')
    return tmp_path


@pytest.mark.parametrize('line', [
    '参照: {t}/docs/d.md', '見本: docs/d.md', '使う保存物: docs/d.md:12-30', '使う保存物: 保存物なし（見た場所）',
    '参照: https://example.com/a/b.md', '参照: docs/*.md', '参照: 既存/新規', '参照: 日本語/none.md', '参照: 設計書docs/none.md', '参照: .md と rev.15',
    '作る: {t}/new/file.py', '本文に {t}/new/file.py と書いただけ',
])
def test_reference_paths_positive(check, docs, line):
    r = check(PATH_BASE + line.format(t=docs) + '\n')
    assert r.returncode == 71 and 'NEXT_STAGE' in r.stderr
    assert ('注意' in r.stderr) == ('new/file.py' in line)


@pytest.mark.parametrize('line,missing', [
    ('参照: {t}/no/a.md', '/no/a.md'), ('見本: docs/none.md', 'docs/none.md'), ('使う保存物: ~/no-such-dir-xyz/a.json', '~/no-such-dir-xyz/a.json'),
    ('参照: `docs/none.md`', 'docs/none.md'), ('参照: 「docs/none.md」', 'docs/none.md'), ('  参照: docs/none.md', 'docs/none.md'),
    ('- **見本**: docs/none.md:12', 'docs/none.md'), ('参照：docs/none.md', 'docs/none.md'), ('参照: none.md', 'none.md'), ('参照: docs/none-dir/', 'docs/none-dir/'), ('参考: docs/none.md', 'docs/none.md'), ('1. 参照ファイル: docs/none.md。', 'docs/none.md'),
])
def test_reference_paths_negative_and_evasions(check, docs, line, missing):
    r = check(PATH_BASE + line.format(t=docs) + '\n')
    assert r.returncode == 2 and 'NEXT_STAGE' not in r.stderr and missing in r.stderr


@pytest.mark.parametrize('old,new,body,code', [
    (EXISTS, 'if False:', '参照: docs/none.md\n', 71),
    (IS_REF, 'is_ref = False', '参照: docs/none.md\n', 71),
    (RESOLVE, 'path', '参照: docs/d.md\n', 2),
    ('or FILE_EXT.search(token)', 'or False', '参照: none.md\n', 71),
    ('if next_to_text or', 'if False or', '参照: 日本語/none.md\n', 2),
    ('参照資料|参照|参考|', '参照資料|参照|', '参考: docs/none.md\n', 71),
    ('or token.endswith(\'/\') or', 'or', '参照: docs/none-dir/\n', 71),
])
def test_reference_paths_mutations(check, docs, old, new, body, code):
    base = check(PATH_BASE + body)
    assert base.returncode == (2 if code == 71 else 71)
    mutant = check(PATH_BASE + body, mutation=(old, new))
    assert mutant.returncode == code


def test_reference_check_failure_passes_and_closed_variant_is_caught(check, docs):
    body = PATH_BASE + '参照: docs/none.md\n'
    r = check(body, mutation=BOOM)
    assert r.returncode == 71 and '確認ができませんでした' in r.stderr
    text = (ROOT / 'lib/receipt_gate.py').read_text()
    assert text.count(BOOM[0]) == 1 and text.count(FAIL_CLOSED[0]) == 1
    closed = check(body, helper_program=text.replace(BOOM[0], BOOM[1]).replace(*FAIL_CLOSED))
    assert closed.returncode == 2


CHECK_BODY = PATH_BASE + '参照: docs/d.md\n'


@pytest.fixture
def check_only(tmp_path):
    """Real launcher with --check against a real linked worktree; a fake codex proves nothing launches."""
    import shutil
    repo, work, state = tmp_path / 'repo', tmp_path / 'work', tmp_path / 'state'
    g = ['git', '-c', 'user.email=a@b', '-c', 'user.name=t']
    repo.mkdir()
    subprocess.run(g + ['init', '-q', str(repo)], check=True)
    subprocess.run(g + ['-C', str(repo), 'commit', '-q', '--allow-empty', '-m', 'i'], check=True)
    subprocess.run(g + ['-C', str(repo), 'worktree', 'add', '-q', '-b', 'w', str(work)], check=True)
    (work / 'docs').mkdir()
    (work / 'docs/d.md').write_text('x')
    (work / 'node_modules/p').mkdir(parents=True)
    fake = tmp_path / 'fake'
    fake.mkdir()
    (fake / 'codex').write_text('#!/bin/sh\necho UNEXPECTED_CLI >&2\nexit 99\n')
    (fake / 'codex').chmod(0o755)
    tree = tmp_path / 'tree'
    for sub in ('bin', 'lib'):
        shutil.copytree(ROOT / sub, tree / sub, ignore=shutil.ignore_patterns('__pycache__', '*.bak*'))

    def run(body, *, mutation=None, args=('--check',)):
        launcher = tree / 'bin/codex-impl'
        text = (ROOT / 'bin/codex-impl').read_text()
        if mutation:
            assert text.count(mutation[0]) == 1, 'mutation must apply exactly once'
            text = text.replace(*mutation)
        launcher.write_text(text)
        prompt = tmp_path / 'p.md'
        prompt.write_text(body)
        r = subprocess.run(['bash', str(launcher), *args, str(work), str(prompt)],
                           env={**os.environ, 'HOME': str(tmp_path), 'CODEX_WATCH_DIR': str(state), 'CODEX_SUMMARY': '#120 check',
                                'PATH': f'{fake}:{os.environ["PATH"]}'}, text=True, capture_output=True, timeout=30)
        assert 'UNEXPECTED_CLI' not in r.stderr
        assert not (state.exists() and list(state.glob('*.state')))
        return r
    run.work = work
    return run


def test_check_mode(check_only):
    ok = check_only(CHECK_BODY)
    assert ok.returncode == 0 and '起動していません' in ok.stdout
    bad = check_only(PATH_BASE + '参照: docs/none.md\n')
    assert bad.returncode == 2 and 'docs/none.md' in bad.stderr
    __import__('shutil').rmtree(check_only.work / 'node_modules')
    assert check_only(CHECK_BODY).returncode == 4


@pytest.mark.parametrize('old,new', [
    ("if [[ -n \"$CHECK_ONLY\" ]]; then echo", "if false; then echo"),
    ("then CHECK_ONLY=1; shift; fi", "then CHECK_ONLY=1; fi"),
    ("CHECK_ONLY=1; shift", "CHECK_ONLY=; shift"),
])
def test_check_mode_mutations(check_only, old, new):
    assert check_only(CHECK_BODY).returncode == 0
    assert check_only(CHECK_BODY, mutation=(old, new)).returncode != 0
