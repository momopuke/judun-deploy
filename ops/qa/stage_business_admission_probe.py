#!/usr/bin/env python3
"""Verify existing native QA authorization on the held staging snapshot only."""

from contextlib import ExitStack, redirect_stdout
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import stat


TOOLS = Path('/opt/judun-stage-qa-auto')
AUTO_SHA = '452ed674c51edf848c7bd4b90c2a5e0be318baa115487cdac4f4804728aeb108'
NATIVE_SHA = 'd9c28d573ca822129c6aa053912f85543d62616575a2ff87244eb55398814568'
ARTIFACT = 'JUDUN-1.2.200-PROVIDER-PRICE-RECOVERY-V5-20261130'
TREE = 'ac4e877b7306c146227b0a53477714d201bb09c60d4fb29ddcaedd40c494eff7'
ORIGIN = 'https://judun-test.tony870490.chatgpt.site'
# The original route rejects an invalid tier after authentication and before opening the DB.
PATH = '/unlock/staging-admission-probe/00000000-0000-0000-0000-000000000000'


class Hold(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise Hold(reason)


def pinned_program(read, path, expected_sha):
    program = read(path)
    require(hashlib.sha256(program).hexdigest() == expected_sha, 'INSTALLED_TOOL_PIN_MISMATCH')
    namespace = {'__name__': 'judun_admission_probe', '__file__': str(path)}
    exec(compile(program, str(path), 'exec'), namespace)
    return namespace


def probe_access(session, code, connect=http.client.HTTPConnection):
    cases = (
        ('ANONYMOUS_REJECTED', None, code, ORIGIN, 401, '請先在測試站上方輸入測試碼。'),
        ('MISSING_TEST_CODE_REJECTED', session, None, ORIGIN, 403, '付費測試碼錯誤'),
        ('WRONG_TEST_CODE_REJECTED', session, 'definitely-not-a-valid-admission-code', ORIGIN, 403, '付費測試碼錯誤'),
        ('CROSS_ORIGIN_REJECTED', session, code, 'https://example.invalid', 403, '請從測試站操作。'),
        ('AUTHORIZED_TEST_GATE_REACHED', session, code, ORIGIN, 400, '無效的方案'),
    )
    for name, cookie, test_code, origin, status, detail in cases:
        headers = {'Host': ORIGIN.split('://', 1)[1], 'Origin': origin, 'Cache-Control': 'no-cache'}
        if cookie:
            headers['Cookie'] = f'judun_staging_access={cookie}'
        if test_code:
            headers['X-Test-Payment-Code'] = test_code
        connection = connect('127.0.0.1', 8011, timeout=8)
        try:
            connection.request('POST', PATH, headers=headers)
            response = connection.getresponse()
            raw = response.read(4097)
            require(response.status == status and len(raw) <= 4096, name)
            require(json.loads(raw) == {'detail': detail}, name)
        finally:
            connection.close()
    return [name for name, *_ in cases]


def host_probe():
    require(os.geteuid() == 0, 'EXISTING_ROOT_REQUIRED')
    directory = TOOLS.lstat()
    require(stat.S_ISDIR(directory.st_mode) and directory.st_uid == 0 and not directory.st_mode & 0o077,
            'TOOLS_DIRECTORY_UNSAFE')

    def secure_root_read(path):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
                    and not info.st_mode & 0o077 and 0 < info.st_size <= 256000, 'INSTALLED_TOOL_UNSAFE')
            return stream.read(256001)

    auto = pinned_program(secure_root_read, TOOLS / 'auto.py', AUTO_SHA)
    native = pinned_program(auto['secure_read'], TOOLS / 'native_qa.py', NATIVE_SHA)
    require((native['HOST'], native['PORT'], native['ORIGIN']) == ('127.0.0.1', 8011, ORIGIN), 'ORIGIN_MISMATCH')

    with ExitStack() as locks:
        auto['existing_lock'](locks, auto['PULL'] / '.lock')
        auto['existing_lock'](locks, auto['STAGE'] / '.lock')
        selection = auto['snapshot'](auto['STAGE'])
        require(selection[:2] == (ARTIFACT, TREE), 'STAGE_SELECTION_CHANGED')
        with redirect_stdout(io.StringIO()):
            env, _, session = native['read_env']()
        configured_codes = [env.get('TEST_PAYMENT_CODE', ''), env.get('JUDUN_QA_TEST_CODE', '')]
        code_file = auto['RECEIPTS'] / 'test-code'
        if os.path.lexists(code_file):
            configured_codes.append(auto['secure_read'](code_file, 4096).decode().strip())
        code = next((value for value in configured_codes if value and
                     hashlib.sha256(value.encode()).hexdigest() == native['CODE_PIN']), None)
        require(code is not None, 'EXISTING_NONINTERACTIVE_CODE_UNAVAILABLE')
        expected = dict(version='1.2.200', artifact_id=ARTIFACT, build_instance_id=ARTIFACT.removeprefix('JUDUN-'),
                        source_tree_sha256=TREE, count=98)
        client = native['Client'](session, code, expected)
        build, _ = client.j('/health/build', anon=True)
        require(build.get('payment_mode') == 'test_unlock' and build.get('status') == 'ok'
                and build.get('manifest_status') == 'ok'
                and all(build.get(key) == expected[key] for key in expected if key != 'count'), 'STAGE_IDENTITY_CHANGED')
        results = probe_access(session, code)
        require(auto['snapshot'](auto['STAGE']) == selection, 'STAGE_SELECTION_CHANGED')
        return results


if __name__ == '__main__':
    try:
        checks = host_probe()
    except Exception as error:
        # Never print third-party exception details because the native tester handles secrets.
        reason = str(error) if type(error) is Hold else type(error).__name__
        print(json.dumps({'status': 'STAGING_BUSINESS_ADMISSION_HOLD', 'reason': reason}))
        raise SystemExit(2) from None
    print(json.dumps({'status': 'STAGING_BUSINESS_ADMISSION_PROBE_PASS', 'version': '1.2.200',
                      'source_tree_sha256': TREE, 'checks': checks, 'release_approval': False}))
