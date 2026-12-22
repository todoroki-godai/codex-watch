"""依頼文の禁止と必須の両立検査・環境確認（lib/prompt_conflicts.py と bin/codex-prompt-header）の試験。

codex・LLM・gh は呼ばない。git は一時リポジトリだけ。
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'lib'))
import prompt_conflicts as pc  # noqa: E402

BASE = ['--issue', '1', '--kind', '判断', '--source', 'なし', '--count', '1件（試験）', '--size', '2ファイル・30行',
        '--minutes', '5', '--common', '新規', '--trim', '削れるものなし（試験）', '--design', '対象外（試験）']


def git(path, *args):
    subprocess.run(['git', '-C', str(path), *args], check=True, capture_output=True,
                   env={**os.environ, 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_CONFIG_SYSTEM': '/dev/null'})


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / 'repo'
    path.mkdir()
    git(path, 'init', '-q')
    git(path, 'config', 'user.email', 'codex-test@example.invalid')
    return path


def header(repo, tmp_path, *options):
    env = {**os.environ, 'HOME': str(tmp_path), 'CODEX_WATCH_DIR': str(tmp_path),
           'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_CONFIG_SYSTEM': '/dev/null'}
    return subprocess.run([str(ROOT / 'bin/codex-prompt-header'), *BASE, '--workdir', str(repo), *options],
                          cwd=tmp_path, env=env, text=True, capture_output=True)


# --- 陰性試験: 弾く（①〜④）と、その理由に直し方が入ること
def test_negative_commit_forbid_with_mutation(repo, tmp_path):
    result = header(repo, tmp_path, '--forbid', 'commit', '--require', 'mutation')
    assert result.returncode == 2 and not result.stdout
    assert 'commit 禁止' in result.stderr and '別の依頼に分けて' in result.stderr


def test_negative_worktree_both_required_and_forbidden(repo, tmp_path):
    result = header(repo, tmp_path, '--forbid', 'new-worktree', '--require', 'new-worktree')
    assert result.returncode == 2 and not result.stdout and '専用の作業場所を作る' in result.stderr


def test_negative_install_both_required_and_forbidden(repo, tmp_path):
    result = header(repo, tmp_path, '--forbid', 'install', '--require', 'install')
    assert result.returncode == 2 and not result.stdout and '部品を導入する' in result.stderr


def test_negative_write_forbid_with_real_trial(repo, tmp_path):
    result = header(repo, tmp_path, '--forbid', 'write', '--require', 'real-trial')
    assert result.returncode == 2 and not result.stdout and '排他ロック' in result.stderr


def test_negative_hooks_path_missing(repo, tmp_path):
    (repo / '.githooks').mkdir()
    result = header(repo, tmp_path)
    assert result.returncode == 2 and not result.stdout and 'core.hooksPath' in result.stderr


def test_negative_email_missing(tmp_path):
    bare = tmp_path / 'bare'
    bare.mkdir()
    git(bare, 'init', '-q')
    result = header(bare, tmp_path)
    assert result.returncode == 2 and 'user.email' in result.stderr


def test_negative_issue_record_with_gh_forbid(repo, tmp_path):
    result = header(repo, tmp_path, '--forbid', 'gh-write', '--require', 'issue-record')
    assert result.returncode == 2 and not result.stdout


# --- 回避: 宣言の形を変えても、準備の形だけ整えても通らない
def test_evasion_duplicate_and_order(repo, tmp_path):
    result = header(repo, tmp_path, '--require', 'mutation', '--forbid', 'install', '--forbid', 'commit', '--forbid', 'commit')
    assert result.returncode == 2 and 'commit 禁止' in result.stderr


# --- 陽性対照: 両立する依頼は通り、行が出て、既存の受領判定も通る
def test_positive_header_lines_and_gate(repo, tmp_path):
    (repo / '.githooks').mkdir()
    git(repo, 'config', 'core.hooksPath', '.githooks')
    result = header(repo, tmp_path, '--forbid', 'gh-write', '--require', 'mutation')
    assert result.returncode == 0, result.stderr
    assert '禁止: gh へ書き込まない' in result.stdout and '必須: 本物のソースを書き換える変異確認' in result.stdout
    assert '頭が済ませた環境:' in result.stdout and 'core.hooksPath=.githooks' in result.stdout
    prompt = tmp_path / 'prompt.md'
    prompt.write_text(result.stdout)
    gate = subprocess.run([sys.executable, str(ROOT / 'lib/receipt_gate.py'), '--entrypoint', 'codex',
                           '--file', str(prompt), '--workdir', str(repo)], capture_output=True, text=True)
    assert gate.returncode == 0, gate.stderr


def test_positive_negative_test_in_temp_dir_needs_no_worktree_or_commit(repo, tmp_path):
    result = header(repo, tmp_path, '--forbid', 'new-worktree', '--forbid', 'install', '--forbid', 'commit',
                    '--require', 'negative-test')
    assert result.returncode == 0, result.stderr


def test_positive_mutation_alone_is_not_rejected_by_worktree_or_install_forbid(repo, tmp_path):
    # 拒否は「必要」と宣言したときだけ。mutation だけでは作業場所・導入の禁止と衝突させない
    result = header(repo, tmp_path, '--forbid', 'new-worktree', '--forbid', 'install', '--require', 'mutation')
    assert result.returncode == 0, result.stderr


def test_positive_worktree_required_without_forbid_passes(repo, tmp_path):
    result = header(repo, tmp_path, '--require', 'new-worktree', '--require', 'install')
    assert result.returncode == 0 and '必須: 専用の作業場所を作る・部品を導入する' in result.stdout


def test_commit_is_fixed_by_launch_contract_in_design_doc():
    doc = (ROOT / 'docs/2026-12-21-stop-rules-design.md').read_text()
    assert '実装の依頼は「commit まで」という起動契約で commit が確定している' in doc


def test_positive_no_commit_request_only_warns_on_missing_commit_setup(tmp_path):
    bare = tmp_path / 'bare'
    bare.mkdir()
    git(bare, 'init', '-q')
    (bare / '.githooks').mkdir()
    result = header(bare, tmp_path, '--forbid', 'commit')
    assert result.returncode == 0 and 'user.email' in result.stderr and 'core.hooksPath' in result.stderr


def test_positive_read_only_research_only_warns(tmp_path):
    bare = tmp_path / 'bare'
    bare.mkdir()
    git(bare, 'init', '-q')
    env = {**os.environ, 'HOME': str(tmp_path), 'CODEX_WATCH_DIR': str(tmp_path),
           'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_CONFIG_SYSTEM': '/dev/null'}
    options = [*BASE]
    options[options.index('--size') + 1] = 'なし（読むだけの調査）'
    result = subprocess.run([str(ROOT / 'bin/codex-prompt-header'), *options, '--workdir', str(bare)],
                            cwd=tmp_path, env=env, text=True, capture_output=True)
    assert result.returncode == 0 and 'user.email' in result.stderr


def test_positive_absolute_hooks_path(repo, tmp_path):
    (repo / '.githooks').mkdir()
    git(repo, 'config', 'core.hooksPath', str(repo / '.githooks'))
    assert header(repo, tmp_path).returncode == 0


def test_positive_non_git_workdir_skips_environment(tmp_path):
    plain = tmp_path / 'plain'
    plain.mkdir()
    result = header(plain, tmp_path)
    assert result.returncode == 0 and '頭が済ませた環境' not in result.stdout


def test_positive_no_constraints_no_conflict():
    assert pc.conflicts([], []) == [] and pc.conflicts(['commit'], ['issue-record']) == []


def test_positive_unverifiable_git_only_warns(repo, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError('git を呼べない')
    monkeypatch.setattr(pc.subprocess, 'run', broken)
    assert pc.environment(repo) == ([], '', ['git を呼べず環境を確認できませんでした（警告のみ・弾きません）。'])


def test_explicit_break_point_stays_a_stop_in_both_launch_texts():
    text = (ROOT / 'bin/codex-impl').read_text()
    assert text.count('依頼文が明示した区切り') == 3  # 初回の定型・再開の定型・設計レビュー行の定型
    assert '依頼文が明示した区切り（「ここまでやったら止めて報告」）は守る。' in text


# --- 手書きの依頼文の本文から読む衝突と、CC の依頼の参照ファイル（#123）。起動口の受領判定を通して確かめる
def gate(tmp_path, text, entry='codex'):
    body = f'直しの出所: なし\n見込み量: 1ファイル・10行\nいま起きている件数: 1件\n設計レビュー: 対象外（試験）\n共通部品: 新規\n削れるか: 削れるものなし（試験）\n{text}\n'
    (tmp_path / 'p.md').write_text(body)
    source = ['--file', str(tmp_path / 'p.md'), '--workdir', str(tmp_path)] if entry == 'codex' else ['--stdin']
    return subprocess.run([sys.executable, str(ROOT / 'lib/receipt_gate.py'), '--entrypoint', entry, *source],
                          input=body if entry == 'cc' else None, text=True, capture_output=True,
                          env={**os.environ, 'HOME': str(tmp_path), 'CODEX_WATCH_DIR': str(tmp_path)})


@pytest.mark.parametrize('text', [
    'commit はしない。\n## 検査の変異確認: 次を実際に当てて赤になることを確かめる',
    '代表3件の破壊確認を報告。commit しない。',
    'commit 禁止。緑のまま残ったものが1件でもあれば完了にしない。',
    'commit はしない。緑のまま残った変異が1件でもあれば完了扱いにしない。',
    '変異は試した後に必ず戻す。\ncommit を禁止する。',
    'commit はしない。変異確認を実施する。\n参照のみ: x-mutations.py',
])
def test_negative_text_commit_ban_with_mutation(tmp_path, text):
    result = gate(tmp_path, text)
    assert result.returncode == 2 and 'commit 禁止と両立しません' in result.stderr


@pytest.mark.parametrize('text', [
    '意味のある単位ごとに commit する。変異確認をして報告する。',
    'commit はしない。今回は変異確認をしない。\n緑のまま残ったものが1件でもあれば完了にしない。',
    'commit はしない。変異確認は頭が後で行う。',
    'commit はしない。\n削ってはいけないもの: 変異確認',
    'commit はしない。変異確認は一時コピーで回す。',
    'commit はしない。変異確認の結果を参照する。',
    'commit しない。変異確認の結果を参照して、作業結果を報告する。',
    'commit はしない。赤にならないなら緑のまま残ったとして報告する。',
])
def test_positive_text_passes(tmp_path, text):
    result = gate(tmp_path, text)
    assert result.returncode == 0, result.stderr


def test_cc_reference_path(tmp_path):
    (tmp_path / 'there.md').write_text('x')
    place = f'作業場所: {tmp_path}（枝 x）\n'
    for text in (place + '参照: docs/none.md', '参照: /nonexistent/none.md'):
        result = gate(tmp_path, text, 'cc')
        assert result.returncode == 2 and 'none.md' in result.stderr and '作る:' in result.stderr
    for text in (place + '参照: there.md', '参照: docs/none.md', place + '作る: docs/none.md'):
        result = gate(tmp_path, text, 'cc')
        assert result.returncode == 0, result.stderr
