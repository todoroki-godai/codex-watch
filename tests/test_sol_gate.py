"""Sol launch reasons for codex-impl (Astra's gate, aimed at sol)."""
import os
import subprocess
import time

import pytest

from test_codex_dispatch_model import dispatch, check_dispatch, check_rejected, fake_bin  # noqa: F401

SOLS = ['sol', 'gpt-6.2-sol']


def seed_previous(tmp_path, case):
    state_dir = tmp_path / 'state'
    state_dir.mkdir(exist_ok=True)
    started = int(time.time()) - 10
    if case == 'old': started -= 86400
    model = 'sol' if case == 'not_terra' else 'terra'
    pid = os.getpid() if case == 'running' else 2147483647
    state = f'workdir={tmp_path / "work"}\nstarted_at={started}\npid={pid}\nrequested_model={model}\n'
    (state_dir / 'previous.state').write_text(state)
    (state_dir / 'previous.report').write_text('停止: 判断待ち\n')
    if case == 'tie':
        (state_dir / 'other.state').write_text(state)
        (state_dir / 'other.report').write_text('完了\n')


@pytest.mark.parametrize('model', SOLS)
@pytest.mark.parametrize('reason', ['', '本人:', '本人:  ', '設計:', '本人:引用\n追加', '設計:根拠\n追加',
                                    '設計', '本人', 'terra停止:', 'sol停止:根拠', '設計：根拠', ' x'])
def test_invalid_reason_rejected(dispatch, tmp_path, model, reason):
    result = dispatch('impl', CODEX_SOL_REASON=reason, CODEX_IMPL_MODEL=model)
    check_rejected(result, tmp_path)
    assert 'CODEX_SOL_REASON' in result.stderr
    assert '実装は既定 terra' in result.stderr


@pytest.mark.parametrize('model', SOLS)
@pytest.mark.parametrize('case', ['none', 'not_terra', 'old', 'running', 'tie'])
def test_terra_stop_without_evidence_rejected(dispatch, tmp_path, model, case):
    if case != 'none':
        seed_previous(tmp_path, case)
    prior = tuple((tmp_path / 'state').glob('*')) if (tmp_path / 'state').exists() else ()
    result = dispatch('impl', CODEX_SOL_REASON='terra停止:直前が止まった', CODEX_IMPL_MODEL=model)
    check_rejected(result, tmp_path, prior=prior)


@pytest.mark.parametrize('model,full', [('sol', 'gpt-6.2-sol'), ('gpt-6.2-sol', 'gpt-6.2-sol')])
@pytest.mark.parametrize('reason', ['本人:sol でお願いします', '設計:設計書を書く'])
def test_self_reported_reasons_pass_and_are_recorded(dispatch, tmp_path, model, full, reason):
    result = dispatch('impl', CODEX_SOL_REASON=reason, CODEX_IMPL_MODEL=model)
    state = check_dispatch(result, tmp_path, 'impl', full)
    assert state['sol_reason'] == reason
    env_keys = __import__('json').loads((tmp_path / 'exec').read_text())[1]
    assert 'CODEX_SOL_REASON' not in env_keys and 'SOL_REASON' not in env_keys


@pytest.mark.parametrize('model', SOLS)
def test_terra_stop_with_evidence_passes(dispatch, tmp_path, model):
    seed_previous(tmp_path, 'stopped')
    reason = 'terra停止:直前の実装が判断待ち'
    result = dispatch('impl', CODEX_SOL_REASON=reason, CODEX_IMPL_MODEL=model)
    state = check_dispatch(result, tmp_path, 'impl', 'gpt-6.2-sol')
    assert state['sol_reason'] == reason


@pytest.mark.parametrize('model,expected', [('terra', 'gpt-6.1-terra'), ('luna', 'gpt-6-luna')])
def test_other_models_need_no_sol_reason(dispatch, tmp_path, model, expected):
    result = dispatch('impl', CODEX_SOL_REASON='', CODEX_IMPL_MODEL=model)
    state = check_dispatch(result, tmp_path, 'impl', expected)
    assert 'sol_reason' not in state


def test_astra_unaffected_by_sol_reason(dispatch, tmp_path):
    reason = '本人:Astra でお願いします'
    result = dispatch('impl', CODEX_SOL_REASON='', CODEX_ASTRA_REASON=reason, CODEX_IMPL_MODEL='astra')
    state = check_dispatch(result, tmp_path, 'impl', 'gpt-6.3-astra', reason)
    assert 'sol_reason' not in state


def test_review_is_not_gated(dispatch, tmp_path):
    result = dispatch('review', CODEX_SOL_REASON='', CODEX_REVIEW_MODEL='sol')
    check_dispatch(result, tmp_path, 'review', 'gpt-6.2-sol')


def seed_source(tmp_path, *, sol_reason=None, state=True):
    """A stopped sol run in the dispatch fixture's workdir, continuable with --continue."""
    work = tmp_path / 'work'
    git_dir = subprocess.run(['git', '-C', str(work), 'rev-parse', '--absolute-git-dir'],
                             capture_output=True, text=True, check=True).stdout.strip()
    wid = ':'.join(f'{s.st_dev}:{s.st_ino}' for s in map(os.stat, (work, git_dir)))
    state_dir = tmp_path / 'state'
    state_dir.mkdir(exist_ok=True)
    if state:
        lines = ['run_id=src', f'workdir={work}', f'worktree_id={wid}', 'run_exit=0',
                 'session_id=019e0000-0000-7000-8000-000000000000', 'requested_model=gpt-6.2-sol']
        if sol_reason is not None:
            lines.append(f'sol_reason={sol_reason}')
        (state_dir / 'src.state').write_text('\n'.join(lines) + '\n')
    (state_dir / 'src.report').write_text('停止: 判断待ち\n')
    return tuple(state_dir.glob('*'))


CONT = ('--continue', 'src')


def test_continue_inherits_sol_reason_without_new_reason(dispatch, tmp_path):
    seed_source(tmp_path, sol_reason='設計:設計書を書く')
    result = dispatch('impl', target=CONT, CODEX_SOL_REASON='', CODEX_IMPL_MODEL='sol')
    state = check_dispatch(result, tmp_path, 'impl', 'gpt-6.2-sol')
    assert state['sol_reason'] == '継続:src'


def test_continue_without_source_sol_reason_still_requires_one(dispatch, tmp_path):
    prior = seed_source(tmp_path)
    result = dispatch('impl', target=CONT, CODEX_SOL_REASON='', CODEX_IMPL_MODEL='sol')
    assert result.returncode == 2 and not (tmp_path / 'exec').exists()
    assert {f for f in (tmp_path / 'state').glob('*') if f.suffix != '.lock'} == set(prior)
    assert 'CODEX_SOL_REASON' in result.stderr


def test_continue_unreadable_source_is_rejected_even_with_reason(dispatch, tmp_path):
    prior = seed_source(tmp_path, sol_reason='設計:x', state=False)
    result = dispatch('impl', target=CONT, CODEX_SOL_REASON='設計:x', CODEX_IMPL_MODEL='sol')
    assert result.returncode != 0 and '再開を拒否' in result.stderr
    assert not (tmp_path / 'exec').exists() and tuple((tmp_path / 'state').glob('*')) == prior


def test_continue_with_terra_ignores_source_sol_reason(dispatch, tmp_path):
    seed_source(tmp_path, sol_reason='設計:x')
    result = dispatch('impl', target=CONT, CODEX_SOL_REASON='', CODEX_IMPL_MODEL='terra')
    state = check_dispatch(result, tmp_path, 'impl', 'gpt-6.1-terra')
    assert 'sol_reason' not in state


@pytest.mark.parametrize('launcher', ['impl', 'review'])
def test_astra_rejects_design_reason(dispatch, tmp_path, launcher):
    result = dispatch(launcher, CODEX_ASTRA_REASON='設計:設計書を書く',
                      **{f'CODEX_{launcher.upper()}_MODEL': 'astra'})
    check_rejected(result, tmp_path)
    assert 'CODEX_ASTRA_REASON' in result.stderr
