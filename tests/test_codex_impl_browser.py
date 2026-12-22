"""Exercise codex-impl with fake Chromium, CDP, AWS, and Codex commands."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import time

import pytest

from test_codex_impl_aws import executable
from test_codex_dispatch_model import COMMIT_LINE, DECISION_LINE, DESIGN_LINE, GREP_LINE, LOCAL_TEST_LINE, OTHER_LLM_LINE

ROOT = Path(os.environ.get('CODEX_BROWSER_TEST_ROOT', Path(__file__).resolve().parents[1]))
TEMPLATE = Path(__file__).resolve().parents[1] / 'templates/browser-cdp.md'
SOURCE = '直しの出所: なし\n見込み量: 1ファイル・1行\nいま起きている件数: 1件\n設計レビュー: 対象外（試験）\n共通部品: 新規\n削れるか: 削れるものなし（試験）\n'
HASH_SUFFIX = ('\n同じかの確かめ（作った結果・写し・反映先が元と一致するか）は、両側を同じ並び・同じ形で要約したハッシュと件数の一致で済ませ、全件を読んで1件ずつ照合しない。ずれたときだけ中身を開いて差を探す。\n').encode()
OVERRUN_SUFFIX = '\n見込み量の超過で止まるときは、報告の1行目を `停止: 見込み超過` とだけ書く。既存の試験の期待値を今回の変更に合わせて直す分は見込み量に数えず、直した試験のファイル数と行数を報告に書く（新しく足す試験は数える）\n'.encode()
BROWSER = r'''
import base64, hashlib, json, os, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

argv = sys.argv[1:]
profile = Path(next(arg.partition('=')[2] for arg in argv if arg.startswith('--user-data-dir=')))
port = os.environ['TEST_PORT']
root = Path(os.environ['TEST_ROOT'])
(root / f'browser-{port}').write_text(json.dumps([sys.argv[0], *argv]))
mode = os.environ['TEST_BROWSER_MODE']
if mode == 'exit':
    sys.exit(9)
if mode == 'no-marker':
    time.sleep(12)
    sys.exit(0)
if mode == 'cdp':
    class CDP(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == '/json/version':
                (root / f'version-{tag}').touch()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(answer.read_bytes())
                return
            assert self.path == path
            key = self.headers['Sec-WebSocket-Key'] + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
            self.send_response(101)
            self.send_header('Upgrade', 'websocket')
            self.send_header('Connection', 'Upgrade')
            self.send_header('Sec-WebSocket-Accept', base64.b64encode(hashlib.sha1(key.encode()).digest()).decode())
            self.end_headers()
            self.connection.settimeout(4)
            opcode, size = self.rfile.read(2)
            assert opcode == 0x81 and size & 128
            mask = self.rfile.read(4)
            payload = bytes(byte ^ mask[i % 4] for i, byte in enumerate(self.rfile.read(size & 127)))
            command = json.loads(payload)
            (root / f'command-{tag}').write_bytes(payload)
            assert command['method'] == 'Browser.close'
            reject = (root / f'reject-{tag}').exists()
            response = json.dumps(dict(id=command['id'], **({'error': {'message': 'test rejection'}}
                                                          if reject else {'result': {}}))).encode()
            self.wfile.write(bytes([0x81, len(response)]) + response)
            self.server.done = not reject

    tag = port
    server = HTTPServer(('127.0.0.1', 0), CDP)
    server.timeout, server.done = 0.05, False
    port = str(server.server_port)
path = f'/devtools/browser/{port}'
url = f'ws://127.0.0.1:{port}{path}'
if mode == 'mismatch':
    url += '-foreign'
answer = root / f'cdp-{port}'
answer.write_text(json.dumps({'webSocketDebuggerUrl': url}))
marker = profile / 'DevToolsActivePort'
if mode == 'partial':
    marker.write_text(port + '\n')
    time.sleep(0.25)
    with marker.open('a') as stream:
        stream.write(path + '\n')
else:
    marker.write_text(f'{port}\n{path}\n')
if mode == 'live':
    time.sleep(3)
if mode == 'cdp':
    deadline = time.monotonic() + 20
    with server:
        while not server.done and not (root / f'stop-{tag}').exists() and time.monotonic() < deadline:
            server.handle_request()
    (root / f'browser-exit-{tag}').touch()
'''


@pytest.fixture
def launch(tmp_path):
    fake, work, home, state = (tmp_path / name for name in ('bin', 'work tree', 'home', 'state'))
    for folder in (fake, work, home, state):
        folder.mkdir()
    chromium = tmp_path / 'chrome headless shell'
    executable(chromium, BROWSER)
    executable(fake / 'git', """import os, sys
if '--absolute-git-dir' in sys.argv: print('/repo/.git/worktrees/test')
elif '--git-common-dir' in sys.argv: print('/repo/.git')
elif 'show' in sys.argv: os.execv('/usr/bin/git', ['/usr/bin/git', *sys.argv[1:]])
else: sys.exit(1)
""")
    executable(fake / 'aws', 'raise SystemExit(1)\n')
    executable(fake / 'gh', 'raise SystemExit(99)\n')
    executable(fake / 'timeout', r'''
import json, os, sys
from pathlib import Path
Path(os.environ['TEST_ROOT'], 'timeout-' + os.environ['TEST_PORT']).write_text(json.dumps(sys.argv[1:]))
os.execv(sys.argv[4], sys.argv[4:])
''')
    executable(fake / 'curl', r'''
import os, sys
from pathlib import Path
import urllib.parse
argv = sys.argv[1:]
url = urllib.parse.urlsplit(argv[-1])
assert url.scheme == 'http' and url.hostname == '127.0.0.1' and url.path == '/json/version'
assert argv[argv.index('--noproxy') + 1] == '*'
assert 0 < float(argv[argv.index('--max-time') + 1]) <= 10
root = Path(os.environ['TEST_ROOT'])
with (root / ('queries-' + os.environ['TEST_PORT'])).open('a') as stream:
    stream.write(str(url.port) + '\n')
answer = root / f'cdp-{url.port}'
if not answer.exists(): sys.exit(7)
print(answer.read_text())
''')
    executable(fake / 'node', f'''
import os, sys
from pathlib import Path
Path(os.environ['TEST_ROOT'], 'shutdown-node-' + os.environ['TEST_PORT']).touch()
if os.environ['TEST_BROWSER_MODE'] == 'cdp':
    os.execv({shutil.which("node")!r}, [sys.argv[0], *sys.argv[1:]])
''')
    executable(fake / 'codex', r'''
import json, os, sys, time
from pathlib import Path
if sys.argv[1:] == ['--version']:
    print('codex-cli 0.172.0')
    sys.exit(0)
root = Path(os.environ['TEST_ROOT'])
port = os.environ['TEST_PORT']
if 'TEST_TURNS' in os.environ:
    turns = json.loads(os.environ['TEST_TURNS'])
    calls = root / 'calls'
    index = len(calls.read_text().splitlines()) if calls.exists() else 0
    if index >= len(turns):
        sys.exit(99)
    body, status, filtered = turns[index]
    if os.environ['TEST_PAUSE'] == '1' and index == 0:
        config = Path(os.environ['HOME']) / '.codex/config.toml'
        config.parent.mkdir(exist_ok=True)
        config.write_bytes(b'service_tier="fast"\n# changed after launch\n')
    print('OpenAI Codex v0.175.0\n--------\nsession id: 00000000-0000-0000-0000-000000000123\n--------', flush=True)
    with calls.open('a') as stream:
        print(json.dumps([os.getppid(), sys.argv[1:]]), file=stream, flush=True)
    if os.environ['TEST_PAUSE'] == '1' and index == 1:
        deadline = time.monotonic() + 10
        while not (root / 'resume-release').exists() and time.monotonic() < deadline:
            time.sleep(0.02)
    if body is not None:
        Path(sys.argv[sys.argv.index('-o') + 1]).write_bytes(body.encode())
        print('codex\n' + body + '\ntokens used\n100')
    if filtered:
        print('This content was flagged for possible cybersecurity risk')
    sys.exit(status)
(root / f'launch-{port}').touch()
(root / f'prompt-{port}.tmp').write_bytes(sys.stdin.buffer.read())
(root / f'prompt-{port}.tmp').rename(root / f'prompt-{port}')
if os.environ['TEST_BROWSER_MODE'] == 'cdp':
    deadline = time.monotonic() + 10
    while not (root / f'release-{port}').exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    Path(sys.argv[sys.argv.index('-o') + 1]).write_text('original Codex report')
    sys.exit(7)
''')

    cdp_tags = set()

    def run(tail, *, port=41321, mode='ok', override=chromium, opt_out='0', turns=None, pause=False, header=SOURCE):
        if mode == 'cdp':
            cdp_tags.add(port)
        prompt = tmp_path / f'input {port}.md'
        original = (header + tail).encode('utf-8')
        prompt.write_bytes(original)
        env = {k: v for k, v in os.environ.items() if not k.startswith(('AWS_', 'CODEX_', 'GH_', 'GITHUB_'))}
        if 'CODEX_BROWSER_TRACE' in os.environ:
            env['CODEX_BROWSER_TRACE'] = os.environ['CODEX_BROWSER_TRACE']
        env.update(PATH=f'{fake}:{os.environ["PATH"]}', HOME=str(home),
                   CODEX_WATCH_DIR=str(state), CODEX_SUMMARY='#0', CODEX_SKILLS_FILTER='off',
                   CODEX_IMPL_ALLOW_MISSING_NODE_MODULES='1', CODEX_SOL_REASON='設計:試験', CODEX_MODEL_REASON='設計判断', CODEX_IMPL_MODEL='gpt-6.2-sol', CODEX_IMPL_NO_BROWSER=opt_out, CODEX_IMPL_TRANSPORT="exec",
                   TEST_ROOT=str(tmp_path), TEST_PORT=str(port), TEST_BROWSER_MODE=mode)
        if override is not None:
            env['CODEX_IMPL_CHROMIUM'] = str(override)
        if turns is not None:
            env.update(TEST_TURNS=json.dumps(turns), TEST_PAUSE=str(int(pause)))
        result = subprocess.run([str(ROOT / 'bin/codex-impl'), str(work), str(prompt), 'browser test'],
                                env=env, capture_output=True, text=True, timeout=15)
        assert prompt.read_bytes() == original
        return result, original

    yield run, work, home, state
    for tag in cdp_tags:
        (tmp_path / f'release-{tag}').touch()
        (tmp_path / f'stop-{tag}').touch()


def launched_prompt(tmp_path, port):
    capture = tmp_path / f'prompt-{port}'
    deadline = time.monotonic() + 5
    while not capture.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert capture.exists(), 'Codex stub did not receive the prompt'
    note, _, body = capture.read_bytes().partition(b'\n')
    assert note.decode() == DECISION_LINE
    note, _, body = body.partition(b'\n')
    assert note.decode() == OTHER_LLM_LINE
    note, _, body = body.partition(b'\n')
    assert note.decode() == DESIGN_LINE
    note, _, body = body.partition(b'\n')
    assert note.decode() == LOCAL_TEST_LINE
    note, _, body = body.partition(b'\n')
    assert note.decode() == GREP_LINE
    note, _, body = body.partition(b'\n')
    assert note.decode() == COMMIT_LINE
    note, _, body = body.partition(b'\n')
    assert '試験・ログの長い出力' in note.decode()
    return body


@pytest.mark.parametrize('case,tail,header', [
    ('stopped', '', '停止: 見込み超過'), ('raw', '', '停止: 見込み超過'),
    ('review', '', '停止: 見込み超過'), ('alias', '', '停止: 見込み超過'),
    ('indented', ' 前回の止まり: 範囲を縮小\n', '停止: 見込み超過'),
    ('empty', '前回の止まり: 　\n', '停止: 見込み超過'),
    ('bold', '', '**停止: 見込み超過**'),
    ('code', '', '`停止: 見込み超過`'),
    ('heading', '', '## 停止: 見込み超過'),
    ('wide-colon', '', '停止： 見込み超過'),
    ('mixed-suffix', '', '\t>　__停止: 見込み超過（ファイル数）__  '),
    ('no-space-wide', '', '停止：見込み超過'), ('no-space', '', '停止:見込み超過'),
    ('bold-wide', '', '**停止：見込み超過**'), ('wide-space', '', '停止：　見込み超過'),
    ('bullet-minus', '', '- 停止: 見込み超過'), ('bullet-plus', '', '+ 停止: 見込み超過'),
    ('number-dot', '', '1. 停止: 見込み超過'), ('number-paren', '', '1) 停止: 見込み超過'),
    ('suffix-detail', '', '停止: 見込み超過（12ファイル）'), ('period', '', '停止: 見込み超過。'),
    ('suffix-ascii', '', '停止: 見込み超過(12ファイル)'),
])
def test_overrun_refusal(launch, tmp_path, case, tail, header):
    run, work, _, state = launch
    if case == 'alias':
        alias = tmp_path / 'alias'
        alias.symlink_to(work, target_is_directory=True)
        work = alias
    now = int(time.time())
    stop = '停止: 見込み超過'
    (state / 'old.state').write_text(f'workdir={work}\nstarted_at={now - 2}\n')
    (state / 'old.report').write_text('途中報告\n' if case == 'raw' else f'\n\n{header}\n理由\n')
    if case == 'raw':
        (state / 'old.report.raw').write_text(stop + '\n')
    if case == 'review':
        (state / 'new.state').write_text(f'workdir={work}\nstarted_at={now - 1}\nreview_target=\n')
        (state / 'new.report').write_text('レビュー完了\n')
    result, original = run(tail, opt_out='1')
    assert result.returncode == 2 and '前回の止まり:' in result.stderr
    assert not (tmp_path / 'launch-41321').exists()
    row = json.loads((state / 'receipt-gate-stops.log').read_text())
    assert row['match'] == stop and Path(row['snapshot']).read_bytes() == original


@pytest.mark.parametrize('case', [
    'normal', 'reason', 'newer', 'elsewhere', 'expired', 'unreadable', 'later-line', 'not-stopped', 'none', 'denial',
])
def test_overrun_positive(launch, tmp_path, case):
    run, work, _, state = launch
    now = int(time.time())
    if case != 'normal':
        prior = tmp_path if case == 'elsewhere' else work
        started = now - (86405 if case == 'expired' else 2)
        (state / 'old.state').write_text(f'workdir={prior}\nstarted_at={started}\n')
        report = state / 'old.report'
        if case == 'unreadable':
            report.mkdir()
        else:
            prefix = '正常終了\n' if case == 'later-line' else ''
            report.write_text({'not-stopped': '停止しませんでした\n', 'none': '停止: 見込み超過なし\n',
                               'denial': '停止: 見込み超過ではありません\n'}.get(case, prefix + '停止: 見込み超過\n'))
    if case == 'newer':
        (state / 'new.state').write_text(f'workdir={work}\nstarted_at={now - 1}\n')
        (state / 'new.report').write_text('正常終了\n')
    tail = '前回の止まり: 対象が広かったため範囲を縮小\n' if case == 'reason' else ''
    result, original = run(tail, opt_out='1')
    assert result.returncode == 0, result.stderr
    assert launched_prompt(tmp_path, 41321) == original + HASH_SUFFIX + OVERRUN_SUFFIX
    assert not (state / 'receipt-gate-stops.log').exists()


def assert_browser_launch(launch, tmp_path, result, original, port):
    _, work, _, state = launch
    assert result.returncode == 0, result.stderr
    run_id = result.stdout.strip()
    run_dir = work / '_work/codex-browser' / run_id
    profile = run_dir / 'profile'
    results = run_dir / 'results'
    assert results.is_dir() and results != profile
    fields = dict(line.split('=', 1) for line in (state / f'{run_id}.state').read_text().splitlines())
    assert fields['browser_port'] == str(port)
    assert fields['prompt'] == str(tmp_path / f'input {port}.md')
    argv = json.loads((tmp_path / f'browser-{port}').read_text())
    assert argv[1:] == [
        '--remote-debugging-port=0', '--remote-debugging-address=127.0.0.1',
        f'--user-data-dir={profile}', '--no-first-run', 'about:blank',
    ]
    timeout_args = tmp_path / f'timeout-{port}'
    assert timeout_args.exists(), 'Chromium did not run under timeout'
    assert json.loads(timeout_args.read_text()) == ['-k', '10', '5400', *argv]
    assert (profile / 'DevToolsActivePort').read_text().splitlines() == [
        str(port), f'/devtools/browser/{port}',
    ]
    assert set((tmp_path / f'queries-{port}').read_text().splitlines()) == {str(port)}
    block = TEMPLATE.read_text().split('## 依頼文に貼る定型\n\n```\n', 1)[1].split('\n- （ログイン', 1)[0]
    block = '\n'.join(line for line in block.splitlines() if not line.startswith('- （宣言ファイルがあるとき）'))
    expected = (block.replace('<ポート>', str(port)).replace('<許す URL の一覧>', 'この依頼文に書かれた URL だけ')
                .replace('<結果の置き場>', str(results)))
    assert launched_prompt(tmp_path, port) == original + b'\n\n' + expected.encode() + b'\n' + HASH_SUFFIX + OVERRUN_SUFFIX
    assert '会員の行が1件作られることだけは許す' not in expected
    assert 'ブラウザ（CDP）への接続先は localhost だけ。ブラウザで開いてよい画面は' in expected
    assert '5行続いたら止まって報告する' in expected
    return argv[0]


@pytest.mark.parametrize('content,allowed', [
    pytest.param('# comment\n  https://login.example/a  \n\n https://redirect.example/b\n',
                 'https://login.example/a、https://redirect.example/b、この依頼文に書かれた URL', id='multiple'),
    pytest.param('  # comment\n \n', 'この依頼文に書かれた URL だけ', id='empty'),
])
@pytest.mark.parametrize('committed', [True, False], ids=['main', 'worktree-only'])
def test_declared_browser_urls(launch, tmp_path, content, allowed, committed):
    run, work, _, _ = launch
    subprocess.run(['/usr/bin/git', 'init', '-q', str(work)], check=True)
    declaration = work / '.claude/codex-browser-urls'
    declaration.parent.mkdir()
    declaration.write_text(content)
    if committed:
        subprocess.run(['/usr/bin/git', '-C', str(work), 'add', '.claude/codex-browser-urls'], check=True)
        subprocess.run(['/usr/bin/git', '-C', str(work), '-c', 'user.name=Test', '-c', 'user.email=test@example.com',
                        'commit', '-qm', 'test'], check=True)
        subprocess.run(['/usr/bin/git', '-C', str(work), 'update-ref', 'refs/remotes/origin/main', 'HEAD'], check=True)
        declaration.write_text('https://worktree-only.example/\n')
    result, _ = run('撮影 https://task.example/')
    assert result.returncode == 0, result.stderr
    prompt = launched_prompt(tmp_path, 41321).decode()
    if not committed:
        allowed = 'この依頼文に書かれた URL だけ'
    assert f'ブラウザで開いてよい画面は {allowed}。' in prompt
    permission = 'updater-index の dev・stg の画面に確認専用アカウントでログインした直後に、会員の行が1件作られることだけは許す。本番・他の操作（保存・承認・送信）は禁止。依頼文が会員行の作成も明示的に禁じていれば依頼文に従う。'
    assert (permission in prompt) == (committed and bool(content.strip()) and 'https://' in content)
    assert 'https://worktree-only.example/' not in prompt
    assert 'ブラウザに繋げないときは、出たエラーをそのまま書いて止まる' in prompt
    assert '確かめられない（理由）' in prompt and '5行続いたら止まって報告する' in prompt
    assert f"結果の置き場は {work / '_work/codex-browser' / result.stdout.strip() / 'results'}" in prompt


def test_only_origin_main_declarations_are_trusted(launch, tmp_path):
    run, work, _, _ = launch
    subprocess.run(['/usr/bin/git', 'init', '-q', str(work)], check=True)
    declaration = work / '.claude/codex-browser-urls'
    declaration.parent.mkdir()
    declaration.write_text('')
    subprocess.run(['/usr/bin/git', '-C', str(work), 'add', str(declaration)], check=True)
    subprocess.run(['/usr/bin/git', '-C', str(work), '-c', 'user.name=Test', '-c', 'user.email=test@example.com',
                    'commit', '-qm', 'empty declaration'], check=True)
    subprocess.run(['/usr/bin/git', '-C', str(work), 'update-ref', 'refs/remotes/origin/main', 'HEAD'], check=True)
    declaration.write_text('https://untrusted.example/\n')
    subprocess.run(['/usr/bin/git', '-C', str(work), 'add', str(declaration)], check=True)
    subprocess.run(['/usr/bin/git', '-C', str(work), '-c', 'user.name=Test', '-c', 'user.email=test@example.com',
                    'commit', '-qm', 'untrusted declaration'], check=True)
    result, _ = run('撮影 https://task.example/')
    assert result.returncode == 0, result.stderr
    prompt = launched_prompt(tmp_path, 41321).decode()
    assert 'https://untrusted.example/' not in prompt
    assert '会員の行が1件作られることだけは許す' not in prompt


@pytest.mark.parametrize('word', [
    'PlAyWrIgHt', 'CHROMIUM', 'connectOverCDP', 'STYLE-DIFF', 'RUN.SH DEV', 'run.sh stg',
    'https://DATA.STG.UPDATER.CO.JP/', 'admin-dev.', 'admin-stg.',
    'HTTPS://DEV.example.com', 'https://stg.example.com', '見本照合', '撮影', 'スクリーンショット', 'Screenshot',
])
def test_trigger(launch, tmp_path, word):
    run, *_ = launch
    result, original = run(f'指示\r\n\r\n{word}')
    assert_browser_launch(launch, tmp_path, result, original, 41321)


@pytest.mark.parametrize('body,opt_out', [
    pytest.param('テストを確認', '0', id='no-word'),
    ('127.0.0.1:41000 の説明', '0'),
    ('CONNECTOVERCDP http://127.0.0.1:41000\n撮影', '0'),
    ('connectOverCDP\n実行ファイルも不要', '1'),
    ('https://example.com/runXsh dev と https://devXexample.com', '0'),
    ('.claude/skills/test-login/SKILL.md の記述を直す', '0'),
    ('release の手順の画面確認の段を直す', '0'),
    ('basic-auth の説明を書き直す', '0'),
    ('画面を開く手順の誤字を直す', '0'),
])
def test_skip(launch, tmp_path, body, opt_out):
    run, work, _, state = launch
    result, original = run(body, opt_out=opt_out, override=tmp_path / 'absent')
    assert result.returncode == 0, result.stderr
    assert launched_prompt(tmp_path, 41321) == original + HASH_SUFFIX + OVERRUN_SUFFIX
    assert 'browser_port=' not in (state / f'{result.stdout.strip()}.state').read_text()
    assert not (work / '_work').exists()
    assert not list(tmp_path.glob('browser-*'))
    assert not (tmp_path / 'shutdown-node-41321').exists()


def test_manual_requires_numeric_port(launch, tmp_path):
    run, *_ = launch
    result, original = run('connectOverCDP http://127.0.0.1:<ポート>', mode='partial')
    assert_browser_launch(launch, tmp_path, result, original, 41321)


def test_highest_numeric_revision(launch, tmp_path):
    run, _, home, _ = launch
    cache = home / 'Library/Caches/ms-playwright'
    for revision in ('999', '1000', '1001x'):
        binary = cache / f'chromium_headless_shell-{revision}/chrome-headless-shell-mac-arm64/chrome-headless-shell'
        binary.parent.mkdir(parents=True)
        executable(binary, BROWSER)
    result, original = run('撮影', override=None)
    actual = assert_browser_launch(launch, tmp_path, result, original, 41321)
    assert 'chromium_headless_shell-1000/' in actual


@pytest.mark.parametrize('mode', ['missing', 'exit', 'mismatch'])
def test_browser_failure(launch, tmp_path, mode):
    run, _, _, state = launch
    if mode == 'missing':
        result, _ = run('screenshot', override=tmp_path / 'absent')
    else:
        result, _ = run('screenshot', mode=mode)
    assert result.returncode != 0, result.stderr
    assert 'Chromium' in result.stderr
    assert not list(state.glob('*.state'))
    assert not (tmp_path / 'launch-41321').exists()


def test_ready_deadline(launch, tmp_path):
    run, _, _, state = launch
    result, _ = run('screenshot', mode='no-marker')
    assert result.returncode != 0
    assert 'Chromium の準備が10秒以内に完了しませんでした' in result.stderr
    assert (tmp_path / 'browser-41321').exists()
    assert not (tmp_path / 'launch-41321').exists()
    assert not list(state.glob('*.state'))


@pytest.mark.parametrize('second_mode', ['ok', 'exit'])
def test_concurrent(launch, tmp_path, second_mode):
    run, _, _, state = launch
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(run, '撮影する', port=41321, mode='live')
        second = pool.submit(run, '撮影する', port=41322, mode=second_mode)
        result1, original1 = first.result()
        result2, original2 = second.result()
    assert_browser_launch(launch, tmp_path, result1, original1, 41321)
    if second_mode == 'ok':
        assert_browser_launch(launch, tmp_path, result2, original2, 41322)
    else:
        assert result2.returncode != 0, result2.stderr
        assert not (tmp_path / 'launch-41322').exists()
        assert len(list(state.glob('*.state'))) == 1
    assert result1.stdout != result2.stdout


def test_launcher_signals_only_its_codex_child():
    source = (ROOT / 'bin/codex-impl').read_text()
    assert re.findall(r'^.*\b(?:kill|pkill|killall)\b.*$', source, re.M) == [
        '    kill -TERM "$child_pid" 2>/dev/null || :',
    ]


def await_condition(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.02)
    return predicate()


CONTINUE = '未完了: 続きあり'


@pytest.mark.parametrize('research', [True, False])
def test_estimate_stop_policy(launch, tmp_path, research):
    run, work, _, state = launch
    header = SOURCE.replace('1ファイル・1行', '　なし（実測）') if research else SOURCE
    result, _ = run('見込み: 5分\n', opt_out='1', header=header)
    assert result.returncode == 0, result.stderr
    captured = tmp_path / 'prompt-41321'
    assert await_condition(captured.exists)
    progress = str(work / '.tmp' / f'progress-{result.stdout.strip()}.md')
    resumed, _ = run('', opt_out='1', header=header,
                     turns=[(CONTINUE, 0, False), ('完了', 0, False)])
    assert resumed.returncode == 0, resumed.stderr
    assert await_condition(lambda: 'continue_count=1' in (state / f'{resumed.stdout.strip()}.state').read_text())
    resume = json.loads((tmp_path / 'calls').read_text().splitlines()[1])[1][-1]
    for instruction in (captured.read_text(), resume):
        assert '外部の事情（認証・権限・通信）で進めないとき' in instruction and '「未完了」は使わない' in captured.read_text()
        assert ('停止: 見込み超過' in instruction) is not research
        assert ('見込みの2倍' in instruction) is research
    if research:
        assert progress in captured.read_text()
        assert '見込み量の超過で止まる' not in captured.read_text()
    else:
        assert captured.read_bytes().startswith(DECISION_LINE.encode() + b'\n')
        assert captured.read_bytes().endswith(OVERRUN_SUFFIX)


@pytest.mark.parametrize('review,size', [(False, '2ファイル・30行'), (False, 'なし（読むだけ）'), (True, '2ファイル・30行')])
def test_prompt_header(tmp_path, review, size):
    options = ['--issue', '3406', '--kind', '判断', '--source', 'レビュー巡1' if review else 'なし',
               '--count', '1件（試験）', '--size', size, '--minutes', '10',
               '--common', '新規', '--trim', '削れるものなし（試験）', '--design', '対象外（試験）']
    if review:
        options += ['--review-run', 'review-abc', '--cumulative', '1ファイル・1行',
                    '--must', '1件（試験）', '--ladder', '㋑']
    env = {**os.environ, 'HOME': str(tmp_path), 'CODEX_WATCH_DIR': str(tmp_path)}
    command = [str(ROOT / 'bin/codex-prompt-header'), *options]
    header = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert header.returncode == 0, header.stderr
    assert '課題: #3406' in header.stdout
    assert ('1.5倍' in header.stdout) is not size.startswith('なし')
    assert ('受領③7段: ㋑' in header.stdout) is review
    if review:
        assert 'review-abc' in header.stdout
    prompt = tmp_path / 'prompt.md'
    bare = [term for term in command if term not in ('--trim', '削れるものなし（試験）')]
    omitted = subprocess.run(bare, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert omitted.returncode == 0 and '削れるか:' not in omitted.stdout, omitted.stderr
    prompt.write_text(omitted.stdout)
    launched = subprocess.run(['python3', str(ROOT / 'lib/receipt_gate.py'), '--entrypoint', 'codex', '--file', str(prompt),
                               '--workdir', str(tmp_path)], env=env, text=True, capture_output=True)
    assert (launched.returncode == 0) is size.startswith('なし') and ('削れるか:' in launched.stderr) is not size.startswith('なし')
    prompt.write_text(header.stdout)
    gate = ['python3', str(ROOT / 'lib/receipt_gate.py'), '--entrypoint', 'codex',
            '--file', str(prompt), '--workdir', str(tmp_path)]
    subprocess.run(gate, env=env, check=True, capture_output=True)
    for term in (['sHoUlD'] if review else ['指摘を反映', '巡2']):
        denied = subprocess.run(command + ['--common', term], cwd=tmp_path, env=env, text=True, capture_output=True)
        assert denied.returncode == 2 and not denied.stdout and '書き換え例' in denied.stderr
    (tmp_path / 'old.state').write_text(f'workdir={tmp_path}\nstarted_at={int(time.time())}\n')
    (tmp_path / 'old.report').write_text('停止: 見込み超過\n')
    denied = subprocess.run(gate, env=env, text=True, capture_output=True)
    assert denied.returncode == 2 and '前回の止まり:' in denied.stderr
    assert (tmp_path / 'receipt-gate-stops.log').is_file()
    denied = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert denied.returncode == 2 and '--restart' in denied.stderr and not denied.stdout
    restarted = subprocess.run(command + ['--restart', '作業範囲を縮小'], cwd=tmp_path, env=env, text=True, capture_output=True)
    assert restarted.returncode == 0 and '前回の止まり: 作業範囲を縮小' in restarted.stdout
    assert len((tmp_path / 'receipt-gate-stops.log').read_text().splitlines()) == 1
    if review:
        (tmp_path / 'old.log').write_text(header.stdout)
        restarted_command = command + ['--restart', '作業範囲を縮小']
        denied = subprocess.run(restarted_command, cwd=tmp_path, env=env, text=True, capture_output=True)
        assert denied.returncode == 2 and '過剰の点検:' in denied.stderr and not denied.stdout
        checked = subprocess.run(restarted_command + ['--overdesign', '足した仕組み1件／外した仕組み0件'],
                                 cwd=tmp_path, env=env, text=True, capture_output=True)
        assert checked.returncode == 0, checked.stderr
        prompt.write_text(checked.stdout)
        subprocess.run(gate, env=env, check=True, capture_output=True)


def launch_turns(launch, turns, *, pause=False):
    run, _, _, state = launch
    result, _ = run('', opt_out='1', turns=turns, pause=pause)
    assert result.returncode == 0, result.stderr
    run_id = result.stdout.strip()
    return state / f'{run_id}.state', state / f'{run_id}.report'


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def read_run_state(state):
    return dict(line.split('=', 1) for line in state.read_text().splitlines())


def test_resume_same_session_and_outer_pid(launch, tmp_path):
    first = f'　{CONTINUE} \r\n初回'
    final = '停止: 外部サービス待ち\n最終報告'
    state, report = launch_turns(launch, [(first, 0, False), (final, 0, False)], pause=True)
    calls = tmp_path / 'calls'
    try:
        assert await_condition(lambda: calls.exists() and len(calls.read_text().splitlines()) == 2)
        home = launch[2]
        assert (home / '.codex/config.toml').read_bytes() == b'service_tier="fast"\n# changed after launch\n'
        assert 'Codex の設定が速さ優先です' in state.with_suffix('.log').read_text()
        (first_parent, first_args), (resume_parent, resume_args) = map(json.loads, calls.read_text().splitlines())
        marks = read_run_state(state)
        pid = int(marks['pid'])
        assert pid == first_parent == resume_parent and pid_alive(pid)
        assert first_args[:first_args.index('-o')] == resume_args[:resume_args.index('-o')]
        assert first_args[first_args.index('service_tier="default"') - 1] == '-c'
        assert '試験・ログの長い出力' not in resume_args[-1]
        assert resume_args[-4:-1] == ['resume', '--', '00000000-0000-0000-0000-000000000123']
        assert '目的を満たすまで最後まで続ける' in resume_args[-1]
        assert (marks['launch_text'], marks['first_stop_kind']) == ('v2', 'その他')
    finally:
        (tmp_path / 'resume-release').touch()
    assert await_condition(lambda: not pid_alive(pid))
    assert read_run_state(state)['continue_count'] == '1'
    watcher = subprocess.run([str(ROOT / 'bin/codex-watch'), state.stem], text=True, capture_output=True,
                             env={**os.environ, 'CODEX_WATCH_DIR': str(state.parent)}, timeout=10)
    assert watcher.returncode == 0 and watcher.stdout.count('EXIT:') == 1
    rows = (state.parent / 'stops.tsv').read_text().splitlines()
    assert [row.split('\t')[1::3] for row in rows] == [[state.stem, 'その他']]
    assert report.read_text() == final
    assert Path(f'{report}.1').read_bytes() == first.encode()


@pytest.mark.parametrize('body,status,filtered', [
    ('停止: 外部サービス待ち', 0, False), ('停止: 見込み超過', 0, False),
    ('未完了: 判断が必要', 0, False), ('完了', 0, False), (None, 0, False),
    (f'\n{CONTINUE}', 0, False), (f'{CONTINUE}。', 0, False),
    (f'{CONTINUE}\r偽の2行目', 0, False), (CONTINUE, 0, True), (CONTINUE, 7, False),
])
def test_resume_requires_clean_exact_first_line(launch, tmp_path, body, status, filtered):
    state, _ = launch_turns(launch, [(body, status, filtered), ('unexpected', 0, False)])
    assert await_condition(lambda: 'continue_count' in read_run_state(state))
    assert read_run_state(state)['continue_count'] == '0'
    assert len((tmp_path / 'calls').read_text().splitlines()) == 1


@pytest.mark.parametrize('failure', [False, True])
def test_resume_ends_with_report(launch, tmp_path, failure):
    turns = [(CONTINUE + f'\nturn {i}', 0, False) for i in range(5)]
    if failure:
        turns[1] = (None, 7, False)
    state, report = launch_turns(launch, turns)
    assert await_condition(lambda: 'continue_count' in read_run_state(state))
    count = 1 if failure else 3
    assert read_run_state(state)['continue_count'] == str(count)
    assert len((tmp_path / 'calls').read_text().splitlines()) == count + 1
    assert report.read_text() == turns[0 if failure else count][0]
    assert [Path(f'{report}.{i}').read_text() for i in range(1, count + 1)] == [t[0] for t in turns[:count]]


@pytest.mark.parametrize('mode', ['close', 'foreign-url', 'changed-marker', 'rejected'])
def test_browser_lifecycle(launch, tmp_path, mode):
    run, work, _, state = launch
    result, _ = run('撮影', mode='cdp')
    assert result.returncode == 0, result.stderr
    own = result.stdout.strip()
    other, _ = run('撮影', port=41322, mode='cdp')
    assert other.returncode == 0, other.stderr
    own_marker, other_marker = (work / '_work/codex-browser' / tag / 'profile' / 'DevToolsActivePort'
                                for tag in (own, other.stdout.strip()))
    own_port, other_port = (marker.read_text().splitlines()[0] for marker in (own_marker, other_marker))

    def browser_running(port):
        try:
            with socket.create_connection(('127.0.0.1', int(port)), timeout=0.3):
                return True
        except ConnectionRefusedError:
            return False

    assert not await_condition((tmp_path / 'version-41321').exists, timeout=0.6), 'CDP queried before Codex exit'
    assert browser_running(own_port) and browser_running(other_port)
    if mode == 'foreign-url':
        (tmp_path / f'cdp-{own_port}').write_bytes((tmp_path / f'cdp-{other_port}').read_bytes())
    if mode == 'changed-marker':
        own_marker.write_bytes(other_marker.read_bytes())
    if mode == 'rejected':
        (tmp_path / 'reject-41321').touch()
    (tmp_path / 'release-41321').touch()

    if mode == 'close':
        assert await_condition((tmp_path / 'browser-exit-41321').exists), 'own Chromium survived Codex exit'
        assert not browser_running(own_port)
        assert (tmp_path / 'command-41321').exists()
    else:
        log = state / f'{own}.log'
        reasons = {'foreign-url': '接続先が起動時と一致しません',
                   'changed-marker': 'DevToolsActivePort が起動時と一致しません', 'rejected': 'test rejection'}
        assert await_condition(lambda: 'Chromium の終了に失敗' in log.read_text())
        cleanup_lines = [line for line in log.read_text().splitlines() if 'Chromium の終了に失敗' in line]
        assert len(cleanup_lines) == 1 and reasons[mode] in cleanup_lines[0]
        assert browser_running(own_port)
        assert (tmp_path / 'command-41321').exists() == (mode == 'rejected')
    assert browser_running(other_port)
    assert not (tmp_path / 'command-41322').exists()
    assert (state / f'{own}.report').read_text() == 'original Codex report'


@pytest.mark.parametrize('size', ['なし（実測）・2ファイル・30行', 'なし（実測）・30行', 'なし（実測）・2ファイル'])
def test_mixed_estimate_rejected(launch, tmp_path, size):
    run, _, _, _ = launch
    result, _ = run('', opt_out='1', header=SOURCE.replace('1ファイル・1行', size))
    assert result.returncode == 2 and '見込み量:' in result.stderr
    command = [str(ROOT / 'bin/codex-prompt-header'), '--issue', '1', '--kind', '判断',
               '--source', 'なし', '--count', '1件', '--size', size, '--minutes', '1',
               '--common', '新規', '--trim', '削れるものなし（試験）', '--design', '対象外（試験）']
    result = subprocess.run(command, cwd=tmp_path, text=True, capture_output=True,
                            env={**os.environ, 'HOME': str(tmp_path), 'CODEX_WATCH_DIR': str(tmp_path)})
    assert result.returncode == 2 and not result.stdout and '見込み量:' in result.stderr
