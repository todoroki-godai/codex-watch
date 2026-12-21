import hashlib
import os
from pathlib import Path
import subprocess
import sys

import pytest

HELPER = Path(__file__).resolve().parents[1] / 'lib/receipt_gate.py'
REVIEW = '直しの出所: レビュー\n受領①累計: 1\n受領②件数: 0\n受領③7段: ㋑\n見込み量: 1ファイル・1行\n共通部品: 新規\n'


def run(tmp_path, body, entry='cc', *, design='設計レビュー: 対象外（試験）\n', workdir=None):
    raw = body.encode() if isinstance(body, str) else body
    if entry == 'codex' and '見込み量:'.encode() in raw and '共通部品:'.encode() not in raw:
        raw += '\n共通部品: 新規\n'.encode()
    if entry == 'codex':
        raw = design.encode() + raw
    args = [sys.executable, str(HELPER), '--entrypoint', entry]
    if workdir is not None:
        args += ['--workdir', str(workdir)]
    if entry == 'cc':
        args += ['--stdin']
    else:
        prompt = tmp_path / 'prompt'
        prompt.write_bytes(raw)
        args += ['--file', str(prompt)]
    return subprocess.run(args, input=raw, capture_output=True,
                          env={**os.environ, 'HOME': str(tmp_path), 'CODEX_WATCH_DIR': str(tmp_path)})


@pytest.mark.parametrize('body', ['なし', '直しの出所: なし\n直しの出所: なし\n', '直しの出所: \n',
    *[REVIEW.replace(line + '\n', '') for line in REVIEW.splitlines()[1:5]],
    *[REVIEW + word for word in ('Should', 'should', 'sHoUlD')], b'\xff', b'\x00'])
def test_reject(tmp_path, body):
    result = run(tmp_path, body)
    assert result.returncode == 2 and not result.stdout


@pytest.mark.parametrize('entry', ['codex', 'cc'])
def test_pass(tmp_path, entry):
    result = run(tmp_path, REVIEW, entry)
    assert result.returncode == 0
    original = ('設計レビュー: 対象外（試験）\n' if entry == 'codex' else '') + REVIEW
    assert result.stdout == f'receipt-gate v1 pass sha256={hashlib.sha256(original.encode()).hexdigest()}\n'.encode()


def test_shared_guidance(tmp_path):
    body = '直しの出所: なし\n指摘を反映\n'
    codex = run(tmp_path, body, 'codex')
    cc = run(tmp_path, body, 'cc')
    assert codex.stderr == cc.stderr
    assert '出所を「レビュー…」に直し、受領の3行を書く必要があります。語で見ているだけ・言い換えは通る。調査・集計'.encode() in cc.stderr


@pytest.mark.parametrize('entry', ['codex', 'cc'])
@pytest.mark.parametrize('volume', ['', '見込み量: 1ファイル・1行\n見込み量: 2ファイル・2行',
    ' 見込み量: 1ファイル・1行', '見込み量：1ファイル・1行',
    '見込み量: ファイル・行', '見込み量: 1ファイル', '見込み量: 1行', '見込み量: なし', '見込み量: なし（　）',
    '見込み量: なし（3ファイル・20行）', '見込み量: なし（20行・3ファイル）'])
def test_volume_reject(tmp_path, entry, volume):
    result = run(tmp_path, '直しの出所: なし\n' + volume, entry)
    assert result.returncode == 2 and '見込み量:' in result.stderr.decode()


@pytest.mark.parametrize('entry', ['codex', 'cc'])
@pytest.mark.parametrize('volume', ['見込み量: 16ファイル・90行', '見込み量: なし（調査のみ）',
    '見込み量: なし（調べとシートへの1行の追記だけ）', '見込み量: なし（3行目を直す）',
    '見込み量: なし（1ファイルの調査）'])
def test_volume_pass(tmp_path, entry, volume):
    assert run(tmp_path, '直しの出所: なし\nいま起きている件数: 1件\n' + volume, entry).returncode == 0


@pytest.mark.parametrize('count', ['', 'いま起きている件数: 1件\nいま起きている件数: 2件',
    'いま起きている件数: 件', 'いま起きている件数: 1', 'いま起きている件数: 0件',
    'いま起きている件数: 3件中0件', 'いま起きている件数: 3件中０件',
    ' いま起きている件数: 1件', 'いま起きている件数：1件'])
def test_count_reject(tmp_path, count):
    result = run(tmp_path, '直しの出所: なし\n見込み量: 1ファイル・1行\n共通部品: 新規\n' + count, 'codex')
    assert result.returncode == 2 and 'いま起きている件数:' in result.stderr.decode()


@pytest.mark.parametrize('body,entry', [
    ('直しの出所: なし\n見込み量: 1ファイル・1行\nいま起きている件数: 1件', 'codex'),
    ('直しの出所: なし\n見込み量: 1ファイル・1行\nいま起きている件数: 10件中2件', 'codex'),
    ('直しの出所: なし\n見込み量: 1ファイル・1行\nいま起きている件数: 10件', 'codex'),
    ('直しの出所: なし\n見込み量: 1ファイル・1行\nいま起きている件数: 0件（理由: 必要）', 'codex'),
    ('直しの出所: なし\n見込み量: 1ファイル・1行\nいま起きている件数: １件', 'codex'),
    (REVIEW, 'codex'), ('直しの出所: なし\n見込み量: なし（調査）', 'codex'),
    ('直しの出所: なし\n見込み量: 1ファイル・1行', 'cc')])
def test_count_pass(tmp_path, body, entry):
    assert run(tmp_path, body, entry).returncode == 0


@pytest.mark.parametrize('design', ['', '設計レビュー: \n', '設計レビュー: 対象外（　）\n',
                                   '設計レビュー: missing\n', '設計レビュー: ../outside\n',
                                   '設計レビュー: 対象外（調査）\n設計レビュー: 対象外（試験）\n'])
def test_design_review_field(tmp_path, design):
    result = run(tmp_path, REVIEW, 'codex', design=design)
    assert result.returncode == 2 and not result.stdout and '設計レビュー:'.encode() in result.stderr


@pytest.mark.parametrize('kind,first,problem', [
    ('設計', '実装着手可', ''), ('コード', '実装着手可', '種別'),
    ('設計', '設計修正要', '1行目'), ('設計', '判定保留: 理由', '1行目'),
    ('設計', '実装着手可', '不一致'), ('設計', '実装着手可', '読めません'),
    ('設計', '実装着手可 ', '受領できません'),
])
def test_design_review_run(tmp_path, kind, first, problem):
    sha, digest = 'a' * 40, 'b' * 64
    (tmp_path / 'review run.state').write_text(f'kind_label={kind}\nhead_sha={sha}\ncontent_hash={digest}\n')
    report = tmp_path / 'review run.report'
    if problem == '読めません':
        report.mkdir()
    else:
        claim = 'c' * 64 if problem == '不一致' else digest
        report.write_bytes(f'{first}\r\nread_sha={sha}\r\ncontent_hash={claim}\r\n'.encode())
    result = run(tmp_path, REVIEW, 'codex', design='設計レビュー: review run\n')
    assert result.returncode == (2 if problem else 0)
    assert problem.encode() in result.stderr


@pytest.mark.parametrize('case,expected', [
    ('missing', 2), ('valid', 0), ('one-number', 2), ('none', 0),
    ('other-workdir', 0), ('review-run', 0), ('broken', 0), ('request-none', 0),
    ('cc', 0), ('old', 2), ('first-source', 0), ('indent', 2), ('duplicate', 2),
    ('split-numbers', 2), ('no-log', 0), ('invalid-utf8', 0), ('bad-state', 0), ('alias', 2),
])
def test_overdesign_check(tmp_path, case, expected):
    work = tmp_path / 'work'
    work.mkdir()
    recorded_work = tmp_path if case == 'other-workdir' else work
    if case == 'alias':
        recorded_work = tmp_path / 'alias'
        recorded_work.symlink_to(work, target_is_directory=True)
    state = f'workdir={recorded_work}\nstarted_at=1\n'
    if case == 'review-run':
        state += 'review_target=anything\n'
    (tmp_path / 'old.state').write_text(state)
    if case == 'bad-state':
        (tmp_path / 'old.state').write_bytes(b'\xff')
    source = 'なし' if case in ('none', 'first-source') else 'レビュー巡1'
    log = tmp_path / 'old.log'
    if case == 'broken':
        log.mkdir()
    elif case == 'invalid-utf8':
        log.write_bytes(b'\xff')
    elif case != 'no-log':
        log.write_text(f'直しの出所: {source}\n' + ('直しの出所: レビュー\n' if case == 'first-source' else ''))
    body = REVIEW
    if case == 'request-none':
        body = '直しの出所: なし\n見込み量: 1ファイル・1行\nいま起きている件数: 1件\n'
    tail = {'valid': '過剰の点検: 3件／1件\n', 'one-number': '過剰の点検: 3件\n',
            'indent': ' 過剰の点検: 3件／1件\n', 'duplicate': '過剰の点検: 3件／1件\n' * 2,
            'split-numbers': '過剰の点検: 3件\n1件\n'}.get(case, '')
    result = run(tmp_path, body + tail, 'cc' if case == 'cc' else 'codex', workdir=work)
    assert result.returncode == expected
    if expected == 2:
        assert len(result.stderr.decode().splitlines()) == 1
        assert '自己申告で迂回できる' in result.stderr.decode()


@pytest.mark.parametrize('bad', ['log', 'state'])
@pytest.mark.parametrize('reverse', [False, True])
def test_review_skips_unreadable_records(tmp_path, monkeypatch, bad, reverse):
    monkeypatch.syspath_prepend(str(HELPER.parent))
    import receipt_gate
    work = tmp_path / 'work'
    work.mkdir()
    for name in ('a', 'b'):
        (tmp_path / f'{name}.state').write_text(f'workdir={work}\nstarted_at=1\n')
    (tmp_path / 'b.log').write_text('直しの出所: レビュー\n')
    if bad == 'state':
        (tmp_path / 'a.state').write_bytes(b'\xff')
    original = Path.glob
    monkeypatch.setattr(Path, 'glob', lambda self, pattern: iter(sorted(original(self, pattern), reverse=reverse)))
    assert receipt_gate.previous_review(tmp_path, work)


def test_overrun_clock_after_enumeration(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(HELPER.parent))
    import receipt_gate
    (tmp_path / 'a.state').write_text(f'workdir={tmp_path}\nstarted_at=2\n')
    (tmp_path / 'a.report').write_text('停止: 見込み超過\n')
    clock = iter([1, 2])
    original = Path.glob
    monkeypatch.setattr(Path, 'glob', lambda self, pattern: (next(clock) and p for p in original(self, pattern)))
    monkeypatch.setattr(receipt_gate.time, 'time', lambda: next(clock))
    assert receipt_gate.previous_overrun(tmp_path, tmp_path)


def test_history_round_is_not_a_review_source(tmp_path):
    result = run(tmp_path, '直しの出所: なし\n経緯: 巡1→巡2\n見込み量: 1ファイル・1行\n共通部品: 新規\n')
    assert result.returncode == 0


@pytest.mark.parametrize('line', ['レビュー巡1の修正', '巡2の直し', '巡3の Must を直す'])
def test_review_round_still_requires_receipt(tmp_path, line):
    result = run(tmp_path, '直しの出所: なし\n' + line + '\n見込み量: 1ファイル・1行\n共通部品: 新規\n')
    assert result.returncode == 2 and 'レビュー'.encode() in result.stderr
