"""依頼文の禁止と必須の両立、頭が済ませた環境の確認（codex-prompt-header から呼ぶ）。

自己申告の検査: 禁止・必須は頭がフラグで宣言した分だけ見る。宣言に出ない矛盾（設計書の中身と依頼の食い違い）は検出できない。
"""
import subprocess
from pathlib import Path

FORBID = {'commit': 'commit しない', 'write': '実環境・共有物へ書き込まない', 'new-worktree': '作業場所を作らない',
          'install': '部品を導入しない', 'gh-write': 'gh へ書き込まない'}
REQUIRE = {'mutation': '本物のソースを書き換える変異確認', 'negative-test': '陰性試験（一時の場所で完結するもの）',
           'real-trial': '実環境に対する書き込みなしの試し', 'issue-record': '課題への記録',
           'new-worktree': '専用の作業場所を作る', 'install': '部品を導入する'}
MUTATION_NEEDS = ('mutation',)  # 一時の場所で完結する陰性試験は、専用の作業場所も commit も要らないので衝突させない


def conflicts(forbid, require):
    """両立しない組を、理由と直し方つきの文で返す。空なら両立する。拒否するのは、頭が必要と宣言した分だけ。"""
    forbid, require, found = set(forbid), set(require), []
    need = [REQUIRE[name] for name in MUTATION_NEEDS if name in require]
    # 実装の依頼は「commit まで」という起動契約で commit が確定している。変異確認は試す実装を commit 済みにする決め
    if need and 'commit' in forbid:
        found.append(f'{"・".join(need)}は、試す実装を commit 済みにして専用の作業場所で回す決め'
                     '（~/.claude/refs/verify-checks-by-breaking.md）なので、commit 禁止と両立しません。'
                     'commit 禁止を外すか、これらを頭が commit した後の別の依頼に分けてください。')
    for name in ('new-worktree', 'install'):  # 同じ名前を禁止と必須の両方に宣言したときだけ拒否する
        if name in require and name in forbid:
            found.append(f'「{REQUIRE[name]}」を必須としながら「{FORBID[name]}」とも書かれています。'
                         'どちらかを外すか、頭が先に済ませて依頼文にパスを書いてください。')
    if 'real-trial' in require and 'write' in forbid:
        found.append('書き込みなしの試しでも fetch・排他ロックが共有の Git へ書くことがあります。'
                     '「書き込まない」と両立しないので、試す範囲を決めて禁止の文を書き直してください。')
    if 'issue-record' in require and 'gh-write' in forbid:
        found.append('課題への記録は gh への書き込みです。「gh へ書き込まない」と両立しません。記録は頭が行うと依頼から外してください。')
    return found


class Unverifiable(Exception):
    """git を呼べず判定できない。弾かず、警告だけにする（誤検知で全部の依頼を止めない）。"""


def _git(workdir, *args):
    try:
        result = subprocess.run(['git', '-C', str(workdir), *args], text=True, capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        raise Unverifiable
    return result.stdout.strip() if result.returncode == 0 else None


def _environment(workdir, need_commit=True):
    """(問題の一覧, 依頼文に入れる1行, 注意の一覧)。git の作業場所でなければ確認しない（空を返す）。"""
    top = _git(workdir, 'rev-parse', '--show-toplevel')
    if not top:
        return [], '', []
    problems, notes = [], []
    hooks = _git(workdir, 'config', 'core.hooksPath') or ''
    if (Path(top) / '.githooks').is_dir() and Path(hooks).name != '.githooks':
        problems.append('この作業場所は .githooks を持つのに core.hooksPath が .githooks ではありません（commit が検査に拒否されます）。'
                        'scripts/local-verify/setup-hooks.sh などで頭が先に設定してください。')
    email = _git(workdir, 'config', 'user.email') or ''
    if not email:
        problems.append('git の user.email が未設定です（commit できません）。頭が先に設定してください。')
    account_file = Path(top) / '.claude' / 'codex-github-account'
    account = account_file.read_text().strip() if account_file.is_file() else ''
    if account and email and account not in email:
        notes.append(f'user.email が宣言の名義（{account}）を含みません。名前の形だけの確認で、迂回できます。commit の拒否が出るなら先に直してください。')
    if not need_commit:
        notes.extend(problems)  # commit しない依頼（読むだけの調査など）では、commit の準備の欠けは警告だけ
        problems = []
    branch = _git(workdir, 'rev-parse', '--abbrev-ref', 'HEAD') or '不明'
    head = _git(workdir, 'rev-parse', '--short', 'HEAD') or '不明'
    line = (f'頭が済ませた環境: 作業枝 {branch}・HEAD {head}・core.hooksPath={hooks or "未設定"}・commit の名義は設定済み。'
            'Codex は導入・型の生成・hooksPath や名義の変更をしない。')
    return problems, line, notes


def environment(workdir, need_commit=True):
    """(問題の一覧, 依頼文に入れる1行, 注意の一覧)。git の作業場所でなければ・判定できなければ弾かない。"""
    try:
        return _environment(workdir, need_commit)
    except Unverifiable:
        return [], '', ['git を呼べず環境を確認できませんでした（警告のみ・弾きません）。']
