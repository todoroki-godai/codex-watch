"""依頼文の両立検査を壊す変異を当て、試験が赤になることを確かめる（緑のまま残ったら終了コード1）。

使い方: python3 tests/check_prompt_conflicts_mutations.py
- 先に元の版で試験が緑であることを確かめる（緑でなければ中止）。
- 各変異は、置換が1回だけ当たったこと（着弾）を確かめてから試験を回す。
- 「赤」と数えるのは pytest が試験の失敗（終了コード1）を返したときだけ。使い方の誤り・収集失敗など
  （終了コード2〜5）は「異常終了」で、効いたと数えない。落ちた試験名を結果に残す。
"""
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIB = 'lib/prompt_conflicts.py'
CASES = [
    ('M1 commit 禁止と変異の衝突を外す', LIB, "if need and 'commit' in forbid:", "if need and 'commit-x' in forbid:"),
    ('M2 作業場所・部品導入の必須と禁止の衝突を外す', LIB, "if name in require and name in forbid:", "if False:"),
    ('M16 変異確認だけで作業場所・導入の禁止を拒否する（宣言なしで拒否）', LIB, "if name in require and name in forbid:", "if name in forbid and need:"),
    ('M3 陰性試験まで専用の作業場所を要求する', LIB, "MUTATION_NEEDS = ('mutation',)", "MUTATION_NEEDS = ('mutation', 'negative-test')"),
    ('M4 実環境の試しと書き込み禁止の衝突を外す', LIB, "if 'real-trial' in require and 'write' in forbid:", "if False:"),
    ('M5 hooksPath の確認を外す', LIB, "Path(hooks).name != '.githooks'", "False"),
    ('M6 user.email の確認を外す', LIB, "if not email:", "if False:"),
    ('M7 禁止の2件目以降を無視', LIB, "forbid, require, found = set(forbid), set(require), []", "forbid, require, found = set(list(forbid)[:1]), set(require), []"),
    ('M8 commit しない依頼でも環境の欠けを弾く', LIB, "    if not need_commit:\n", "    if False:\n"),
    ('M9 課題記録と gh 禁止の衝突を外す', LIB, "if 'issue-record' in require and 'gh-write' in forbid:", "if False:"),
    ('M10 環境の問題を弾かず通す', 'bin/codex-prompt-header', "if found or problems:", "if found:"),
    ('M11 禁止の行を出さない', 'bin/codex-prompt-header', "lines.append('禁止: '", "lines.append('x: '"),
    ('M12 git でない作業場所でも環境を確認する', LIB, "    if not top:\n        return [], '', []", "    if not top:\n        return ['git ではありません'], '', []"),
    ('M13 git を呼べないとき弾く', LIB, "        return [], '', ['git を呼べず", "        return ['git を呼べず'], '', ['git を呼べず"),
    ('M14 読むだけの調査でも commit の準備を要求する', 'bin/codex-prompt-header', " and not is_research(args.size)", ""),
    ('M15 明示した区切りを守る文を外す（:557）', 'bin/codex-impl', '依頼文が明示した区切り（「ここまでやったら止めて報告」）は守る。', ''),
]


def run_tests(work):
    return subprocess.run([sys.executable, '-m', 'pytest', '-q', '-x', '-p', 'no:cacheprovider', 'tests/test_prompt_conflicts.py'],
                          cwd=work, capture_output=True, text=True)


def copy_tree(work):
    for sub in ('bin', 'lib'):
        shutil.copytree(ROOT / sub, work / sub, ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copytree(ROOT / 'docs', work / 'docs')
    (work / 'tests').mkdir()
    shutil.copy(ROOT / 'tests/test_prompt_conflicts.py', work / 'tests')


def main():
    with tempfile.TemporaryDirectory() as tmp:
        copy_tree(Path(tmp))
        baseline = run_tests(Path(tmp))
        if baseline.returncode != 0:
            print('元の版で試験が緑ではありません。中止:\n' + baseline.stdout[-800:])
            return 2
    survivors = []
    for name, rel, old, new in CASES:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            copy_tree(work)
            target = work / rel
            text = target.read_text()
            if text.count(old) != 1:
                print(f'着弾せず: {name}（置換対象が{text.count(old)}箇所）')
                survivors.append(name)
                continue
            target.write_text(text.replace(old, new))
            result = run_tests(work)
            failed = re.findall(r'^FAILED (\S+)', result.stdout, flags=re.M)
            if result.returncode == 1 and failed:
                print(f'赤（効いた）: {name} ← {failed[0]}')
            else:
                print(f'{"緑のまま残った" if result.returncode == 0 else "異常終了（効いたと数えない）"}: {name}')
                survivors.append(name)
    print(f'緑のまま残った・着弾せず・異常終了: {len(survivors)}件 / {len(CASES)}')
    return 1 if survivors else 0


if __name__ == '__main__':
    sys.exit(main())
