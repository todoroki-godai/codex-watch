#!/usr/bin/env python3
"""Break isolated copies; negative survivors fail this command. Never run real AWS/Codex."""
import difflib
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / '.tmp/awsdev4-mutations'
assert not subprocess.check_output(['git', 'status', '--porcelain'], cwd=ROOT), 'commit first'
BASE = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT).decode().strip()
OUT.mkdir(parents=True, exist_ok=True)
cases = [
    ('cleanup-early', 'bin/codex-impl', '\ntrap remove_aws_credentials EXIT', '\n: # skip parent cleanup', 'credentials_removed_on_invalid_skills_filter'),
    ('cleanup-workdir-fallback', 'bin/codex-impl', '"$CODEX_AWS_ACCOUNT" "$GIT_DIR_ABS"', '"$CODEX_AWS_ACCOUNT" "${GIT_DIR_ABS:-$WORKDIR}"', 'no_credentials_outside_git'),
    ('cleanup-background', 'bin/codex-impl', '  trap remove_aws_credentials EXIT', '  : # skip wrapper cleanup', 'credentials_removed_after_child_stops'),
    ('cleanup-log-before-trap', 'bin/codex-impl', '  trap remove_aws_credentials EXIT\n  exec </dev/null >"$LOG_FILE" 2>&1', '  exec </dev/null >"$LOG_FILE" 2>&1\n  trap remove_aws_credentials EXIT', 'credentials_removed_if_log_cannot_open'),
    ('cleanup-docker-exception', 'lib/codex_impl_aws.py', 'atexit.register(cleanup, missing_ok=True)', 'atexit.register(lambda: None)', 'credentials_removed_on_docker_config_failure'),
    # Bash DEBUG reports the array assignment as one command. Append the changed
    # option separately so its execution also appears in the line trace.
    ('env-narrow-default-excludes', 'bin/codex-impl',
     '  -c \'shell_environment_policy.ignore_default_excludes=false\'\n'
     '  -c "shell_environment_policy.set.AWS_PROFILE=\\"$AWS_LAUNCH_PROFILE\\"")',
     '  -c "shell_environment_policy.set.AWS_PROFILE=\\"$AWS_LAUNCH_PROFILE\\"")\n'
     'SANDBOX_ARGS+=(-c \'shell_environment_policy.ignore_default_excludes=true\')', 'positive_permissions'),
    ('env-narrow-path-override', 'bin/codex-impl', '  SANDBOX_ARGS+=(-c "$(python3 -c \'import json, os; print("shell_environment_policy.set.AWS_SHARED_CREDENTIALS_FILE=', '  : # SANDBOX_ARGS+=(-c "$(python3 -c \'import json, os; print("shell_environment_policy.set.AWS_SHARED_CREDENTIALS_FILE=', 'positive_permissions'),
    ('env-narrow-file-mode', 'lib/codex_impl_aws.py', 'os.fchmod(stream.fileno(), 0o600)', 'os.fchmod(stream.fileno(), 0o644)', 'positive_permissions'),
    ('env-narrow-common-dir', 'bin/codex-impl', '"$CODEX_AWS_ACCOUNT" "$GIT_DIR_ABS"', '"$CODEX_AWS_ACCOUNT" "$GIT_COMMON_ABS"', 'positive_permissions'),
    ('env-narrow-env-alias', 'lib/codex_impl_aws.py', "            updates['AWS_SHARED_CREDENTIALS_FILE']", "            updates['RUN_AUTH'] = credentials['AWS_SESSION_TOKEN']\n            updates['AWS_SHARED_CREDENTIALS_FILE']", 'positive_permissions'),
    ('env-narrow-argv-value', 'bin/codex-impl', '  export -n AWS_SHARED_CREDENTIALS_FILE',
     '  SANDBOX_ARGS+=(-c "shell_environment_policy.set.RUN_AUTH=\\"$(sed -n \'2s/^[^=]*= //p\' "$AWS_SHARED_CREDENTIALS_FILE")\\"")\n'
     '  export -n AWS_SHARED_CREDENTIALS_FILE', 'positive_permissions'),
    ('env-narrow-profile-swap', 'lib/codex_impl_aws.py', "profiles = ('codex-dev',", "profiles = ('default',", 'positive_permissions'),
    ('remove-config-check', 'lib/codex_impl_aws.py', '        check_codex_config(sys.argv[2])', '        pass', 'config_rejected_before_launch or existing_set_cannot_reinject_prod'),
    ('weaken-aws-prefix', 'lib/codex_impl_aws.py', "key.startswith('AWS_')", "key.startswith('AWS_ACCESS_')", 'config_rejected_before_launch'),
    ('enumerate-known-aws-keys', 'lib/codex_impl_aws.py', "key.startswith('AWS_')", "key in ('AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'AWS_SESSION_TOKEN', 'AWS_ENDPOINT_URL')", 'config_rejected_before_launch'),
    ('skip-profiles', 'lib/codex_impl_aws.py', '(data, *profiles.values())', '(data,)', 'config_rejected_before_launch'),
    ('ignore-invalid-config', 'lib/codex_impl_aws.py', "sys.exit('拒否: Codex 設定を読み取り・解析できず判定不能です')", 'pass', 'config_rejected_before_launch or unreadable_config_rejected'),
    ('wrong-account', 'lib/codex_impl_aws.py', "== '669126230735'", "!= '669126230735'", 'failure_has_no_credentials and wrong'),
    ('remove-deny', 'bin/codex-impl', 'aws = \'"~/.aws"="deny"\'', 'aws = \'"~/.aws"="read"\'', 'positive_permissions'),
    ('remove-gitdir', 'bin/codex-impl', 'sys.argv[1:] if p', 'sys.argv[1:2] if p', 'positive_permissions'),
    ('restore-sandbox', 'bin/codex-impl', 'exec -C "$WORKDIR" ${SANDBOX_ARGS[@]+',
     'exec -s workspace-write -C "$WORKDIR" ${SANDBOX_ARGS[@]+', 'positive_permissions'),
    # Additional bypass classes: ambient authority, time validity, code/data confusion.
    ('retain-parent-credentials', 'lib/codex_impl_aws.py', "if name.startswith(('AWS_', 'CODEX_AWS_DOCS_')) and", "if False and name.startswith(('AWS_', 'CODEX_AWS_DOCS_')) and", 'failure_has_no_credentials and wrong'),
    ('accept-expired', 'lib/codex_impl_aws.py', 'expiration <= dt.datetime.now(dt.timezone.utc)', 'False', 'failure_has_no_credentials and expired'),
    ('shell-expansion', 'lib/codex_impl_aws.py', 'shlex.quote(value)', 'value', 'export_is_data_not_shell'),
    ('positive-equivalent', 'lib/codex_impl_aws.py', "== '669126230735'", "in ('669126230735',)", 'positive_permissions'),
    ('dev-remove-arn', 'lib/codex_impl_aws.py', "identity['Arn'].startswith('arn:aws:sts::669126230735:assumed-role/codex-readonly-shared/')", 'True', 'failure_has_no_credentials and admin'),
    ('dev-prefix-collision', 'lib/codex_impl_aws.py', "assumed-role/codex-readonly-shared/'", "assumed-role/codex-readonly-shared'", 'failure_has_no_credentials and prefix'),
    ('dev-arn-account', 'lib/codex_impl_aws.py', "identity['Arn'].startswith('arn:aws:sts::669126230735:assumed-role/codex-readonly-shared/')", "'assumed-role/codex-readonly-shared/' in identity['Arn']", 'failure_has_no_credentials and arn-account'),
    ('dev-export-head-profile', 'lib/codex_impl_aws.py', "['aws', 'sts', 'assume-role', '--profile', 'aws-updater-index-stg',\n                    '--role-arn', 'arn:aws:iam::669126230735:role/codex-readonly-shared',\n                    '--role-session-name', 'codex-impl', '--duration-seconds', '3600',\n                    '--output', 'json']", "['aws', 'configure', 'export-credentials', '--profile', 'aws-updater-index-stg', '--format', 'process']", 'positive_permissions'),
    ('docs-remove-account', 'lib/codex_impl_aws.py', "identity['Account'] == '670352692792'", 'True', 'docs_failure_never_falls_back and (669126230735 or 682251233834)'),
    ('docs-remove-arn', 'lib/codex_impl_aws.py', "identity['Arn'].startswith('arn:aws:sts::670352692792:assumed-role/codex-readonly/')", 'True', 'docs_failure_never_falls_back and admin'),
    ('docs-export-head-profile', 'lib/codex_impl_aws.py', "['aws', 'sts', 'assume-role', '--profile', 'aws-updater-bc-dev',\n                    '--role-arn', 'arn:aws:iam::670352692792:role/codex-readonly',\n                    '--role-session-name', 'codex-impl', '--duration-seconds', '3600',\n                    '--output', 'json']", "['aws', 'configure', 'export-credentials', '--profile', 'aws-updater-bc-dev', '--format', 'process']", 'docs_verified_credentials_and_aliases and ok'),
    ('docs-retain-parent', 'lib/codex_impl_aws.py', 'del os.environ[name]', 'pass', 'docs_failure_never_falls_back and assume-fail'),
    ('docs-set-reinjection', 'lib/codex_impl_aws.py', "key.startswith('CODEX_AWS_DOCS_')", 'False', 'docs_config_reinjection_rejected'),
    # Independently explored input classes: namespace confusion and code/data confusion.
    ('docs-prefix-collision', 'lib/codex_impl_aws.py', "assumed-role/codex-readonly/'", "assumed-role/codex-readonly'", 'docs_failure_never_falls_back and prefix'),
    ('docs-partition-confusion', 'lib/codex_impl_aws.py', "identity['Arn'].startswith('arn:aws:sts::670352692792:assumed-role/codex-readonly/')", "'assumed-role/codex-readonly/' in identity['Arn']", 'docs_failure_never_falls_back and (partition or arn-account)'),

    ('docs-also-get-dev', 'lib/codex_impl_aws.py', '    updates = prepare_stg()', '    prepare(config, sys.argv[2])\n    updates = prepare_stg()', 'docs_verified_credentials_and_aliases and ok'),
    ('docs-fallback-dev', 'lib/codex_impl_aws.py', '    if updates[\'CODEX_IMPL_AWS_STATE\']', "    if updates['AWS_SHARED_CREDENTIALS_FILE'] == '/dev/null': updates.update(prepare(config, sys.argv[2]))\n    if updates['CODEX_IMPL_AWS_STATE']", 'docs_failure_never_falls_back and assume-fail'),
    ('docs-invalid-declaration', 'bin/_codex_common.sh', "if account != 'docs-ro':", 'if False:', 'invalid_declaration_rejected and dev'),
    ('docs-select-dev', 'lib/codex_impl_aws.py', "    docs = sys.argv[1] == 'docs-ro'", '    docs = False', 'docs_verified_credentials_and_aliases and ok'),
    ('docs-standard-dev-credentials', 'lib/codex_impl_aws.py', "    if updates['CODEX_IMPL_AWS_STATE']", "    if docs: updates.update(AWS_ACCESS_KEY_ID='DEVFAKEKEY', AWS_SECRET_ACCESS_KEY='devsecret', AWS_SESSION_TOKEN='devtok')\n    if updates['CODEX_IMPL_AWS_STATE']", 'real_export_credentials and docs-ro'),
    # Additional bypass classes: declaration filesystem type and byte decoding.
    ('docs-unreadable-declaration', 'bin/_codex_common.sh', 'except (OSError, UnicodeError):\n    sys.exit(1)\nif account', "except (OSError, UnicodeError):\n    account = 'docs-ro'\nif account", 'invalid_declaration_rejected and (directory or dangling)'),
    ('docs-invalid-encoding', 'bin/_codex_common.sh', 'read_text().strip()\nexcept (OSError, UnicodeError):\n    sys.exit(1)\nif account', "read_text(errors='ignore').strip()\nexcept (OSError, UnicodeError):\n    sys.exit(1)\nif account", 'invalid_declaration_rejected'),

    ('stg-accept-prod', 'bin/codex-impl', '= aws-updater-index-stg ]; then', '= aws-updater-index-prod ]; then', 'stg_rejects_other_profiles and prod'),
    ('stg-accept-other', 'bin/codex-impl', '= aws-updater-index-stg ]; then', '= other ]; then', 'stg_rejects_other_profiles and [other]'),
    ('stg-match-shell-option', 'bin/codex-impl', 'if [ "${CODEX_IMPL_AWS_PROFILE:-}" = aws-updater-index-stg ]; then', 'if [[ "${CODEX_IMPL_AWS_PROFILE:-}" == aws-updater-index-stg ]]; then', 'stg_rejects_other_profiles and [AWS-UPDATER-INDEX-STG]'),
    ('stg-ignore-account', 'lib/codex_impl_aws.py', "identity['Account'] != '669126230735' or", 'False or', 'stg_rejects_unverified_identity and wrong'),
    ('stg-ignore-exit', 'lib/codex_impl_aws.py', 'timeout=30, check=True)\n        identity = json.loads(result.stdout)', 'timeout=30, check=False)\n        identity = json.loads(result.stdout)', 'stg_rejects_unverified_identity and expired'),
    ('stg-coerce-account', 'lib/codex_impl_aws.py', "identity['Account'] != '669126230735' or", "str(identity['Account']) != '669126230735' or", 'stg_rejects_unverified_identity and numeric'),
    ('stg-ignore-arn', 'lib/codex_impl_aws.py', "not identity['Arn'].startswith(\n                'arn:aws:sts::669126230735:assumed-role/AWSReservedSSO_')", 'False', 'stg_rejects_unverified_identity and iam'),
    ('stg-arn-contains', 'lib/codex_impl_aws.py', "identity['Arn'].startswith(\n                'arn:aws:sts::669126230735:assumed-role/AWSReservedSSO_')", "'arn:aws:sts::669126230735:assumed-role/AWSReservedSSO_' in identity['Arn']", 'stg_rejects_unverified_identity and embedded'),
    ('stg-arn-role-only', 'lib/codex_impl_aws.py', "identity['Arn'].startswith(\n                'arn:aws:sts::669126230735:assumed-role/AWSReservedSSO_')", "'assumed-role/AWSReservedSSO_' in identity['Arn']", 'stg_rejects_unverified_identity and arn-account'),
    ('stg-empty-profile', 'bin/codex-impl', '${CODEX_IMPL_AWS_PROFILE+x}', '${CODEX_IMPL_AWS_PROFILE:-}', 'stg_rejects_other_profiles'),
    ('stg-trim-profile', 'bin/codex-impl', '${CODEX_IMPL_AWS_PROFILE+x}', '${CODEX_IMPL_AWS_PROFILE// /}', 'stg_rejects_other_profiles'),
    ('stg-inherit-probe-env', 'lib/codex_impl_aws.py', 'env=probe_env | settings', 'env=dict(os.environ) | settings', 'stg_launches_with_verified_profile'),
    ('stg-widen-read', 'bin/codex-impl', '    aws +=', '    aws = \'"~/.aws"="read"\'\n    aws +=', 'stg_launches_with_verified_profile'),
    ('positive-stg-equivalent', 'lib/codex_impl_aws.py', "['Account'] != '669126230735' or", "['Account'] not in ('669126230735',) or", 'stg_launches_with_verified_profile'),
]
TRACE_WRAPPER = r'''import json,os,runpy,sys
from pathlib import Path
args=sys.argv[1:]
if not args or not (args[0] in ('-', '-c') or args[0].endswith('/lib/codex_impl_aws.py')):
    os.execv(sys.executable, [sys.executable, *args])
filename=args[0] if args[0] not in ('-', '-c') else ('<stdin>' if args[0]=='-' else '<string>')
source=(sys.stdin.read() if args[0]=='-' else args[1]) if filename.startswith('<') else Path(filename).read_text()
lines=set()
def trace(frame,event,arg):
    if event=='line' and frame.f_code.co_filename==filename: lines.add(frame.f_lineno)
    return trace
sys.argv=args if args[0]!='-c' else ['-c',*args[2:]]
sys.settrace(trace)
try:
    if filename.startswith('<'): exec(compile(source,filename,'exec'), {'__name__':'__main__'})
    else: runpy.run_path(filename,run_name='__main__')
finally:
    sys.settrace(None)
    Path(os.environ['CODEX_MUTATION_TRACE'],str(os.getpid())+'.json').write_text(json.dumps({'filename':filename,'source':source,'lines':sorted(lines)}))
'''
results = []
for name, filename, old, new, select in cases:
    if sys.argv[1:] and not name.startswith(tuple(sys.argv[1:])):
        continue
    folder = OUT / name
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir()
    for sub in ('bin', 'lib', 'templates'):
        shutil.copytree(ROOT / sub, folder / sub, ignore=shutil.ignore_patterns('__pycache__'))
    original = (folder / filename).read_text()
    assert original.count(old) == (2 if name == 'accept-expired' else 1), (name, old)
    mutated = original.replace(old, new)
    if name in ('docs-export-head-profile', 'dev-export-head-profile'):
        mutated = mutated.replace("data = data['Credentials']", "data = data.get('Credentials', data)")
    diff = ''.join(difflib.unified_diff(original.splitlines(True), mutated.splitlines(True), fromfile=filename, tofile=filename))
    assert diff and original != mutated
    (folder / 'mutation.diff').write_text(diff)
    changed = {i+1 for tag, a, b, c, d in difflib.SequenceMatcher(None, original.splitlines(), mutated.splitlines()).get_opcodes() if tag != 'equal' for i in range(c,d)}
    (folder / filename).write_text(mutated)
    trace_dir = folder / 'trace'
    trace_dir.mkdir()
    wrapper_dir = folder / 'trace-bin'
    wrapper_dir.mkdir()
    # Trace code lines without recording locals, environment values, or AWS output.
    wrapper = wrapper_dir / 'python3'
    wrapper.write_text('#!' + sys.executable + '\n' + TRACE_WRAPPER)
    wrapper.chmod(0o755)
    # Shell DEBUG observes line numbers only. Python stdin tracing covers heredocs.
    shell = folder / 'bin/codex-impl'
    shell.write_text(shell.read_text().replace('set -euo pipefail', 'set -euo pipefail; set -T\ntrap \'printf "%s\\n" "$LINENO" >> "$CODEX_MUTATION_TRACE/bash-lines"\' DEBUG'))
    command = [sys.executable, '-m', 'pytest', str(ROOT / 'tests/test_codex_impl_aws.py'),
               '-q', '--tb=short', '-k', select, '--basetemp', str(folder / 'tmp')]
    env = dict(os.environ, CODEX_AWS_TEST_ROOT=str(folder), PYTHONDONTWRITEBYTECODE='1',
               CODEX_MUTATION_TRACE=str(trace_dir), PATH=str(wrapper_dir)+os.pathsep+os.environ['PATH'])
    result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=45)
    (folder / 'pytest.log').write_text(result.stdout + result.stderr)
    expected = 0 if name.startswith('positive-') else 1
    # Require assertion failure, not a setup/import/collection failure.
    ok = result.returncode == expected and ((('AssertionError' in result.stdout or 'E   assert' in result.stdout) and 'TOMLDecodeError' not in result.stdout and 'ERROR ' not in result.stdout) if expected else 'passed' in result.stdout)
    reached = set()
    for trace_file in trace_dir.glob('*.json'):
        trace = json.loads(trace_file.read_text())
        if trace['filename'] == str(folder / filename):
            reached.update(trace['lines'])
        elif trace['filename'] in ('<stdin>', '<string>'):
            source = trace['source']
            if filename.startswith('bin/') and source in mutated:
                start = mutated[:mutated.index(source)].count('\n')
                reached.update(start + line for line in trace['lines'])
    if filename.startswith('bin/') and (trace_dir / 'bash-lines').exists():
        # Instrumentation inserted exactly one line after set -euo pipefail.
        reached.update(int(line)-1 for line in (trace_dir / 'bash-lines').read_text().splitlines())
    hit = sorted(changed & reached)
    ok = ok and bool(hit)
    record = dict(name=name, baseline=BASE, diff_sha256=hashlib.sha256(diff.encode()).hexdigest(),
                  changed_lines=sorted(changed), executed_changed_lines=hit, command=command, exit=result.returncode, ok=ok,
                  transformation={'file':filename,'old':old,'new':new},
                  summary=result.stdout.strip().splitlines()[-1])
    # Restore the isolated copy too; preserve only diff/trace/test evidence.
    files = dict.fromkeys((filename, 'bin/codex-impl'))
    for relative in files:
        (folder / relative).write_bytes((ROOT / relative).read_bytes())
    restored = [hashlib.sha256(b''.join(hashlib.sha256((base / relative).read_bytes()).digest()
                                      for relative in files)).digest() for base in (folder, ROOT)]
    record['restored'] = restored[0] == restored[1]
    record['ok'] = record['ok'] and record['restored']
    results.append(record)
    print(json.dumps(record, ensure_ascii=False), flush=True)
    (OUT / 'results.json').write_text(json.dumps(results, ensure_ascii=False, indent=2))
assert subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT).decode().strip() == BASE
assert not subprocess.check_output(['git', 'status', '--porcelain'], cwd=ROOT), 'dirty after mutations'
print(f"{sum(r['ok'] for r in results)}/{len(results)} mutations verified; worktree clean")
sys.exit(0 if results and all(record['ok'] for record in results) else 1)
