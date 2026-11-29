#!/usr/bin/env python3
"""Repair delivery of an already completed native QA; never run business QA."""
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
from contextlib import ExitStack

AUTO = Path('/opt/judun-stage-qa-auto/auto.py')
AUTO_PIN = '452ed674c51edf848c7bd4b90c2a5e0be318baa115487cdac4f4804728aeb108'
SUMMARY = Path('/srv/judun-stage-health-oidc/qa_receipt_summary.py')
SUMMARY_PIN = 'b2443e0590b028e0efef9f8494e146bbf6d3f697507fc7c254f57efc22c866e7'


def need(ok, code):
    if not ok:
        raise ValueError(code)


def safe_dir(path, private):
    s = path.lstat()
    need(path.resolve() == path and stat.S_ISDIR(s.st_mode) and s.st_uid == 0
         and not s.st_mode & (0o077 if private else 0o022), 'UNSAFE_DIR')


def pinned(path, pin, private):
    safe_dir(path.parent, private)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        s = os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and s.st_nlink == 1
             and not s.st_mode & (0o077 if private else 0o022), 'UNSAFE_TOOL')
        raw = f.read(256001)
    need(0 < len(raw) <= 256000 and hashlib.sha256(raw).hexdigest() == pin, 'TOOL_PIN')
    # Execute exactly the bytes that were verified, not a second path read.
    ns = {'__name__': 'judun_pinned_receipt_recovery', '__file__': str(path)}
    exec(compile(raw, str(path), 'exec'), ns)
    return ns


def condition(a, s):
    stage, pull, state, receipts = (a[k] for k in ('STAGE', 'PULL', 'STATE', 'RECEIPTS'))
    export = s['EXPORT']
    for path, private in ((stage, False), (pull, True), (state, True),
                          (receipts, True), (export.parent, False)):
        safe_dir(path, private)
    with ExitStack() as locks:
        try:
            a['existing_lock'](locks, pull / '.lock')
            a['existing_lock'](locks, stage / '.lock')
        except BlockingIOError:
            return 1, 'RECEIPT_RECOVERY_BUSY_NEXT_PULL'
        if os.path.lexists(stage / '.switch-pending.json'):
            return 1, 'SWITCH_PENDING_NO_QA_OR_EXPORT'
        artifact, tree, key = a['snapshot'](stage)
        link = os.readlink(stage / 'current')
        mark = state / (key + '.json')
        if not os.path.lexists(mark):
            return 0, 'ORIGINAL_NATIVE_QA_ELIGIBLE'
        record = s['strict'](s['read'](mark, True))
        need(isinstance(record, dict) and record.get('artifact') == artifact
             and record.get('tree') == tree, 'STATE_IDENTITY')
        if record.get('status') in ('STARTED', 'HOLD'):
            return 1, 'ORIGINAL_ATTEMPT_PRESERVED_NO_REPLAY'
        need(record.get('status') == 'PASS' and set(record) ==
             {'status', 'artifact', 'tree', 'receipt_sha256'}, 'UNKNOWN_STATE')
        receipt = receipts / (tree + '.receipt.json')
        raw = s['read'](receipt, True)
        expected = s['summarize'](link, record, raw)
        if os.path.lexists(export):
            # Existing unsafe or malformed files are an abnormal condition,
            # not an excuse to overwrite arbitrary paths or suppress HOLD.
            current = s['strict'](s['read'](export, False))
            need(isinstance(current, dict), 'EXPORT_SCHEMA')
            if current == expected:
                return 1, 'NATIVE_QA_SUMMARY_ALREADY_CURRENT'
        need(a['snapshot'](stage) == (artifact, tree, key)
             and s['strict'](s['read'](mark, True)) == record
             and s['read'](receipt, True) == raw, 'STATE_CHANGED')
        result = s['publish'](stage=stage, state=state, receipts=receipts, export=export)
        need(result == expected and s['strict'](s['read'](export, False)) == expected,
             'SUMMARY_READBACK')
        return 1, 'NATIVE_QA_SUMMARY_RECOVERED_NO_BUSINESS_REPLAY'


def main():
    need(os.geteuid() == 0 and len(sys.argv) == 1, 'ROOT_FIXED_OPERATION')
    os.umask(0o077)
    code, reason = condition(pinned(AUTO, AUTO_PIN, True), pinned(SUMMARY, SUMMARY_PIN, False))
    print(reason, flush=True)
    return code


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as exc:
        # ExecCondition 255 marks the service failed; 1 is an intentional skip.
        print('NATIVE_QA_RECEIPT_RECOVERY_HOLD:' + type(exc).__name__, flush=True)
        sys.exit(255)
