import hashlib
import os
from pathlib import Path
import subprocess
import sys

import pytest

HELPER = Path(__file__).resolve().parents[1] / 'lib/receipt_gate.py'
REVIEW = '直しの出所: レビュー\n受領①累計: 1\n受領②件数: 0\n受領③7段: ㋑\n見込み量: 1ファイル・1行\n'


def run(tmp_path, body, entry='cc'):
    raw = body.encode() if isinstance(body, str) else body
    args = [sys.executable, str(HELPER), '--entrypoint', entry]
    if entry == 'cc':
        args += ['--stdin']
    else:
        prompt = tmp_path / 'prompt'
        prompt.write_bytes(raw)
        args += ['--file', str(prompt)]
    return subprocess.run(args, input=raw, capture_output=True, env={**os.environ, 'HOME': str(tmp_path)})


@pytest.mark.parametrize('body', ['なし', '直しの出所: なし\n直しの出所: なし\n', '直しの出所: \n',
    *[REVIEW.replace(line + '\n', '') for line in REVIEW.splitlines()[1:]],
    *[REVIEW + word for word in ('Should', 'should', 'sHoUlD')], b'\xff', b'\x00'])
def test_reject(tmp_path, body):
    result = run(tmp_path, body)
    assert result.returncode == 2 and not result.stdout


@pytest.mark.parametrize('entry', ['codex', 'cc'])
def test_pass(tmp_path, entry):
    result = run(tmp_path, REVIEW, entry)
    assert result.returncode == 0
    assert result.stdout == f'receipt-gate v1 pass sha256={hashlib.sha256(REVIEW.encode()).hexdigest()}\n'.encode()


def test_shared_guidance(tmp_path):
    body = '直しの出所: なし\n指摘を反映\n'
    codex = run(tmp_path, body, 'codex')
    cc = run(tmp_path, body, 'cc')
    assert codex.stderr == cc.stderr
    assert '出所を「レビュー…」に直し、受領の3行を書く必要があります。語で見ているだけ・言い換えは通る。調査・集計'.encode() in cc.stderr


@pytest.mark.parametrize('entry', ['codex', 'cc'])
@pytest.mark.parametrize('volume', ['', '見込み量: 1ファイル・1行\n見込み量: 2ファイル・2行',
    ' 見込み量: 1ファイル・1行', '見込み量：1ファイル・1行',
    '見込み量: ファイル・行', '見込み量: 1ファイル', '見込み量: 1行', '見込み量: なし', '見込み量: なし（　）'])
def test_volume_reject(tmp_path, entry, volume):
    result = run(tmp_path, '直しの出所: なし\n' + volume, entry)
    assert result.returncode == 2 and '見込み量:' in result.stderr.decode()


@pytest.mark.parametrize('entry', ['codex', 'cc'])
@pytest.mark.parametrize('volume', ['見込み量: 16ファイル・90行', '見込み量: なし（調査のみ）'])
def test_volume_pass(tmp_path, entry, volume):
    assert run(tmp_path, '直しの出所: なし\nいま起きている件数: 1件\n' + volume, entry).returncode == 0


@pytest.mark.parametrize('count', ['', 'いま起きている件数: 1件\nいま起きている件数: 2件',
    'いま起きている件数: 件', 'いま起きている件数: 1', 'いま起きている件数: 0件',
    'いま起きている件数: 3件中0件', 'いま起きている件数: 3件中０件',
    ' いま起きている件数: 1件', 'いま起きている件数：1件'])
def test_count_reject(tmp_path, count):
    result = run(tmp_path, '直しの出所: なし\n見込み量: 1ファイル・1行\n' + count, 'codex')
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
