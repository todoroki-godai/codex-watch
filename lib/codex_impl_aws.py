"""Emit shell-quoted environment updates in memory only; never log AWS output."""
import atexit
import datetime as dt
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import tomllib


def check_codex_config(workdir):
    """Reject AWS set overrides before launch; never include config values in errors."""
    paths = [Path.home() / '.codex/config.toml']
    if os.environ.get('CODEX_HOME'):
        paths.append(Path(os.environ['CODEX_HOME']) / 'config.toml')
    # Codex can load project config from ancestors as well as the working directory.
    work = Path(workdir).resolve()
    paths.extend(parent / '.codex/config.toml' for parent in (work, *work.parents))
    for path in dict.fromkeys(paths):
        try:
            try:
                with path.open('rb') as stream:
                    data = tomllib.load(stream)
            except FileNotFoundError:
                if path.is_symlink():
                    raise ValueError('dangling config') from None
                continue  # An absent optional config is normal.
            profiles = data.get('profiles', {})
            if not isinstance(profiles, dict):
                raise ValueError('invalid profiles')
            for scope in (data, *profiles.values()):
                if not isinstance(scope, dict):
                    raise ValueError('invalid profile')
                policy = scope.get('shell_environment_policy', {})
                if not isinstance(policy, dict):
                    raise ValueError('invalid policy')
                overrides = policy.get('set', {})
                if not isinstance(overrides, dict):
                    raise ValueError('invalid set')
                if any((key.startswith('AWS_') and key != 'AWS_PROFILE') or
                       key.startswith('CODEX_AWS_DOCS_') for key in overrides):
                    sys.exit('拒否: Codex 設定の set に AWS_PROFILE 以外の AWS_ または CODEX_AWS_DOCS_ キーがあります')
        except (OSError, ValueError):
            sys.exit('拒否: Codex 設定を読み取り・解析できず判定不能です')


def write_credentials(directory, credentials, docs):
    profiles = ('codex-dev', 'aws-updater-bc-dev',
                'codex-docs-ro' if docs else 'aws-updater-index-stg')
    entries = ''.join(f'{name.lower()} = {value}\n' for name, value in credentials.items())
    with tempfile.NamedTemporaryFile(mode='w', encoding='ascii', dir=directory,
                                     prefix='.codex-aws-', delete=False) as stream:
        try:
            os.fchmod(stream.fileno(), 0o600)
            for profile in profiles:
                stream.write(f'[{profile}]\n{entries}\n')
            stream.flush()
        except OSError:
            Path(stream.name).unlink(missing_ok=True)
            raise
        return stream.name


def prepare(config, directory, docs=False):
    updates = {
        'AWS_CONFIG_FILE': config, 'AWS_SHARED_CREDENTIALS_FILE': '/dev/null',
        'AWS_REGION': 'ap-northeast-1', 'AWS_DEFAULT_REGION': 'ap-northeast-1',
        'AWS_PROFILE': 'codex-dev', 'AWS_EC2_METADATA_DISABLED': 'true',
        'CODEX_IMPL_AWS_STATE': 'none', 'CODEX_IMPL_AWS_EXPIRATION': '',
    }
    if not directory:
        return updates
    try:
        # Disallow inherited endpoint redirection for the account check/export.
        probe_env = {k: v for k, v in os.environ.items()
                     if not k.startswith('AWS_ENDPOINT_URL')}
        probe_env['AWS_IGNORE_CONFIGURED_ENDPOINT_URLS'] = 'true'
        command = (['aws', 'sts', 'assume-role', '--profile', 'aws-updater-bc-dev',
                    '--role-arn', 'arn:aws:iam::670352692792:role/codex-readonly',
                    '--role-session-name', 'codex-impl', '--duration-seconds', '3600',
                    '--output', 'json'] if docs else
                   ['aws', 'sts', 'assume-role', '--profile', 'aws-updater-index-stg',
                    '--role-arn', 'arn:aws:iam::669126230735:role/codex-readonly-shared',
                    '--role-session-name', 'codex-impl', '--duration-seconds', '3600',
                    '--output', 'json'])
        data = json.loads(subprocess.run(
            command, env=probe_env,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, check=True).stdout)
        data = data['Credentials']
        keys = {'AWS_ACCESS_KEY_ID': 'AccessKeyId',
                'AWS_SECRET_ACCESS_KEY': 'SecretAccessKey', 'AWS_SESSION_TOKEN': 'SessionToken'}
        credentials = {name: data[field] for name, field in keys.items()}
        if not all(isinstance(v, str) and v and all(33 <= ord(c) <= 126 for c in v)
                   for v in credentials.values()):
            raise ValueError('invalid credentials')
        expiration = dt.datetime.fromisoformat(data['Expiration'].replace('Z', '+00:00'))
        if expiration.tzinfo is None or expiration <= dt.datetime.now(dt.timezone.utc):
            raise ValueError('invalid expiration')
        # Freeze one export. STS must authenticate precisely these credentials;
        # no profile, parent AWS variable, endpoint, or on-disk credential source.
        identity_env = {k: v for k, v in os.environ.items() if not k.startswith('AWS_')}
        identity_env.update(AWS_CONFIG_FILE=config, AWS_SHARED_CREDENTIALS_FILE='/dev/null',
                            AWS_EC2_METADATA_DISABLED='true', AWS_REGION='ap-northeast-1')
        identity_env.update(credentials)
        identity_env['AWS_IGNORE_CONFIGURED_ENDPOINT_URLS'] = 'true'
        account = subprocess.run(
            ['aws', 'sts', 'get-caller-identity', '--output', 'json'],
            env=identity_env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=30, check=True).stdout
        identity = json.loads(account)
        verified = (identity['Account'] == '670352692792' and
                    identity['Arn'].startswith('arn:aws:sts::670352692792:assumed-role/codex-readonly/')
                    if docs else identity['Account'] == '669126230735' and
                    identity['Arn'].startswith('arn:aws:sts::669126230735:assumed-role/codex-readonly-shared/'))
        if verified:
            # STS may take time; do not publish credentials that expired during it.
            if expiration <= dt.datetime.now(dt.timezone.utc):
                raise ValueError('invalid expiration')
            updates['AWS_SHARED_CREDENTIALS_FILE'] = write_credentials(directory, credentials, docs)
            state = 'CODEX_IMPL_AWS'
            updates[state + '_STATE'] = 'docs-ro-670352692792' if docs else 'dev-669126230735'
            updates[state + '_EXPIRATION'] = expiration.isoformat()
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        pass  # No raw exception/output: either can contain credentials.
    return updates


def prepare_stg():
    """Verify the real SSO profile without inherited AWS credentials or endpoints."""
    profile = 'aws-updater-index-stg'
    settings = {
        'AWS_CONFIG_FILE': str(Path.home() / '.aws/config'),
        'AWS_SHARED_CREDENTIALS_FILE': '/dev/null',
        'AWS_EC2_METADATA_DISABLED': 'true',
        'AWS_IGNORE_CONFIGURED_ENDPOINT_URLS': 'true',
    }
    probe_env = {k: v for k, v in os.environ.items() if not k.startswith('AWS_')}
    try:
        result = subprocess.run(
            ['aws', 'sts', 'get-caller-identity', '--profile', profile, '--output', 'json'],
            env=probe_env | settings, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=30, check=True)
        identity = json.loads(result.stdout)
        if (identity['Account'] != '669126230735' or not identity['Arn'].startswith(
                'arn:aws:sts::669126230735:assumed-role/AWSReservedSSO_')):
            raise ValueError('unexpected AWS identity')
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        sys.exit('拒否: stg の AWS 口座を確認できません。SSO ログインとプロファイルを確認してください')
    return settings | {
        'AWS_PROFILE': profile, 'CODEX_IMPL_AWS_STATE': profile, 'CODEX_IMPL_AWS_EXPIRATION': '',
    }


def prepare_docker():
    """Preserve the caller's Docker endpoint before switching configuration."""
    updates = {}
    if 'DOCKER_HOST' in os.environ and not os.environ['DOCKER_HOST'].startswith('unix://'):
        return {}
    if 'DOCKER_HOST' not in os.environ:
        try:
            host = subprocess.run(
                ['docker', 'context', 'inspect', '--format', '{{.Endpoints.docker.Host}}'],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                timeout=5, check=True).stdout.strip()
            if host:
                if not host.startswith('unix://'):
                    return {}
                updates['DOCKER_HOST'] = host
        except (OSError, subprocess.SubprocessError):
            pass
    directory = Path(tempfile.mkdtemp(prefix='codex-docker-'))
    (directory / 'config.json').write_text(json.dumps({
        'auths': {}, 'credsStore': 'codexecr',
        'cliPluginsExtraDirs': [str(Path.home() / '.docker/cli-plugins')],
    }))
    updates['DOCKER_CONFIG'] = str(directory)
    updates['PATH'] = str(Path(__file__).resolve().parent / 'docker-credential') + os.pathsep + os.environ.get('PATH', '')
    return updates


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--check-config':
        check_codex_config(sys.argv[2])
        sys.exit(0)
    docs = sys.argv[1] == 'docs-ro'
    config = str(Path(__file__).resolve().parents[1] /
                 ('templates/codex-docs-ro.aws-config' if docs else 'templates/codex-dev.aws-config'))
    inherited_names = list(os.environ)
    for name in inherited_names:
        if name.startswith('CODEX_AWS_DOCS_'):
            del os.environ[name]
    updates = prepare_stg() if sys.argv[1:] == ['--stg'] else prepare(config, sys.argv[2], docs=docs)
    credentials_file = updates['AWS_SHARED_CREDENTIALS_FILE']
    cleanup = Path(credentials_file).unlink if credentials_file != '/dev/null' else None
    if cleanup is not None:
        atexit.register(cleanup, missing_ok=True)
    if updates['CODEX_IMPL_AWS_STATE'] == 'dev-669126230735':
        docker_updates = prepare_docker()
        if 'DOCKER_HOST' in docker_updates:
            print('unset DOCKER_CONTEXT')
        updates.update(docker_updates)
    # The only eval input is generated statements with shlex-quoted values.
    for name in inherited_names:
        if name.startswith(('AWS_', 'CODEX_AWS_DOCS_')) and name.isidentifier() and name.isascii():
            print('unset ' + name)
    for name, value in updates.items():
        print('export ' + name + '=' + shlex.quote(value))
    sys.stdout.flush()
    if cleanup is not None:
        atexit.unregister(cleanup)  # The launcher now owns the credential file.
