"""Contract checks: fake git/AWS/Codex only; never persist credential values."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import tomllib

import pytest

ROOT = Path(os.environ.get('CODEX_AWS_TEST_ROOT', Path(__file__).resolve().parents[1]))
REAL_AWS = shutil.which('aws')  # Resolve before autouse offline PATH shielding.
SECRETS = ['AKIA_FAKE_SENTINEL', 'secret_FAKE_SENTINEL', 'token_FAKE_SENTINEL']


def executable(path, source):
    path.write_text('#!/usr/bin/env python3\n' + source)
    path.chmod(0o755)


@pytest.fixture
def launch(tmp_path):
    fake = tmp_path / 'bin'
    fake.mkdir()
    work = tmp_path / 'work'
    work.mkdir()
    prompt = tmp_path / 'prompt'
    prompt.write_text('直しの出所: なし\n見込み量: 1ファイル・1行\nいま起きている件数: 1件\n設計レビュー: 対象外（試験）\n共通部品: 新規\n削れるか: 削れるものなし（試験）\noffline test')
    common = str(tmp_path / 'shared "repo" \\ dir/.git')
    gitdir = common + '/worktrees/test'
    Path(gitdir).mkdir(parents=True)
    executable(fake / 'git', '''import os,sys
if not os.environ['TEST_GITDIR']: sys.exit(128)
if '--absolute-git-dir' in sys.argv: print(os.environ['TEST_GITDIR'])
elif '--git-common-dir' in sys.argv: print(os.environ['TEST_COMMON'])
elif '--show-toplevel' in sys.argv: print(os.environ['TEST_WORK'])
else: sys.exit(128)
''')
    executable(fake / 'docker', '''import json,os,sys
from pathlib import Path
if os.environ.get('TEST_DOCKER_FAIL'): sys.exit(1)
if os.environ.get('DOCKER_HOST'): print(os.environ['DOCKER_HOST']); sys.exit(0)
config=Path(os.environ['DOCKER_CONFIG'])
data=json.loads((config/'config.json').read_text())
name=os.environ.get('DOCKER_CONTEXT') or data.get('currentContext','default')
try: print((config/'contexts'/name).read_text())
except OSError: sys.exit(1)
''')
    executable(fake / 'aws', '''import json,os,sys
from pathlib import Path
with Path(os.environ['TEST_CALLS']).open('a') as f: f.write(json.dumps(sys.argv[1:])+'\\n')
if 'get-caller-identity' in sys.argv and '--profile' in sys.argv:
    assert sys.argv[1:] == ['sts', 'get-caller-identity', '--profile', 'aws-updater-index-stg', '--output', 'json']
    assert {k:v for k,v in os.environ.items() if k.startswith('AWS_')} == {
        'AWS_CONFIG_FILE': str(Path.home()/'.aws/config'), 'AWS_SHARED_CREDENTIALS_FILE':'/dev/null',
        'AWS_EC2_METADATA_DISABLED':'true', 'AWS_IGNORE_CONFIGURED_ENDPOINT_URLS':'true'}
    mode = os.environ.get('TEST_STG_MODE', 'ok')
    if mode == 'expired':
        print(json.dumps({'Account':'669126230735', 'Arn':'arn:aws:sts::669126230735:assumed-role/AWSReservedSSO_Admin_x/session', 'detail':'token_FAKE_SENTINEL'}))
        print('secret_FAKE_SENTINEL', file=sys.stderr)
        sys.exit(1)
    if mode == 'malformed': print('{'); sys.exit(0)
    arn = 'arn:aws:sts::669126230735:assumed-role/AWSReservedSSO_Admin_x/session'
    arn = {'iam':'arn:aws:iam::669126230735:user/example', 'embedded':'x'+arn,
           'arn-account':arn.replace('669126230735', '682251233834'), 'null':None}.get(mode, arn)
    identity = {'Account': {'wrong':'682251233834', 'numeric':669126230735}.get(mode, '669126230735'), 'Arn':arn}
    if mode == 'missing-arn': del identity['Arn']
    print(json.dumps(identity))
    sys.exit(0)
docs=os.environ.get('TEST_DOCS_MODE','assume-fail')
if 'export-credentials' in sys.argv and 'aws-updater-bc-dev' in sys.argv:
    Path(os.environ['TEST_DOCS_PROBE']).write_text('true')
    print(json.dumps({'AccessKeyId':'admin_DUMMY_key','SecretAccessKey':'admin_DUMMY_secret','SessionToken':'admin_DUMMY_token','Expiration':'2099-01-02T03:04:05Z'})); sys.exit(0)
if 'get-caller-identity' in sys.argv and os.environ.get('AWS_ACCESS_KEY_ID')=='admin_DUMMY_key':
    print(json.dumps({'Account':'670352692792','Arn':'arn:aws:sts::670352692792:assumed-role/AWSReservedSSO_AdministratorAccess_x/admin'})); sys.exit(0)
if ('assume-role' in sys.argv and 'aws-updater-bc-dev' in sys.argv) or ('get-caller-identity' in sys.argv and os.environ.get('AWS_ACCESS_KEY_ID')=='DOCS_FAKE_KEY'):
    Path(os.environ['TEST_DOCS_PROBE']).write_text(json.dumps(not any(k.startswith('CODEX_AWS_DOCS_') for k in os.environ)))
    assert not any(k.startswith('CODEX_AWS_DOCS_') for k in os.environ)
    if 'assume-role' in sys.argv:
        assert sys.argv[sys.argv.index('--profile')+1]=='aws-updater-bc-dev'
        assert sys.argv[sys.argv.index('--role-arn')+1]=='arn:aws:iam::670352692792:role/codex-readonly'
        if docs=='assume-fail': sys.exit(1)
        v={'AccessKeyId':'DOCS_FAKE_KEY','SecretAccessKey':'DOCS_FAKE_SECRET','SessionToken':'DOCS_FAKE_TOKEN','Expiration':'2099-01-02T03:04:05Z'}
        if docs=='expired': v['Expiration']='2000-01-01T00:00:00Z'
        if docs=='missing': del v['SessionToken']
        if docs=='quoted': v['SecretAccessKey']='quote"'+chr(92)+'back$(touch${IFS}'+os.environ['TEST_MARKER']+')'
        print(json.dumps({'Credentials':v})); sys.exit(0)
    assert '--profile' not in sys.argv and 'AWS_PROFILE' not in os.environ
    assert os.environ['AWS_SHARED_CREDENTIALS_FILE']=='/dev/null'
    assert os.environ['AWS_SESSION_TOKEN']=='DOCS_FAKE_TOKEN'
    account=docs if docs in ('669126230735','682251233834') else '670352692792'
    arn='arn:aws:sts::670352692792:assumed-role/codex-readonly/codex-impl'
    if docs=='admin': arn='arn:aws:sts::670352692792:assumed-role/AWSReservedSSO_AdministratorAccess_x/admin'
    if docs=='prefix': arn='arn:aws:sts::670352692792:assumed-role/codex-readonly-evil/probe'
    if docs=='partition': arn=arn.replace('arn:aws:', 'arn:aws-cn:')
    if docs=='arn-account': arn=arn.replace('670352692792', '682251233834')
    if docs=='sts-fail': sys.exit(1)
    print(json.dumps({'Account':account,'Arn':arn})); sys.exit(0)
if 'assume-role' in sys.argv:
    assert sys.argv[sys.argv.index('--profile')+1]=='aws-updater-index-stg'
    assert sys.argv[sys.argv.index('--role-arn')+1]=='arn:aws:iam::669126230735:role/codex-readonly-shared'
assert 'AWS_ENDPOINT_URL_STS' not in os.environ
mode=os.environ.get('TEST_MODE','ok')
if 'get-caller-identity' in sys.argv:
    assert '--profile' not in sys.argv
    assert 'AWS_PROFILE' not in os.environ and 'AWS_DEFAULT_PROFILE' not in os.environ
    assert os.environ['AWS_SHARED_CREDENTIALS_FILE']=='/dev/null'
    assert os.environ['AWS_ACCESS_KEY_ID']=='AKIA_FAKE_SENTINEL'
    assert os.environ['AWS_SESSION_TOKEN']=='token_FAKE_SENTINEL'
    assert os.environ['AWS_SECRET_ACCESS_KEY']==('quote$(touch${IFS}' + os.environ['TEST_MARKER'] + ')' if mode=='injection' else 'secret_FAKE_SENTINEL')
    if mode=='sts-fail':
        print('secret_FAKE_SENTINEL',file=sys.stderr); sys.exit(1)
    account='682251233834' if mode in ('wrong','rotated') else '669126230735'
    role={'admin':'AWSReservedSSO_AdministratorAccess_x','other-role':'codex-readonly','prefix':'codex-readonly-shared-evil'}.get(mode,'codex-readonly-shared')
    arn='arn:aws:sts::'+('682251233834' if mode=='arn-account' else '669126230735')+':assumed-role/'+role+'/codex-impl'
    print(json.dumps({'Account':account,'Arn':arn})); sys.exit(0)
if mode=='export-fail':
    print('secret_FAKE_SENTINEL'); print('token_FAKE_SENTINEL',file=sys.stderr); sys.exit(1)
v={'Version':1,'AccessKeyId':'AKIA_FAKE_SENTINEL','SecretAccessKey':'secret_FAKE_SENTINEL','SessionToken':'token_FAKE_SENTINEL','Expiration':'2099-01-02T03:04:05Z'}
if mode=='expired': v['Expiration']='2000-01-01T00:00:00Z'
if mode=='missing': del v['SessionToken']
if mode=='bad-time': v['Expiration']='token_FAKE_SENTINEL'
if mode=='injection': v['SecretAccessKey']="quote$(touch${IFS}" + os.environ['TEST_MARKER'] + ")"
if mode=='malformed': print('{'); sys.exit(0)
print(json.dumps({'Credentials':v}))
''')
    executable(fake / 'codex', '''import fnmatch,json,os,sys,tomllib
from pathlib import Path
if sys.argv[1:] == ['--version']:
    print('codex-cli 0.175.0')
    sys.exit(0)
sys.stdin.read()
expected=['AKIA_FAKE_SENTINEL','secret_FAKE_SENTINEL','token_FAKE_SENTINEL']
if os.environ.get('TEST_MODE')=='injection': expected[1]="quote$(touch${IFS}" + os.environ['TEST_MARKER'] + ")"
names=['AWS_ACCESS_KEY_ID','AWS_SECRET_ACCESS_KEY','AWS_SESSION_TOKEN']
doc_names=['CODEX_AWS_DOCS_'+n for n in ('ACCESS_KEY_ID','SECRET_ACCESS_KEY','SESSION_TOKEN')]
doc_values=['DOCS_FAKE_KEY','DOCS_FAKE_SECRET','DOCS_FAKE_TOKEN']
if os.environ.get('TEST_DOCS_MODE')=='quoted': doc_values[1]='quote"'+chr(92)+'back$(touch${IFS}'+os.environ['TEST_MARKER']+')'
# Offline model of documented inherit -> default exclude -> exclude -> set -> include.
policy={'inherit':'all','ignore_default_excludes':True,'set':{}}
user_config=Path(os.environ['HOME'])/'.codex/config.toml'
if user_config.exists(): policy.update(tomllib.loads(user_config.read_text())['shell_environment_policy'])
for i,arg in enumerate(sys.argv):
    if arg=='-c':
        override=tomllib.loads(sys.argv[i+1]).get('shell_environment_policy',{})
        for key,value in override.items():
            if key=='set': policy['set'].update(value)
            else: policy[key]=value
core=['PATH','SHELL','TMPDIR','TEMP','TMP','HOME','LANG','LC_ALL','LC_CTYPE','LOGNAME','USER']
shell=dict(os.environ) if policy['inherit']=='all' else ({k:v for k,v in os.environ.items() if k.upper() in core} if policy['inherit']=='core' else {})
def matches(name,patterns): return any(fnmatch.fnmatchcase(name.upper(),p.upper()) for p in patterns)
if not policy['ignore_default_excludes']: shell={k:v for k,v in shell.items() if not matches(k,['*KEY*','*SECRET*','*TOKEN*'])}
shell={k:v for k,v in shell.items() if not matches(k,policy.get('exclude',[]))}
shell.update(policy['set'])
if policy.get('include_only'): shell={k:v for k,v in shell.items() if matches(k,policy['include_only'])}
# Booleans only: capture never writes credentials, even in a failing test.
path = Path(shell.get('AWS_SHARED_CREDENTIALS_FILE', '/dev/null'))
from configparser import ConfigParser
import hashlib
credentials = ConfigParser(interpolation=None)
credentials.read(path)
values = [credentials.get('codex-dev', k.lower(), fallback=None) for k in names]
def identity(values): return len(values), hashlib.sha256(json.dumps(values).encode()).digest()
aws_secrets = expected + doc_values + ['parent_key', 'parent_secret', 'parent_token']
def clean(value): return not any(secret in value for secret in aws_secrets)
r={'argv':[arg if clean(arg) and 'fake_ambient' not in arg else '<redacted>' for arg in sys.argv[1:]],
   'argv_clean':all(clean(arg) for arg in sys.argv[1:]),
   'aws_env_clean':all(clean(value) for value in [*os.environ.values(), *shell.values()]),
   'ambient_absent':all(k not in shell for k in ('EDINET_API_KEY', 'other_secret', 'Mixed_Token')),
   'file_mode':path.stat().st_mode & 0o7777 if path.is_file() else None,
   'credential_path':str(path),
   'shell_profile':shell.get('AWS_PROFILE'),
   'shell_keys_absent':all(k not in shell for k in names), 'shell_prod_absent':not any(v.startswith('prod_DUMMY_') for v in shell.values()), 'keys_match':identity(values)==identity(expected),
   'keys_absent':all(k not in os.environ for k in names),
   'env':{k:v for k,v in os.environ.items() if k.startswith('AWS_') and k not in names and clean(v)}}
r['docker']={k:os.environ.get(k) for k in ('DOCKER_CONFIG','DOCKER_HOST','DOCKER_CONTEXT','PATH')}
r.update(docs_match=identity(values)==identity(doc_values),
         docs_absent=all(k not in shell for k in doc_names))
# Only boolean observations persist; real CLI coverage is tested separately.
if os.environ.get('TEST_REAL_AWS'):
    import subprocess
    r['real_exports'] = {}
    docs = os.environ.get('TEST_DOCS_MODE') == 'ok'
    want = doc_values if docs else expected
    for form in ('env','flag'):
        for alias in ('codex-dev','codex-docs-ro','aws-updater-bc-dev','aws-updater-index-stg'):
            env = {k:v for k,v in shell.items() if k.startswith('AWS_')}
            env.update(PATH='/nonexistent', HOME='/nonexistent')
            cmd = [os.environ['TEST_REAL_AWS'], 'configure', 'export-credentials', '--format', 'process']
            env.pop('AWS_PROFILE', None)
            if form == 'env': env['AWS_PROFILE'] = alias
            else: cmd += ['--profile',alias]
            result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=10)
            try:
                data = json.loads(result.stdout)
                match = identity([data.get(k) for k in ('AccessKeyId','SecretAccessKey','SessionToken')]) == identity(want)
            except ValueError: match = False
            absent = alias == ('aws-updater-index-stg' if docs else 'codex-docs-ro')
            r['real_exports'][form+':'+alias] = result.returncode != 0 if absent else result.returncode==0 and match
p=Path(os.environ['TEST_CAPTURE'])
p.write_text(json.dumps(r))
Path(os.environ['TEST_DONE']).touch()
status = os.environ.get('TEST_CHILD_EXIT')
if status == '143':
    import time
    time.sleep(5)
if status: sys.exit(37)
''')
    def run(mode='ok', extra=None, *, config_text=None, config_at='home', reject=False, unreadable=False,
            declaration=None, rejected_calls=(), preflight_exit=None, child_exit=None):
        if declaration is not None:
            target = work / '.claude/codex-aws-account'
            target.parent.mkdir(exist_ok=True)
            if declaration == 'directory': target.mkdir()
            elif declaration == 'dangling': target.symlink_to(work / 'missing')
            elif isinstance(declaration, bytes): target.write_bytes(declaration)
            else: target.write_text(declaration)
        state = tmp_path / 'state'
        env = {'PATH': os.environ['PATH']}
        env.update(PATH=f'{fake}:{env["PATH"]}', HOME=str(tmp_path / 'home'),
                   CODEX_IMPL_TRANSPORT="exec", CODEX_SKILLS_FILTER='off', CODEX_WATCH_DIR=str(state), CODEX_SUMMARY='#0', CODEX_IMPL_ALLOW_MISSING_NODE_MODULES='1', CODEX_SOL_REASON='設計:試験', CODEX_MODEL_REASON='設計判断', CODEX_IMPL_MODEL='gpt-6.2-sol',
                   TEST_WORK=str(work), TEST_GITDIR=gitdir, TEST_COMMON=common, TEST_MODE=mode,
                   TEST_CAPTURE=str(tmp_path / 'capture'), TEST_CALLS=str(tmp_path / 'calls'),
                   TEST_DOCS_PROBE=str(tmp_path / 'docs-probe'),
                   TEST_MARKER=str(tmp_path / 'injected'), TEST_DONE=str(tmp_path / 'done'),
                   EDINET_API_KEY='fake_ambient', other_secret='fake_ambient', Mixed_Token='fake_ambient',
                   AWS_ACCESS_KEY_ID='parent_key', AWS_SECRET_ACCESS_KEY='parent_secret',
                   AWS_SESSION_TOKEN='parent_token', AWS_PROFILE='wrong-profile',
                   AWS_DEFAULT_PROFILE='prod', AWS_CONTAINER_CREDENTIALS_FULL_URI='http://unwanted',
                   AWS_ENDPOINT_URL_STS='http://unwanted')
        if os.environ.get('CODEX_MUTATION_TRACE'):
            env['CODEX_MUTATION_TRACE'] = os.environ['CODEX_MUTATION_TRACE']
        env.update(extra or {})
        if extra and extra.get('TEST_EXISTING_SET'):
            config_text = '[shell_environment_policy.set]\nAWS_ACCESS_KEY_ID="prod_DUMMY_key"\nAWS_SECRET_ACCESS_KEY="prod_DUMMY_secret"\nAWS_SESSION_TOKEN="prod_DUMMY_token"\nAWS_ENDPOINT_URL="prod_DUMMY_endpoint"\n'
        if config_text is not None or unreadable:
            locations = {'home': Path(env['HOME'])/'.codex/config.toml',
                         'work': work/'.codex/config.toml',
                         'ancestor': work.parent/'.codex/config.toml',
                         'codex_home': tmp_path/'custom/config.toml'}
            config = locations[config_at]
            if config_at == 'codex_home':
                env['CODEX_HOME'] = str(config.parent)
            config.parent.mkdir(parents=True, exist_ok=True)
            if unreadable:
                config.mkdir()  # EISDIR is deterministic even when tests run as root.
            else:
                config.write_text(config_text)
        bash_args = [] if reject else ['-x']
        if child_exit is not None:
            env['TEST_CHILD_EXIT'] = str(child_exit)
            bash_args += ['-c', '''
date() {
  if [[ "$TEST_CHILD_EXIT:$1" == '1:+%Y%m%d-%H%M%S' ]]; then
    mkdir "$CODEX_WATCH_DIR/0-impl-fixture-$$.log"
    echo fixture
  else command date "$@"; fi
}
source "$@"
if [[ "$TEST_CHILD_EXIT" == 143 ]]; then
  while [[ ! -f "$TEST_DONE" ]] && kill -0 "$CODEX_PID" 2>/dev/null; do sleep .02; done
  kill -TERM "$CODEX_PID"
fi
wait "$CODEX_PID"
''', 'wait-wrapper']
        result = subprocess.run(['bash', *bash_args, str(ROOT / 'bin/codex-impl'), str(work), str(prompt)],
                                env=env, capture_output=True, text=True, timeout=15)
        if preflight_exit is not None:
            assert result.returncode == preflight_exit
            assert not result.stdout and not (tmp_path / 'capture').exists()
            return result
        if reject:
            assert result.returncode != 0, 'unsafe or indeterminate config launched Codex'
            assert len(result.stderr.splitlines()) == 1
            assert '拒否:' in result.stderr
            assert not result.stdout
            assert not (tmp_path / 'capture').exists()
            assert not (tmp_path / 'done').exists()
            calls = tmp_path / 'calls'
            assert ([json.loads(line) for line in calls.read_text().splitlines()] if calls.exists() else []) == list(rejected_calls)
            assert not list(state.glob('*.state'))
            assert 'prod_DUMMY_' not in result.stderr
            assert not any(secret in result.stderr for secret in SECRETS)
            return result
        assert result.returncode == (child_exit or 0), 'unexpected launcher or wrapper exit'
        if child_exit == 1:
            assert not (tmp_path / 'capture').exists()
            return result
        deadline = time.monotonic() + (25 if env.get('TEST_REAL_AWS') else 8)
        while not (tmp_path / 'done').exists() and time.monotonic() < deadline:
            time.sleep(.02)
        assert (tmp_path / 'done').exists(), 'fake Codex did not finish'
        child = json.loads((tmp_path / 'capture').read_text())
        assert child['argv_clean'] and child['aws_env_clean']
        if declaration == 'docs-ro':
            assert (tmp_path / 'docs-probe').exists(), 'docs verification was not attempted'
            assert json.loads((tmp_path / 'docs-probe').read_text()), 'docs parent keys reached AWS probe'
        fields = dict(line.split('=',1) for line in next(state.glob('*.state')).read_text().splitlines())
        emitted = (result.stdout + result.stderr).encode() + b''.join(p.read_bytes() for p in state.rglob('*') if p.is_file())
        secrets = SECRETS + ['parent_key','parent_secret','parent_token', 'DOCS_FAKE_KEY', 'DOCS_FAKE_SECRET', 'DOCS_FAKE_TOKEN', 'admin_DUMMY_key', 'admin_DUMMY_secret', 'admin_DUMMY_token']
        assert not any(secret.encode() in emitted for secret in secrets), 'credential leaked to launcher output or state'
        assert not (tmp_path / 'injected').exists()
        calls_path = tmp_path / 'calls'
        calls = [json.loads(line) for line in calls_path.read_text().splitlines()] if calls_path.exists() else []
        return child, fields, calls
    run.common, run.gitdir, run.work = common, gitdir, work
    return run


def settings(child):
    argv = child['argv']
    values = {}
    for i, arg in enumerate(argv):
        if arg == '-c':
            # Each override is parsed with TOML, so quoted/spaced paths are checked semantically.
            values.update(tomllib.loads(argv[i+1]))
    return values


STG_PROFILE = 'aws-updater-index-stg'
STG_CALL = ['sts', 'get-caller-identity', '--profile', STG_PROFILE, '--output', 'json']


@pytest.mark.parametrize('profile', ['', ' ', 'aws-updater-index-prod', 'other', STG_PROFILE + ' ', STG_PROFILE + '\n',
                                     STG_PROFILE.upper(), STG_PROFILE.replace('-', '－')])
def test_stg_rejects_other_profiles(launch, profile):
    shell_options = launch.work.parent / 'bash-env'
    shell_options.write_text('shopt -s nocasematch\n')
    launch(extra={'CODEX_IMPL_AWS_PROFILE': profile, 'BASH_ENV': str(shell_options)}, reject=True)


@pytest.mark.parametrize('mode', ['wrong', 'expired', 'numeric', 'malformed', 'iam', 'embedded', 'arn-account', 'null', 'missing-arn'])
def test_stg_rejects_unverified_identity(launch, mode):
    launch(extra={'CODEX_IMPL_AWS_PROFILE': STG_PROFILE, 'TEST_STG_MODE': mode},
           reject=True, rejected_calls=[STG_CALL])


def test_stg_launches_with_verified_profile(launch):
    child, fields, calls = launch(extra={'CODEX_IMPL_AWS_PROFILE': STG_PROFILE},
                                 config_text='[shell_environment_policy.set]\nAWS_PROFILE="other"\n')
    assert calls == [STG_CALL]
    assert fields['aws'] == STG_PROFILE and fields['aws_expiration'] == ''
    assert child['keys_absent'] and child['shell_keys_absent']
    assert child['file_mode'] is None
    config = settings(child)
    assert config['shell_environment_policy']['set']['AWS_PROFILE'] == STG_PROFILE
    assert child['env'] == {
        'AWS_PROFILE': STG_PROFILE, 'AWS_CONFIG_FILE': str(launch.work.parent / 'home/.aws/config'),
        'AWS_SHARED_CREDENTIALS_FILE': '/dev/null', 'AWS_EC2_METADATA_DISABLED': 'true',
        'AWS_IGNORE_CONFIGURED_ENDPOINT_URLS': 'true',
    }
    assert config['permissions']['codex-impl-dev']['filesystem'] == {
        '~/.aws': 'deny', '~/.aws/config': 'read', '~/.aws/sso/cache': 'write',
        '~/.aws/cli/cache': 'write', launch.common: 'write', launch.gitdir: 'write',
    }


def test_positive_permissions_environment(launch):
    child, fields, calls = launch()
    assert child['keys_match']
    assert child['keys_absent'] and child['shell_keys_absent']
    assert child['ambient_absent']
    assert child['file_mode'] == 0o600
    assert child['docs_absent']
    assert fields['aws'] == 'dev-669126230735'
    assert fields['aws_expiration'] == '2099-01-02T03:04:05+00:00'
    assert calls == [['sts', 'assume-role', '--profile', 'aws-updater-index-stg', '--role-arn',
                      'arn:aws:iam::669126230735:role/codex-readonly-shared', '--role-session-name',
                      'codex-impl', '--duration-seconds', '3600', '--output', 'json'],
                     ['sts', 'get-caller-identity', '--output', 'json']]
    argv = child['argv']
    assert '-s' not in argv and '--sandbox' not in argv
    assert not any('sandbox_workspace_write' in a for a in argv)
    config = settings(child)
    assert config['default_permissions'] == 'codex-impl-dev'
    fs = next(tomllib.loads(a)['permissions']['codex-impl-dev']['filesystem'] for a in argv if a.startswith('permissions.codex-impl-dev.filesystem='))
    assert fs == {'~/.aws':'deny',launch.common:'write',launch.gitdir:'write'}
    assert 'permissions.codex-impl-dev.extends=":workspace"' in argv
    assert 'permissions.codex-impl-dev.network.enabled=true' in argv
    assert 'shell_environment_policy.inherit="all"' in argv
    assert 'shell_environment_policy.ignore_default_excludes=false' in argv
    assert 'shell_environment_policy.set.AWS_PROFILE="codex-dev"' in argv
    env = child['env']
    assert env['AWS_PROFILE'] == 'codex-dev'
    assert child['shell_profile'] == 'codex-dev'
    assert 'AWS_DEFAULT_PROFILE' not in env
    assert 'AWS_CONTAINER_CREDENTIALS_FULL_URI' not in env
    assert 'AWS_ENDPOINT_URL_STS' not in env
    assert 'AWS_SHARED_CREDENTIALS_FILE' not in env
    credentials = child['credential_path']
    assert Path(credentials).parent.resolve() == Path(launch.gitdir).resolve()
    overrides = [a for a in argv if a.startswith('shell_environment_policy.set.AWS_SHARED_CREDENTIALS_FILE=')]
    assert overrides
    assert tomllib.loads(overrides[0])['shell_environment_policy']['set']['AWS_SHARED_CREDENTIALS_FILE'] == credentials
    deadline = time.monotonic() + 5
    while Path(credentials).exists() and time.monotonic() < deadline:
        time.sleep(.02)
    assert not Path(credentials).exists()
    from configparser import ConfigParser
    config = ConfigParser(interpolation=None)
    config.read(env['AWS_CONFIG_FILE'])
    assert set(config.sections()) == {'profile codex-dev', 'profile aws-updater-index-stg',
                                      'profile aws-updater-bc-dev'}
    assert all(config[section]['region'] == 'ap-northeast-1' for section in config.sections())
    assert all('credential_process' not in config[section] for section in config.sections())
    assert env['AWS_REGION'] == 'ap-northeast-1'
    assert env['AWS_EC2_METADATA_DISABLED'] == 'true'
    assert argv[argv.index('-m')+1] == 'gpt-6.2-sol'
    assert fields['mode'] == 'workspace-write'


def test_credentials_removed_on_invalid_skills_filter(launch, tmp_path):
    result = launch(extra={'CODEX_SKILLS_FILTER': 'invalid'}, preflight_exit=2)
    assert 'CODEX_SKILLS_FILTER:' in result.stderr
    assert 'get-caller-identity' in (tmp_path / 'calls').read_text()
    assert not list(tmp_path.rglob('.codex-aws-*'))


def test_credentials_removed_on_docker_config_failure(launch, tmp_path):
    (tmp_path / 'sitecustomize.py').write_text('''
import os
from pathlib import Path
import tempfile
def fail(**kwargs):
    assert len(list(Path(os.environ['TEST_GITDIR']).iterdir())) == 1
    raise OSError('fixture: Docker config creation failed')
tempfile.mkdtemp = fail
''')
    result = launch(extra={'PYTHONPATH': str(tmp_path), 'DOCKER_HOST': 'unix:///fixture'}, preflight_exit=1)
    assert 'OSError: fixture: Docker config creation failed' in result.stderr
    assert not list(tmp_path.rglob('.codex-aws-*'))


@pytest.mark.parametrize('status', [37, 143])
def test_credentials_removed_after_child_stops(launch, status):
    child, _, _ = launch(child_exit=status)
    assert child['keys_match']
    assert not Path(child['credential_path']).exists()


def test_credentials_removed_if_log_cannot_open(launch, tmp_path):
    result = launch(child_exit=1)
    assert '.log: Is a directory' in result.stderr
    assert not list(tmp_path.rglob('.codex-aws-*'))


@pytest.mark.parametrize('extra', [{}, {'CODEX_IMPL_AWS_PROFILE': STG_PROFILE}])
def test_no_credentials_outside_git(launch, tmp_path, extra):
    child, fields, calls = launch(extra=extra | {'TEST_GITDIR': '', 'CODEX_IMPL_ALLOW_MAIN': '1'})
    assert fields['aws'] == 'none' and child['credential_path'] == '/dev/null'
    assert child['keys_absent'] and child['shell_keys_absent'] and not calls
    assert not list(tmp_path.rglob('.codex-aws-*'))


@pytest.mark.parametrize('mode', ['wrong','admin','other-role','prefix','arn-account','sts-fail','export-fail','expired','missing','bad-time','malformed'])
def test_failure_has_no_credentials(launch, mode):
    child, fields, calls = launch(mode)
    assert child['keys_absent']
    assert child['file_mode'] is None
    assert fields['aws'] == 'none' and fields['aws_expiration'] == ''
    assert child['env']['AWS_PROFILE'] == 'codex-dev'
    assert 'AWS_DEFAULT_PROFILE' not in child['env']
    assert len(calls) == (2 if mode in ('wrong','admin','other-role','prefix','arn-account','sts-fail') else 1)


def test_export_is_data_not_shell(launch):
    child, fields, _ = launch('injection')
    assert child['keys_match']
    assert fields['aws'] == 'dev-669126230735'


def test_rotated_profile_is_not_trusted(launch):
    # A profile that previously identified dev now exports a different-account
    # credential snapshot. Only the exported snapshot's STS result can authorize it.
    child, fields, calls = launch('rotated')
    assert child['keys_absent']
    assert fields['aws'] == 'none' and fields['aws_expiration'] == ''
    assert [call[0] for call in calls] == ['sts', 'sts']


@pytest.mark.parametrize('mode', ['ok','wrong'])
def test_existing_set_cannot_reinject_prod(launch, mode):
    launch(mode, {'TEST_EXISTING_SET':'1'}, reject=True)


@pytest.mark.parametrize('config_at,config_text', [
    ('home', '[shell_environment_policy.set]\nAWS_ACCESS_KEY_ID="prod_DUMMY_key"'),
    ('home', '[profiles.x.shell_environment_policy.set]\nAWS_SESSION_TOKEN="prod_DUMMY_token"'),
    ('home', '[broken TOML prod_DUMMY_value'),
    ('work', '[shell_environment_policy.set]\nAWS_SECRET_ACCESS_KEY="prod_DUMMY_secret"'),
    ('codex_home', '[shell_environment_policy.set]\nAWS_ENDPOINT_URL="prod_DUMMY_endpoint"'),
    ('ancestor', '[profiles.unselected.shell_environment_policy.set]\nAWS_NEW_UNKNOWN_KEY="prod_DUMMY_unknown"'),
    ('home', '[shell_environment_policy.set]\nAWS_NEW_UNKNOWN_KEY="prod_DUMMY_unknown"'),
    ('home', '[shell_environment_policy]\nset="prod_DUMMY_invalid"'),
])
def test_config_rejected_before_launch(launch, config_at, config_text):
    launch(config_text=config_text, config_at=config_at, reject=True)


def test_unreadable_config_rejected(launch):
    result = launch(unreadable=True, reject=True)
    assert '判定不能' in result.stderr


def test_safe_set_launches(launch):
    child, fields, _ = launch(config_text='[shell_environment_policy.set]\nAWS_PROFILE="other-profile"\nLANG="C"')
    assert fields['aws'] == 'dev-669126230735'
    assert child['keys_match']
    assert 'shell_environment_policy.set.AWS_PROFILE="codex-dev"' in child['argv']


@pytest.mark.parametrize('docs', ['ok', 'quoted'])
def test_docs_verified_credentials_and_aliases(launch, docs):
    child, fields, calls = launch(extra={'TEST_DOCS_MODE': docs}, declaration='docs-ro')
    assert not child['keys_match'] and child['docs_match'] and child['docs_absent']
    assert fields['aws'] == 'docs-ro-670352692792'
    assert fields['aws_expiration'] == '2099-01-02T03:04:05+00:00'
    assert len(calls) == 2  # No dev export is even attempted.
    assert calls[0][1] == 'assume-role'
    assert calls[1] == ['sts', 'get-caller-identity', '--output', 'json']


@pytest.mark.parametrize('docs', ['assume-fail', '669126230735', '682251233834',
                                 'admin', 'prefix', 'partition', 'arn-account',
                                 'expired', 'missing', 'sts-fail'])
def test_docs_failure_never_falls_back(launch, docs):
    child, fields, calls = launch(extra={'TEST_DOCS_MODE': docs,
        'CODEX_AWS_DOCS_ACCESS_KEY_ID': 'admin_DUMMY_key',
        'CODEX_AWS_DOCS_SECRET_ACCESS_KEY': 'admin_DUMMY_secret',
        'CODEX_AWS_DOCS_SESSION_TOKEN': 'admin_DUMMY_token'}, declaration='docs-ro')
    assert child['keys_absent'] and child['docs_absent']
    assert fields['aws'] == 'none' and fields['aws_expiration'] == ''
    assert all(call[0] == 'sts' for call in calls)


@pytest.mark.parametrize('declaration', ['', 'dev', 'docs-ro\ndev', 'directory', 'dangling', b'\xff', b'docs-ro\xff'])
def test_invalid_declaration_rejected(launch, declaration):
    launch(declaration=declaration, reject=True)


@pytest.mark.parametrize('parent_exists', [False, True])
def test_absent_declaration_uses_dev(launch, parent_exists):
    if parent_exists:
        (launch.work / '.claude').mkdir()
    child, fields, calls = launch()
    assert child['keys_match'] and child['docs_absent']
    assert fields['aws'] == 'dev-669126230735'
    assert len(calls) == 2


def test_unsearchable_declaration_parent_rejected(launch):
    assert os.geteuid() != 0, 'permission test requires non-root'
    parent = launch.work / '.claude'
    parent.mkdir()
    target = parent / 'codex-aws-account'
    target.write_text('docs-ro')
    parent.chmod(0o000)
    try:
        with pytest.raises(PermissionError):
            target.lstat()
        result = launch(reject=True)
        assert 'AWS 名義' in result.stderr
    finally:
        parent.chmod(0o700)


def test_nondirectory_declaration_parent_rejected(launch):
    (launch.work / '.claude').write_text('docs-ro')
    result = launch(reject=True)
    assert 'AWS 名義' in result.stderr


def test_symlink_cycle_declaration_rejected(launch):
    # Cycle in an ancestor defeats both -e and -L on the declaration path.
    (launch.work / '.claude').symlink_to('.claude')
    result = launch(reject=True)
    assert 'AWS 名義' in result.stderr


def test_nul_declaration_rejected(launch):
    launch(declaration=b'docs-ro\x00', reject=True)


@pytest.mark.parametrize('scope', ['', 'profiles.unselected.'])
@pytest.mark.parametrize('key', ['ACCESS_KEY_ID', 'SECRET_ACCESS_KEY', 'SESSION_TOKEN', 'UNKNOWN'])
def test_docs_config_reinjection_rejected(launch, scope, key):
    launch(config_text=f'[{scope}shell_environment_policy.set]\nCODEX_AWS_DOCS_{key}="admin_DUMMY_key"', reject=True)


def test_docs_independent_of_dev_failure(launch):
    child, fields, _ = launch('export-fail', {'TEST_DOCS_MODE': 'ok'}, declaration='docs-ro')
    assert not child['keys_match'] and child['docs_match']
    assert fields['aws'] == 'docs-ro-670352692792'


@pytest.mark.parametrize('declaration', [None, 'docs-ro'])
def test_real_export_credentials(launch, declaration):
    assert REAL_AWS, 'real AWS CLI required'
    extra = {'TEST_REAL_AWS':REAL_AWS}
    if declaration:
        extra['TEST_DOCS_MODE'] = 'ok'
    child, _, _ = launch(extra=extra, declaration=declaration)
    assert child['keys_absent'] and child['shell_keys_absent']
    assert all(child['real_exports'].values()), child['real_exports']


def test_docker_helper(tmp_path):
    helper = ROOT / 'lib/docker-credential/docker-credential-codexecr'
    fake = tmp_path / 'aws'
    executable(fake, '''import os,sys
from pathlib import Path
Path(os.environ['CALL']).write_text(' '.join(sys.argv[1:]))
if os.environ.get('FAIL'):
    print('fake-password'); print('fake-password', file=sys.stderr); sys.exit(1)
if os.environ.get('EMPTY'): sys.exit(0)
print('fake-password')
''')
    env = {'PATH': str(tmp_path) + os.pathsep + os.environ['PATH'], 'CALL': str(tmp_path/'call')}
    registry = '669126230735.dkr.ecr.ap-northeast-1.amazonaws.com'
    def run(op, value='', **extra):
        return subprocess.run([str(helper), op], input=value, text=True, capture_output=True, env=env | extra)
    for value in (registry, registry+'\n'):
        result = run('get', value)
        assert result.returncode == 0
        assert json.loads(result.stdout) == {'ServerURL': registry, 'Username': 'AWS', 'Secret': 'fake-password'}
        assert (tmp_path/'call').read_text() == 'ecr get-login-password --region ap-northeast-1'
    (tmp_path/'call').unlink()
    for value in [registry.replace('669126230735','682251233834'), registry.replace('ap-northeast-1','us-east-1'),
                  'x'+registry, registry+'.evil', 'https://'+registry, registry+'/path', registry+':443',
                  registry.upper(), registry+'.', registry+'\nsecond', registry+'\n\n', registry+'\x00',
                  'public.ecr.aws']:
        result = run('get', value+'\n')
        assert result.returncode != 0 and 'fake-password' not in result.stdout
        assert result.stdout == 'credentials not found in native keychain\n'
        assert not (tmp_path/'call').exists()
    for op in ('store','erase'):
        result = run(op, 'fake-password\n')
        assert result.returncode == 0 and result.stdout == '' and result.stderr == ''
        assert not (tmp_path/'call').exists()
    assert json.loads(run('list').stdout) == {}
    for extra in ({'FAIL': '1'}, {'EMPTY': '1'}):
        result = run('get', registry+'\n', **extra)
        assert result.returncode != 0
        assert 'fake-password' not in result.stdout + result.stderr
        assert result.stdout == '' and result.stderr == 'credentials unavailable\n'


@pytest.mark.parametrize('case', ['current', 'named', 'host', 'failure', 'tcp', 'host-tcp', 'host-ssh'])
def test_docker_environment(launch, tmp_path, case):
    original = tmp_path/'original'
    (original/'contexts').mkdir(parents=True)
    (original/'config.json').write_text(json.dumps({'currentContext':'named'}))
    (original/'contexts/named').write_text('tcp://fictional:2375' if case == 'tcp' else 'unix:///fictional/docker.sock')
    extra = {'DOCKER_CONFIG':str(original)}
    if case == 'named': extra['DOCKER_CONTEXT'] = 'named'
    if case == 'host': extra['DOCKER_HOST'] = 'unix:///other/docker.sock'
    if case == 'host-tcp': extra['DOCKER_HOST'] = 'tcp://fictional:2375'
    if case == 'host-ssh': extra['DOCKER_HOST'] = 'ssh://fictional'
    if case == 'failure': extra['TEST_DOCKER_FAIL'] = '1'
    parent_env = {'PATH': os.environ['PATH'], **extra}
    parent = subprocess.run([str(tmp_path/'bin/docker'), 'context', 'inspect'],
                            env=parent_env, capture_output=True, text=True)
    child, _, _ = launch(extra=extra)
    env = child['docker']
    path_overrides = [a for a in child['argv'] if a.startswith('shell_environment_policy.set.PATH=')]
    if case in ('tcp', 'host-tcp', 'host-ssh'):
        assert path_overrides == []
        assert env['DOCKER_CONFIG'] == str(original)
        assert env['DOCKER_HOST'] == extra.get('DOCKER_HOST')
        assert str(ROOT/'lib/docker-credential') not in env['PATH'].split(os.pathsep)
        return
    config = Path(env['DOCKER_CONFIG'])
    assert config != original and config.stat().st_mode & 0o777 == 0o700
    text = (config/'config.json').read_text()
    assert json.loads(text) == {'auths': {}, 'credsStore':'codexecr',
                                'cliPluginsExtraDirs':[str(tmp_path/'home/.docker/cli-plugins')]}
    assert all(secret not in text for secret in SECRETS)
    assert env['PATH'].split(os.pathsep)[0] == str(ROOT/'lib/docker-credential')
    assert len(path_overrides) == 1
    assert tomllib.loads(path_overrides[0])['shell_environment_policy']['set']['PATH'] == env['PATH']
    if case == 'failure': assert env['DOCKER_HOST'] is None
    else:
        assert parent.returncode == 0
        expected = parent.stdout.strip()
        assert env['DOCKER_HOST'] == expected
        resolved = subprocess.check_output([str(tmp_path/'bin/docker'), 'context', 'inspect'],
                                           env={k:v for k,v in env.items() if v is not None}, text=True).strip()
        assert resolved == expected
        if case != 'host': assert env['DOCKER_CONTEXT'] is None


@pytest.mark.parametrize('mode,declaration,extra', [('wrong',None,{}), ('export-fail',None,{}), ('ok','docs-ro',{'TEST_DOCS_MODE':'ok'})])
def test_docker_disabled(launch, tmp_path, mode, declaration, extra):
    original = str(tmp_path/'original')
    child, _, _ = launch(mode=mode, declaration=declaration, extra=extra | {'DOCKER_CONFIG':original})
    assert child['docker']['DOCKER_CONFIG'] == original
    assert str(ROOT/'lib/docker-credential') not in child['docker']['PATH'].split(os.pathsep)
    assert not any(a.startswith('shell_environment_policy.set.PATH=') for a in child['argv'])


def test_docker_path_toml_quoting(launch, tmp_path):
    original_path = str(tmp_path/'bin') + os.pathsep + os.environ['PATH'] + ':space "quote" \\backslash 😀\x7f'
    child, _, _ = launch(extra={'PATH': original_path})
    override = next(a for a in child['argv'] if a.startswith('shell_environment_policy.set.PATH='))
    assert tomllib.loads(override)['shell_environment_policy']['set']['PATH'] == str(ROOT/'lib/docker-credential') + os.pathsep + original_path


def test_docker_absent(tmp_path, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location('docker_prepare', ROOT/'lib/codex_impl_aws.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.delenv('DOCKER_HOST', raising=False)
    monkeypatch.setattr(module.subprocess, 'run', lambda *args, **kwargs: (_ for _ in ()).throw(FileNotFoundError()))
    monkeypatch.setattr(module.tempfile, 'tempdir', str(tmp_path))
    assert 'DOCKER_HOST' not in module.prepare_docker()
