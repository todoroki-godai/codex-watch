import sys
import argparse
import re
import json
import hashlib
import os
import time
from datetime import datetime
from pathlib import Path

OVERRUN_STOP = '停止: 見込み超過'
RESTART_FIELD = '前回の止まり:'
RESTART_REASON = f'直前の実装が見込み超過で停止しました。行頭に「{RESTART_FIELD}」と理由・変更点を1行書いてください。'


def is_research(volume):
    return volume.startswith('なし') and not (re.search(r'\d+\s*ファイル', volume) and re.search(r'\d+\s*行', volume))


def normalize_first(line):
    return re.sub(r'\s+', '', re.sub(r'^[\s*_`#>]*(?:(?:[-+]|\d+[.)])\s+)?|[\s*_`#>]+$', '', line).replace('：', ':'))


def is_overrun(first):
    return bool(re.fullmatch(r'停止:見込み超過(?:[（(].*|[。.])?', normalize_first(first)))


def implementation_runs(state_dir, workdir):
    workdir = Path(workdir).resolve()
    for state_path in state_dir.glob('*.state'):
        from round_gate import read_state_file

        try:
            state = read_state_file(state_path, strict=True)
            matches = state.get('workdir') and Path(state['workdir']).resolve() == workdir
        except (OSError, UnicodeError, ValueError, RuntimeError):
            continue
        if 'review_target' not in state and matches:
            yield state_path, state



def previous_model_stop(state_dir, workdir, model):
    from codex_dispatch_model import MODEL_ALIASES
    from stop_ledger import classify

    try:
        latest = None
        tied = False
        now = time.time()
        for path, state in implementation_runs(state_dir, workdir):
            try:
                started = int(state['started_at'])
            except (KeyError, ValueError, TypeError):
                continue
            if now - 86400 <= started <= now:
                if latest is None or started > latest[0]:
                    latest, tied = (started, path, state), False
                elif started == latest[0]:
                    tied = True
        if latest is None or tied:
            return False
        _, path, state = latest
        if state.get('requested_model') not in (model, MODEL_ALIASES[model]):
            return False
        pid = int(state['pid'])
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            pass
        else:
            return False
        report = path.with_suffix('.report')
        raw = report.with_suffix('.report.raw')
        try:
            stream = raw.open(encoding='utf-8')
        except FileNotFoundError:
            try:
                stream = report.open(encoding='utf-8')
            except FileNotFoundError:
                return model == 'terra' and bool(classify(''))
        with stream:
            first = next((line.rstrip('\r\n') for line in stream if line.strip()), '')
            return bool(classify(first)) if first or model == 'terra' else False
    except (OSError, UnicodeError, ValueError, KeyError, RuntimeError):
        return False


def previous_terra_stop(state_dir, workdir):
    return previous_model_stop(state_dir, workdir, 'terra')


def previous_overrun(state_dir, workdir):
    try:
        runs = list(implementation_runs(state_dir, workdir))
        now = time.time()
        latest = None
        for state_path, state in runs:
            started = int(state['started_at'])
            if now - 86400 <= started <= now:
                latest = max(latest or (started, state_path), (started, state_path))
        if latest is None:
            return False
        report = latest[1].with_suffix('.report')
        raw = report.with_suffix('.report.raw')
        try:
            stream = raw.open(encoding='utf-8')
        except FileNotFoundError:
            stream = report.open(encoding='utf-8')
        with stream:
            first = next((line.rstrip('\r\n') for line in stream if line.strip()), '')
        return is_overrun(first)
    except (OSError, UnicodeError, ValueError, KeyError, RuntimeError):
        return False


def previous_review(state_dir, workdir):
    try:
        for path, _ in implementation_runs(state_dir, workdir):
            try:
                with path.with_suffix('.log').open(encoding='utf-8') as stream:
                    source = next((line for line in stream if line.startswith('直しの出所:')), '')
            except (OSError, UnicodeError, ValueError, RuntimeError):
                continue
            if source[len('直しの出所:'):].strip().startswith('レビュー'):
                return True
    except (OSError, UnicodeError, ValueError, RuntimeError):
        return False
    return False


def design_review_error(body, state_dir):
    field = '設計レビュー:'
    values = [line[len(field):].strip() for line in body.splitlines() if line.startswith(field)]
    if len(values) != 1 or not values[0]:
        return '設計レビュー: は行頭に、対象外（理由）か run id を1行だけ書いてください。'
    value = values[0]
    exempt = re.fullmatch(r'対象外（(.*)）', value)
    if exempt:
        return '' if exempt[1].strip() else '設計レビュー: 対象外には理由が必要です。'
    if not re.fullmatch(r'[^/\\\x00-\x1f\x7f]+', value):
        return '設計レビュー: run id が不正です。'
    from round_gate import check_receipt, read_state_file, split_receipt_lines

    try:
        state = read_state_file(state_dir / f'{value}.state', strict=True)
        if state.get('kind_label') != '設計':
            return '設計レビュー: run id の種別が「設計」ではありません。'
        report = (state_dir / f'{value}.report').read_bytes().decode('utf-8')
    except (OSError, ValueError):
        return '設計レビュー: run id の state または報告を読めません。'
    receipt = check_receipt(state.get('head_sha', ''), state.get('content_hash', ''), report,
                            effective_prompt=state.get('effective_prompt', ''))
    if receipt.status != 'ok':
        return '設計レビュー: 報告を受領できません。' + receipt.reason
    if split_receipt_lines(report)[:1] != ['実装着手可']:
        return '設計レビュー: 報告の1行目が「実装着手可」ではありません。'
    return ''

REF_LINE = re.compile(r'^[\s>*+\-・]*(?:\d+[.)]\s*)?[「『\[【(（`]?(?:参照資料|参照|参考|見本|使う保存物)[^:：\n]{0,12}[:：]')
PATH_TOKEN = re.compile(r'[A-Za-z0-9_.~/@+\-*?\[\]{}]+')
FILE_EXT = re.compile(r'(?:^|/)[^/.][^/]*\.(?:md|txt|jsonl?|py|sh|tsx?|m?js|html|csv|tsv|ya?ml|sql|pdf|xlsx?|zip|toml|log|png|jpe?g|webp)$')


# commit 禁止なのに、いま変異確認をさせる依頼を見る。語で見るだけで、言い換えは通る。
COMMIT_BAN = re.compile(r'commit\s*(?:は|を)?\s*(?:しない|せず|禁止)')
MUTATION_DEMAND = re.compile(r'(?:変異確認|破壊確認)(?!の(?:結果|記録))[^。\n]{0,40}(?:当て|適用|確かめ|実施|実行|回し|回す)|(?:変異確認|破壊確認)を報告|緑のまま残った(?:もの|変異)|変異は試した後')
NO_MUTATION_NOW = re.compile(r'変異確認を(?:し|行わ)ない|変異確認は(?:しない|不要|後)|^見込み量:.*設計書', re.M)
NOT_A_DEMAND = re.compile(r'削ってはいけない|必須の関門|必須ゲート|一時(?:の場所|コピー|ディレクトリ)|隔離コピー|前回の止まり|次の依頼'
                          r'|(?:変異|破壊確認)[^。]{0,20}(?:不要|後で|後回し)|(?:変異(?:確認)?|破壊確認)(?:は|を)?(?:今回は)?しない|(?:頭|依頼元|依頼者|CC)(?:が|側)[^。]{0,30}(?:変異|破壊確認)')


def mutation_without_commit(body):
    return bool(COMMIT_BAN.search(body) and not NO_MUTATION_NOW.search(body)
                and any(MUTATION_DEMAND.search(line) and not NOT_A_DEMAND.search(line) for line in body.splitlines()))


def referenced_paths(line):
    """Absolute, ~/ and ./ paths, trailing-slash directories and files with a known extension, from one line."""
    text, found = re.sub(r'\w+://\S+', ' ', line), []
    for m in PATH_TOKEN.finditer(text):
        token = m.group().rstrip('.')
        next_to_text = [c for c in (text[m.start() - 1:m.start()] if m.start() else '', text[m.end():m.end() + 1])
                        if c.isalnum() and not c.isascii()]
        if next_to_text or any(c in token for c in '*?[]{}') or not re.search(r'[A-Za-z0-9]', token):
            continue  # 日本語に接した断片・glob・英数字なしは、どこからが道筋か決められないので見ない
        if token.startswith(('/', '~/', './', '../')) or token.endswith('/') or FILE_EXT.search(token):
            found.append(token)
    return found


def missing_paths(body, workdir):
    """(paths missing on 参照/見本/使う保存物 lines = stop, other missing absolute paths = warn only)."""
    stop, warn = [], []
    for line in body.splitlines():
        is_ref = bool(REF_LINE.match(line))
        for token in referenced_paths(line):
            if not is_ref and not token.startswith(('/', '~/')):
                continue
            path = Path(os.path.expanduser(token))
            if workdir is None and not path.is_absolute():
                continue
            if not (path if path.is_absolute() else Path(workdir) / path).exists():
                (stop if is_ref else warn).append(token)
    return list(dict.fromkeys(stop)), [t for t in dict.fromkeys(warn) if t not in stop]


def check_reference_paths(body, workdir):
    try:
        return missing_paths(body, workdir)
    except Exception:
        print('参照ファイルの存在確認ができませんでした（起動は止めません）。', file=sys.stderr)
        return [], []


def body_workdir(body):
    """CC の依頼には起動引数の作業場所が無いので、「作業場所:」の行の絶対パスを使う。無ければ None。"""
    m = re.search(r'^[\s*\-・]*作業場所[^:：\n]{0,8}[:：][ \t`]*((?:~/|/)[A-Za-z0-9_.@/\-]+)', body, re.M)
    path = Path(os.path.expanduser(m.group(1).rstrip('.'))) if m else None
    return path if path and path.is_dir() else None


def reference_stop(body, workdir):
    stop, warn = check_reference_paths(body, workdir)
    if warn:
        print('注意: 依頼文の次の道筋が存在しません（新しく作るファイルなら問題ありません）: ' + ' '.join(warn), file=sys.stderr)
    if stop:
        print('拒否: 「参照・見本・使う保存物」の行に書いた次の道筋が作業場所にありません。作業場所に置くか道筋を直してから出し直してください（まだ無いのが正しいファイルは、その行に書かず「作る:」の行に書く）:\n' + '\n'.join(stop), file=sys.stderr)
    return bool(stop)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--entrypoint', choices=('codex', 'cc'), required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--file')
    group.add_argument('--stdin', action='store_true')
    parser.add_argument('--workdir')
    args = parser.parse_args()
    if (args.entrypoint == 'codex') != bool(args.file):
        parser.error('codex requires --file; cc requires --stdin')
    return run(args)


def run(args, *, header=None):
  try:
    prompt_bytes = (header.encode('utf-8') if header is not None else
                    Path(args.file).read_bytes() if args.file else sys.stdin.buffer.read())
    body = prompt_bytes.decode('utf-8')
    if '\0' in body:
        raise ValueError
    fields = {}
    for key in ('直しの出所', '受領①累計', '受領②件数', '受領③7段'):
        fields[key] = [line[len(key) + 1:].strip() for line in body.splitlines()
                       if line.startswith(key + ':')]
    source = fields['直しの出所']
    reason = ''
    match = None
    if len(source) != 1 or not source[0]:
        reason = '直しの出所: は行頭に、空でない値つきで1行だけ必要です。'
    elif not source[0].startswith(('なし', 'レビュー')):
        reason = '直しの出所は「なし」か「レビュー」で始めてください。'
    elif source[0].startswith('なし'):
        source_line = next(i for i, line in enumerate(body.splitlines())
                           if line.startswith('直しの出所:'))
        match = re.search(r'巡[0-9]|指摘を反映', body if header is not None else '\n'.join(body.splitlines()[source_line + 1:]))
        if match:
            reason = '出所を「レビュー…」に直し、受領の3行を書く必要があります。語で見ているだけ・言い換えは通る。'
    elif source[0].startswith('レビュー'):
        match = re.search(r'Should', body, re.IGNORECASE)
        if match:
            reason = 'レビュー由来の直しには [Must] だけを入れる。[Should] は依頼文から外して別課題の候補として頭の報告に並べる（~/.claude/rules/review-receipt.md）。語で見ているだけ・言い換えは通る'
        elif any(len(fields[key]) != 1 or not fields[key][0] for key in fields if key != '直しの出所'):
            reason = 'レビューの直しには、空でない受領の3行がそれぞれ1行必要です。'
    if not reason:
        volume = [line[len('見込み量:'):].strip() for line in body.splitlines() if line.startswith('見込み量:')]
        if len(volume) != 1 or not (is_research(volume[0]) and volume[0][2:].strip().strip('（）()').strip() or
                                    not volume[0].startswith('なし') and re.search(r'\d+\s*ファイル', volume[0]) and re.search(r'\d+\s*行', volume[0])):
            reason = '見込み量: の行を、行頭・字下げなし・半角コロンで1行だけ書いてください。新しい試験ファイルも数えてください。例: 見込み量: 16ファイル・90行（追加＋削除）／調べもの・読むだけは 見込み量: なし（理由）'
    if not reason and args.entrypoint == 'codex' and source and source[0].startswith('なし') and not is_research(volume[0]):
        counts = [line[len('いま起きている件数:'):].strip() for line in body.splitlines() if line.startswith('いま起きている件数:')]
        count = re.search(r'(\d+)\s*件', counts[0]) if len(counts) == 1 else None
        if not count or (re.search(r'(?<!\d)[0０]\s*件', counts[0]) and '理由' not in counts[0]):
            reason = 'いま起きている件数: を行頭・字下げなし・半角コロンで1行、数字と件を含めて書き、0件なら理由も書いてください。例: いま起きている件数: 1件（対象と取得日）；自己申告で迂回でき、書き忘れと数えずに出すことを捕まえる検査です。'
    state_dir = Path(os.environ.get('CODEX_WATCH_DIR') or Path.home() / '.codex-watch')
    overrun = False
    if not reason and args.entrypoint == 'codex' and args.workdir:
        values = [line[len(RESTART_FIELD):].strip() for line in body.splitlines()
                  if line.startswith(RESTART_FIELD)]
        overrun = (len(values) != 1 or values[0] in ('', 'なし')) and previous_overrun(state_dir, args.workdir)
        if overrun:
            reason = RESTART_REASON
    if not reason and args.entrypoint == 'codex' and args.workdir and source and source[0].startswith('レビュー'):
        checks = [line[len('過剰の点検:'):] for line in body.splitlines() if line.startswith('過剰の点検:')]
        if (len(checks) != 1 or len(re.findall(r'\d+', checks[0])) < 2) and previous_review(state_dir, args.workdir):
            reason = '過剰の点検: を行頭に数字2つを含めて1行書いてください。例: 過剰の点検: 最初のレビューのあとに足した仕組み 3件／うち出所が無く外した 1件。自己申告で迂回できる＝捕まえるのは書き忘れ。'
    stop_match = OVERRUN_STOP if overrun else (match.group() if match else None)
    if match and header is not None:
        example = '確認結果を取り入れる' if source[0].startswith('なし') else '[Must] の対象を修正する'
        print(f'拒否: {match.group()!r} を含む引数があります。書き換え例: {example}', file=sys.stderr)
        return 2
    if stop_match and header is None:
        log_dir = state_dir if overrun else Path.home() / '.codex-watch'
        log = log_dir / 'receipt-gate-stops.log'
        stops = log.parent / 'receipt-gate-stops'
        stops.mkdir(parents=True, exist_ok=True, mode=0o700)
        stopped_at = datetime.now().astimezone()
        sha256 = hashlib.sha256(prompt_bytes).hexdigest()
        snapshot = stops / f'{stopped_at.strftime("%Y%m%dT%H%M%S.%f%z")}-{sha256[:12]}.md'
        with os.fdopen(os.open(snapshot, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as stream:
            stream.write(prompt_bytes)
        with log.open('a', encoding='utf-8') as stream:
            row = {'time': stopped_at.isoformat(),
                                     'prompt': str(Path(args.file).resolve()) if args.file else None,
                                     'match': stop_match,
                                     'snapshot': str(snapshot), 'sha256': sha256}
            if args.entrypoint == 'cc':
                row['entrypoint'] = 'cc'
            stream.write(json.dumps(row, ensure_ascii=False) + '\n')
  except (OSError, UnicodeError, ValueError):
    reason = '依頼文の読取・写しの保存または停止ログの記録に失敗しました（UTF-8必須・NUL不可）。'
  if reason:
    if reason.startswith(('見込み量', 'いま起きている件数', '共通部品', '過剰の点検')) or reason == RESTART_REASON:
        print('拒否: ' + reason, file=sys.stderr)
        return 2
    if reason.startswith('出所を「レビュー…」'):
        reason += '調査・集計・下書きなど直しでない依頼なら、該当する語を言い換え、受領の行は書かずに出し直してください。'
    print('拒否: ' + reason + """
~/.claude/rules/review-receipt.md の3手順を、直しの依頼前に済ませてください:
①起点からの累計と未追跡 ②各[Must]の危険の件数・母集団・取得日 ③足す前に7段。
行頭・字下げなし・半角コロンで書く例:
直しの出所: レビュー巡1（対象版・出所）
受領①累計: 起点abc123から1 commit・2ファイル・+10/-2、未追跡0件
受領②件数: M1=対象10件中2件（YYYY-MM-DD取得）
受領③7段: M1は㋑、既存の起動口を再利用
レビュー由来でなければ「直しの出所: なし（新規実装）」を1行。
既知の書き方だけを見る・自己申告なので迂回できる（捕まえるのは書き忘れ）。
「なし」の本文は 巡[0-9]|指摘を反映 で検査します。語で見ているだけ・言い換えは通る。
「レビュー」の依頼文は、出所・受領の行を含む本文全体に Should の語（大文字小文字を問わない）があれば止まります。件数（例: Should 0件）も書かず、本人が承認した中程度の指摘を直すときも語を使わずに書く。""", file=sys.stderr)
    return 2
  if args.entrypoint == 'cc' and reference_stop(body, body_workdir(body)):
    return 2
  if args.entrypoint == 'codex':
    reason = design_review_error(body, state_dir)
    if reason:
        print('拒否: ' + reason, file=sys.stderr)
        return 2
    if not is_research(volume[0]):
        parts = [line[len('共通部品:'):].strip() for line in body.splitlines() if line.startswith('共通部品:')]
        if len(parts) != 1 or not parts[0] or (parts[0] == 'なし' or re.fullmatch(r'なし（.*）', parts[0]) and not re.sub(r'[（）()\s]', '', parts[0][3:-1])):
            print('拒否: 共通部品: を行頭に1行、既存の名前・新規・なし（理由）のいずれかで書いてください。', file=sys.stderr)
            return 2
        trims = [line[len('削れるか:'):].strip() for line in body.splitlines() if line.startswith('削れるか:')]
        if header is None and (len(trims) != 1 or not re.fullmatch(r'(削ったもの|削れるものなし)（\s*\S.*）', trims[0])):
            print('拒否: 削れるか: を行頭に1行、削ったもの（…）か削れるものなし（理由）で書いてください。根本の直しは削らず、削るのはその中身（余計な機構・先回りの対策・使われない分岐や試験）。書き忘れだけを捕まえる・自己申告で迂回できる。', file=sys.stderr)
            return 2
    if header is None and not is_research(volume[0]) and mutation_without_commit(body):
        print('拒否: 変異確認は、試す実装を commit 済みにして専用の作業場所で回す決め（~/.claude/refs/verify-checks-by-breaking.md）なので、'
              'commit 禁止と両立しません。commit 禁止を外すか、変異確認は頭が commit した後の別の依頼に分けてください'
              '（語で見ているだけ・言い換えは通る）。', file=sys.stderr)
        return 2
    if args.workdir and reference_stop(body, args.workdir):
        return 2
  if header is None:
    print(f'receipt-gate v1 pass sha256={hashlib.sha256(prompt_bytes).hexdigest()}')
  return 0


if __name__ == '__main__':
    sys.exit(main())
