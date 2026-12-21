"""依頼文の両立検査を壊す変異を当て、試験が赤になることを確かめる（緑のまま残ったら終了コード1）。

使い方: python3 tests/check_prompt_conflicts_mutations.py
各変異は、置換が1回だけ当たったこと（着弾）を確かめてから試験を回す。
"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CASES = [
    ('M1 commit 禁止と変異の衝突を外す', 'lib/prompt_conflicts.py', "if need and 'commit' in forbid:", "if need and 'commit-x' in forbid:"),
    ('M2 作業場所禁止の衝突を外す', 'lib/prompt_conflicts.py', "if need and name in forbid and not ready:", "if False:"),
    ('M3 用意した作業場所の部品確認を外す', 'lib/prompt_conflicts.py', " and (pool / 'node_modules').exists()", ''),
    ('M4 実環境の試しと書き込み禁止の衝突を外す', 'lib/prompt_conflicts.py', "if 'real-trial' in require and 'write' in forbid:", "if False:"),
    ('M5 hooksPath の確認を外す', 'lib/prompt_conflicts.py', "Path(hooks).name != '.githooks'", "False"),
    ('M6 user.email の確認を外す', 'lib/prompt_conflicts.py', "if not email:", "if False:"),
    ('M7 禁止の2件目以降を無視', 'lib/prompt_conflicts.py', "forbid, require, found = set(forbid), set(require), []", "forbid, require, found = set(list(forbid)[:1]), set(require), []"),
    ('M8 用意した作業場所が commit 禁止も解くことにする', 'lib/prompt_conflicts.py', "if need and 'commit' in forbid:", "if need and 'commit' in forbid and not mutation_worktree:"),
    ('M9 課題記録と gh 禁止の衝突を外す', 'lib/prompt_conflicts.py', "if 'issue-record' in require and 'gh-write' in forbid:", "if False:"),
    ('M10 環境の問題を弾かず通す', 'bin/codex-prompt-header', "if found or problems:", "if found:"),
    ('M11 禁止の行を出さない', 'bin/codex-prompt-header', "lines.append('禁止: '", "lines.append('x: '"),
    ('M12 git でない作業場所でも環境を確認する', 'lib/prompt_conflicts.py', "    if not top:\n        return [], '', []", "    if not top:\n        return ['git ではありません'], '', []"),
    ('M13 git を呼べないとき弾く', 'lib/prompt_conflicts.py', "        return [], '', ['git を呼べず", "        return ['git を呼べず'], '', ['git を呼べず"),
]


def main():
    survivors = []
    for name, rel, old, new in CASES:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for sub in ('bin', 'lib'):
                shutil.copytree(ROOT / sub, work / sub, ignore=shutil.ignore_patterns('__pycache__'))
            (work / 'tests').mkdir()
            shutil.copy(ROOT / 'tests/test_prompt_conflicts.py', work / 'tests')
            target = work / rel
            text = target.read_text()
            if text.count(old) != 1:
                print(f'着弾せず: {name}（置換対象が{text.count(old)}箇所）')
                survivors.append(name)
                continue
            target.write_text(text.replace(old, new))
            result = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-x', 'tests/test_prompt_conflicts.py'],
                                    cwd=work, capture_output=True, text=True)
            verdict = '赤（効いた）' if result.returncode != 0 else '緑のまま残った'
            print(f'{verdict}: {name}')
            if result.returncode == 0:
                survivors.append(name)
    print(f'緑のまま残った・着弾せず: {len(survivors)}件 / {len(CASES)}')
    return 1 if survivors else 0


if __name__ == '__main__':
    sys.exit(main())
