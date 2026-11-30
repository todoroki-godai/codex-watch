import hashlib
import os
from pathlib import Path
import subprocess

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'bin/wt-clean'

def run(*args, cwd=None, env=None):
    return subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True, check=True).stdout.strip()

def age(path):
    for root, dirs, files in os.walk(path, topdown=False):
        for name in dirs + files:
            run('touch', '-t', '200109090146.40', str(Path(root) / name))
        run('touch', '-t', '200109090146.40', str(root))

@pytest.fixture
def setup(tmp_path):
    origin = tmp_path / 'origin.git'
    repo = tmp_path / 'repo'
    run('git', 'init', '--bare', '-b', 'main', str(origin))
    run('git', 'init', '-b', 'main', str(repo))
    run('git', 'config', 'user.email', 'test@example.com', cwd=repo)
    run('git', 'config', 'user.name', 'Test', cwd=repo)
    (repo / 'tracked').write_text('content')
    (repo / '.gitignore').write_text('.env\nnode_modules/\n')
    run('git', 'add', '.', cwd=repo)
    run('git', 'commit', '-m', 'initial', cwd=repo)
    run('git', 'remote', 'add', 'origin', str(origin), cwd=repo)
    run('git', 'push', 'origin', 'main', cwd=repo)
    run('git', 'symbolic-ref', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/main', cwd=repo)
    fake = tmp_path / 'fake'
    fake.mkdir()
    gh = fake / 'gh'
    gh.write_text('#!/bin/sh\nexit 1\n')
    gh.chmod(0o755)
    env = dict(os.environ, PATH=str(fake) + os.pathsep + os.environ['PATH'])
    def add(name):
        wt = repo / '_wt.noindex' / name
        run('git', 'worktree', 'add', '--detach', str(wt), cwd=repo)
        age(wt)
        return wt
    return repo, add, env, gh

def clean(repo, env, dry=False):
    args = [str(SCRIPT), str(repo)] + (['--dry-run'] if dry else [])
    return run(*args, env=env)

def test_remove_clean_and_preserve_node_modules(setup):
    repo, add, env, _ = setup
    wt = add('clean')
    (wt / 'node_modules').mkdir()
    (wt / 'node_modules' / 'file').write_text('rebuildable')
    age(wt)
    assert 'REMOVED ' in clean(repo, env)
    assert not wt.exists()

@pytest.mark.parametrize(('kind', 'reason'), [('dirty', 'DIRTY'), ('env', 'IGNORED'), ('recent', 'ACTIVE')])
def test_keep_changes_and_active(setup, kind, reason):
    repo, add, env, _ = setup
    wt = add(kind)
    if kind == 'dirty':
        (wt / 'new').write_text('x')
    elif kind == 'env':
        (wt / '.env').write_text('secret')
        age(wt)
    else:
        (wt / 'tracked').touch()
    assert 'KEEP_' + reason in clean(repo, env)
    assert wt.exists()

def test_unmerged_and_failed_gh(setup):
    repo, add, env, gh = setup
    wt = add('unmerged')
    (wt / 'tracked').write_text('change')
    run('git', 'add', 'tracked', cwd=wt)
    run('git', 'commit', '-m', 'other', cwd=wt)
    age(wt)
    assert 'KEEP_UNVERIFIED' in clean(repo, env)
    gh.write_text('#!/bin/sh\nif [ "$1" = repo ]; then echo \'{"nameWithOwner":"a/b"}\'; else echo "[]"; fi\n')
    assert 'KEEP_UNMERGED' in clean(repo, env)
    head = run('git', 'rev-parse', 'HEAD', cwd=wt)
    gh.write_text('#!/bin/sh\nif [ "$1" = repo ]; then echo \'{"nameWithOwner":"a/b"}\'; else echo \'[{"head":{"sha":"'+head+'"},"merged_at":"yes","base":{"ref":"release"}}]\'; fi\n')
    assert 'KEEP_UNMERGED' in clean(repo, env)
    assert wt.exists()

def test_dry_run_preserves_refs_fetch_head_and_index(setup):
    repo, add, env, _ = setup
    wt = add('dry')
    os.utime(wt / 'tracked', None)
    # Keep the file old enough while changing its stat data from the index.
    age(wt)
    git_dir = Path(run('git', 'rev-parse', '--absolute-git-dir', cwd=wt))
    common = Path(run('git', 'rev-parse', '--absolute-git-dir', cwd=repo))
    paths = [git_dir / 'index', common / 'FETCH_HEAD']
    before = [hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None for p in paths]
    refs = run('git', 'for-each-ref', 'refs/remotes/origin', cwd=repo)
    assert 'REMOVED' in clean(repo, env, True)
    assert wt.exists()
    assert before == [hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None for p in paths]
    assert refs == run('git', 'for-each-ref', 'refs/remotes/origin', cwd=repo)

def test_merged_pr_to_default_branch(setup):
    repo, add, env, gh = setup
    wt = add('squash')
    (wt / 'tracked').write_text('squashed change')
    run('git', 'add', 'tracked', cwd=wt)
    run('git', 'commit', '-m', 'squash candidate', cwd=wt)
    age(wt)
    head = run('git', 'rev-parse', 'HEAD', cwd=wt)
    gh.write_text('#!/bin/sh\nif [ "$1" = repo ]; then echo \'{"nameWithOwner":"a/b"}\'; else echo \'[{"head":{"sha":"'+head+'"},"merged_at":"yes","base":{"ref":"main"}}]\'; fi\n')
    assert 'REMOVED ' in clean(repo, env)
    assert not wt.exists()

def test_list_failure_is_not_zero_candidates(setup):
    repo, _, env, _ = setup
    fake_git = Path(env['PATH'].split(os.pathsep)[0]) / 'git'
    real_git = run('which', 'git')
    fake_git.write_text('#!/bin/sh\ncase "$*" in *"worktree list"*) exit 1;; esac\nexec "'+real_git+'" "$@"\n')
    fake_git.chmod(0o755)
    result = subprocess.run([str(SCRIPT), str(repo), '--dry-run'], env=env, capture_output=True, text=True)
    assert result.returncode != 0
    assert 'TOTAL' not in result.stdout

@pytest.mark.parametrize('flag', ['--assume-unchanged', '--skip-worktree'])
def test_keep_hidden_tracked_changes(setup, flag):
    repo, add, env, _ = setup
    wt = add('hidden')
    run('git', 'update-index', flag, 'tracked', cwd=wt)
    (wt / 'tracked').write_text('hidden edit')
    age(wt)
    assert 'KEEP_HIDDEN' in clean(repo, env)
    assert wt.exists()


def test_only_direct_children_are_candidates(setup):
    repo, add, env, _ = setup
    outside = repo.parent / 'outside'
    nested = repo / '_wt.noindex' / 'a' / 'b'
    for wt in (outside, nested):
        run('git', 'worktree', 'add', '--detach', str(wt), cwd=repo)
        age(wt)
    assert clean(repo, env).strip() == 'TOTAL'
    assert outside.exists() and nested.exists()


@pytest.mark.parametrize('change', ['dirty', 'head'])
def test_recheck_before_removal(setup, change):
    repo, add, env, _ = setup
    wt = add('race')
    new_head = run('git', 'commit-tree', 'HEAD^{tree}', '-p', 'HEAD', '-m', 'new', cwd=wt)
    fake_git = Path(env['PATH'].split(os.pathsep)[0]) / 'git'
    real_git = run('which', 'git')
    marker = repo.parent / 'seen'
    trigger = 'status --porcelain' if change == 'dirty' else 'rev-parse HEAD'
    action = f"printf changed > '{wt / 'new'}'" if change == 'dirty' else f"'{real_git}' -C '{wt}' update-ref HEAD {new_head}"
    fake_git.write_text(f'''#!/bin/sh
case "$*" in
  *"{wt}"*"{trigger}"*)
    if [ -f '{marker}' ]; then {action}; else touch '{marker}'; fi ;;
esac
exec '{real_git}' "$@"
''')
    fake_git.chmod(0o755)
    assert 'KEEP_' + ('DIRTY' if change == 'dirty' else 'HEAD_CHANGED') in clean(repo, env)
    assert wt.exists()


@pytest.mark.parametrize('kind', ['symlink', 'file'])
def test_keep_non_directory_node_modules(setup, kind):
    repo, add, env, _ = setup
    wt = add(kind)
    exclude = Path(run('git', 'rev-parse', '--git-path', 'info/exclude', cwd=repo))
    if not exclude.is_absolute():
        exclude = repo / exclude
    with exclude.open('a') as f:
        f.write('\nnode_modules\n')
    if kind == 'symlink':
        (wt / 'node_modules').symlink_to(repo, target_is_directory=True)
    else:
        (wt / 'node_modules').write_text('not a directory')
    age(wt)
    assert 'KEEP_IGNORED' in clean(repo, env)
    assert wt.exists()


def test_23_hours_is_active(setup):
    import time
    repo, add, env, _ = setup
    wt = add('recent23')
    timestamp = time.time() - 23 * 60 * 60
    os.utime(wt / 'tracked', (timestamp, timestamp))
    assert 'KEEP_ACTIVE' in clean(repo, env)
    assert wt.exists()


def test_reject_non_main_worktree(setup):
    repo, add, env, _ = setup
    wt = add('secondary')
    result = subprocess.run([str(SCRIPT), str(wt), '--dry-run'], env=env, capture_output=True, text=True)
    assert result.returncode != 0
    assert wt.exists()


def test_closed_unmerged_pr_is_kept(setup):
    repo, add, env, gh = setup
    wt = add('closed')
    (wt / 'tracked').write_text('unmerged')
    run('git', 'add', 'tracked', cwd=wt)
    run('git', 'commit', '-m', 'unmerged', cwd=wt)
    age(wt)
    head = run('git', 'rev-parse', 'HEAD', cwd=wt)
    gh.write_text('#!/bin/sh\nif [ "$1" = repo ]; then echo \'{"nameWithOwner":"a/b"}\'; else echo \'[{"head":{"sha":"'+head+'"},"merged_at":null,"base":{"ref":"main"}}]\'; fi\n')
    assert 'KEEP_UNMERGED' in clean(repo, env)
    assert wt.exists()
