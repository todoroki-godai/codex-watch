"""Astra launch reasons and evidence at both launcher boundaries."""
import os
import time

import pytest

from test_codex_dispatch_model import dispatch, check_dispatch, check_rejected, fake_bin  # noqa: F401


@pytest.mark.parametrize('launcher', ['impl', 'review'])
@pytest.mark.parametrize('reason', ['', '本人:', '本人:  ', '本人:引用\n追加',
                                    'sol停止:', '① 設計', '② 難しい', '③ 重要'])
def test_invalid_reason(dispatch, tmp_path, launcher, reason):
    result = dispatch(launcher, CODEX_ASTRA_REASON=reason,
                      **{f'CODEX_{launcher.upper()}_MODEL': 'astra'})
    check_rejected(result, tmp_path)


@pytest.mark.parametrize('launcher', ['impl', 'review'])
def test_persons_quote(dispatch, tmp_path, launcher):
    reason = '本人:Astra でお願いします'
    result = dispatch(launcher, CODEX_ASTRA_REASON=reason,
                      **{f'CODEX_{launcher.upper()}_MODEL': 'astra'})
    check_dispatch(result, tmp_path, launcher, 'gpt-6.3-astra', reason)


@pytest.mark.parametrize('launcher', ['impl', 'review'])
@pytest.mark.parametrize('case,accepted', [
    ('stopped', True), ('no_state', False), ('terra', False), ('success', False),
    ('old', False), ('future', False), ('running', False), ('other_dir', False),
    ('newer_success', False), ('tie', False), ('missing_report', False), ('empty_report', False),
])
def test_sol_stop_evidence(dispatch, tmp_path, launcher, case, accepted):
    state_dir = tmp_path / 'state'
    state_dir.mkdir(exist_ok=True)
    started = int(time.time()) - 10
    if case == 'old': started -= 86400
    if case == 'future': started += 100
    workdir = tmp_path / ('other' if case == 'other_dir' else 'work')
    model = 'terra' if case == 'terra' else 'gpt-6.2-sol'
    pid = os.getpid() if case == 'running' else 2147483647
    state = f'workdir={workdir}\nstarted_at={started}\npid={pid}\nrequested_model={model}\n'
    if case != 'no_state':
        (state_dir / 'previous.state').write_text(state)
        if case != 'missing_report':
            report = '' if case == 'empty_report' else ('完了' if case == 'success' else '停止: 判断待ち')
            (state_dir / 'previous.report').write_text(report + ('\n' if report else ''))
    if case in ('newer_success', 'tie'):
        newer = started if case == 'tie' else started + 1
        (state_dir / 'newer.state').write_text(state.replace(f'started_at={started}', f'started_at={newer}'))
        (state_dir / 'newer.report').write_text('完了\n')
    prior = tuple(state_dir.glob('*'))
    reason = 'sol停止:直前の実装が判断待ち'
    result = dispatch(launcher, CODEX_ASTRA_REASON=reason,
                      **{f'CODEX_{launcher.upper()}_MODEL': 'astra'})
    if accepted:
        check_dispatch(result, tmp_path, launcher, 'gpt-6.3-astra', reason)
    else:
        check_rejected(result, tmp_path, prior=prior)


def test_empty_watch_dir_uses_home(monkeypatch, tmp_path):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
    from codex_dispatch_model import astra_reason

    state = tmp_path / '.codex-watch'
    state.mkdir()
    (state / 'previous.state').write_text(f'workdir={tmp_path}\nstarted_at={int(time.time())}\npid=2147483647\nrequested_model=sol\n')
    (state / 'previous.report').write_text('停止: 判断待ち\n')
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('CODEX_WATCH_DIR', '')
    assert astra_reason('gpt-6.3-astra', 'sol停止:判断待ち', tmp_path) == 'sol停止:判断待ち'
