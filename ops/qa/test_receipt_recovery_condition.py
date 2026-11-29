import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import auto
import qa_receipt_summary as summary
import receipt_recovery_condition as recovery


@unittest.skipUnless(os.geteuid() == 0, 'root-owned synthetic fixture required')
class ReceiptRecoveryTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name).resolve()
        self.a = dict(vars(auto))
        self.s = dict(vars(summary))
        for key in ('STAGE', 'PULL', 'STATE', 'RECEIPTS'):
            p = self.root / key.lower()
            p.mkdir(mode=0o700)
            self.a[key] = p
        for k in ('STAGE', 'PULL'):
            (self.a[k] / '.lock').touch(mode=0o600)
        self.tree = 'a' * 64
        self.artifact = 'JUDUN-1.2.197-FIXTURE'
        self.link = 'releases/' + self.artifact + '-' + self.tree
        (self.a['STAGE'] / 'current').symlink_to(self.link)
        self.mark = self.a['STATE'] / (summary.sha(self.link.encode()) + '.json')
        self.receipt = self.a['RECEIPTS'] / (self.tree + '.receipt.json')
        self.export = self.root / 'export' / 'receipt.json'
        self.export.parent.mkdir(mode=0o700)
        self.s['EXPORT'] = self.export
        self.raw = json.dumps({'schema': 'judun.stage-native-business-qa.v1', 'status': 'PASS',
             'identity': {'version': '1.2.197', 'artifact_id': self.artifact,
             'build_instance_id': '1.2.197-FIXTURE', 'source_tree_sha256': self.tree, 'count': 98}}).encode()
        self.record = dict(status='PASS', artifact=self.artifact, tree=self.tree,
                           receipt_sha256=summary.sha(self.raw))

    def write(self, p, data):
        p.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
        p.chmod(0o600)

    def completed(self):
        self.write(self.receipt, self.raw)
        self.write(self.mark, self.record)

    def run_condition(self):
        return recovery.condition(self.a, self.s)

    def test_new_snapshot_preserves_original_qa_entry(self):
        self.assertEqual(self.run_condition()[0], 0)
        self.assertFalse(self.mark.exists())
        self.assertFalse(self.export.exists())

    def test_completed_qa_missing_export_recovers_without_state_mutation(self):
        self.completed()
        before = self.mark.read_bytes(), self.receipt.read_bytes()
        self.assertEqual(self.run_condition(), (1, 'NATIVE_QA_SUMMARY_RECOVERED_NO_BUSINESS_REPLAY'))
        self.assertEqual(json.loads(self.export.read_bytes()), summary.summarize(self.link, self.record, self.raw))
        self.assertEqual(before, (self.mark.read_bytes(), self.receipt.read_bytes()))
        self.assertEqual(self.run_condition(), (1, 'NATIVE_QA_SUMMARY_ALREADY_CURRENT'))

    def test_stale_export_repaired(self):
        self.completed()
        self.write(self.export, {'schema': 'old'})
        self.assertEqual(self.run_condition()[0], 1)
        self.assertEqual(json.loads(self.export.read_bytes()), summary.summarize(self.link, self.record, self.raw))

    def test_started_and_hold_never_replay_or_publish(self):
        for status in ('STARTED', 'HOLD'):
            self.write(self.mark, dict(status=status, artifact=self.artifact, tree=self.tree))
            self.assertEqual(self.run_condition(), (1, 'ORIGINAL_ATTEMPT_PRESERVED_NO_REPLAY'))
            self.assertFalse(self.export.exists())

    def test_wrong_hash_blocks(self):
        self.completed()
        self.write(self.receipt, self.raw + b' ')
        with self.assertRaisesRegex(ValueError, 'RECEIPT_HASH'):
            self.run_condition()
        self.assertFalse(self.export.exists())

    def test_duplicate_record_blocks(self):
        self.completed()
        self.write(self.mark, b'{"status":"HOLD","status":"PASS"}')
        with self.assertRaisesRegex(ValueError, 'DUPLICATE_FIELD'):
            self.run_condition()
        self.assertFalse(self.export.exists())

    def test_symlink_export_blocks(self):
        self.completed()
        target = self.root / 'unrelated'
        self.write(target, b'untouched')
        self.export.symlink_to(target)
        with self.assertRaises(OSError):
            self.run_condition()
        self.assertEqual(target.read_bytes(), b'untouched')

    def test_original_lock_contention_defers_without_write(self):
        self.completed()
        with (self.a['PULL'] / '.lock').open('r+') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.run_condition(), (1, 'RECEIPT_RECOVERY_BUSY_NEXT_PULL'))
        self.assertFalse(self.export.exists())
        self.assertEqual(self.run_condition()[0], 1)
        self.assertTrue(self.export.exists())

    def test_publish_failure_preserves_pass_and_next_event_repairs(self):
        self.completed()
        before = self.mark.read_bytes()
        with patch.dict(self.s, {'publish': lambda **kwargs: (_ for _ in ()).throw(OSError('fixture write failure'))}):
            with self.assertRaises(OSError):
                self.run_condition()
        self.assertEqual(self.mark.read_bytes(), before)
        self.assertFalse(self.export.exists())
        self.assertEqual(self.run_condition()[0], 1)
        self.assertTrue(self.export.exists())

    def test_pending_switch_blocks_even_new_qa(self):
        (self.a['STAGE'] / '.switch-pending.json').symlink_to('missing')
        self.assertEqual(self.run_condition(), (1, 'SWITCH_PENDING_NO_QA_OR_EXPORT'))
        self.assertFalse(self.export.exists())

    def test_missing_or_unsafe_receipt_never_exports(self):
        self.completed()
        self.receipt.unlink()
        with self.assertRaises(OSError):
            self.run_condition()
        self.write(self.receipt, self.raw)
        self.receipt.chmod(0o644)
        with self.assertRaisesRegex(ValueError, 'UNSAFE_MODE'):
            self.run_condition()
        self.assertFalse(self.export.exists())

    def test_unknown_state_fails_closed(self):
        self.completed()
        self.write(self.mark, dict(self.record, status='UNKNOWN'))
        with self.assertRaisesRegex(ValueError, 'UNKNOWN_STATE'):
            self.run_condition()
        self.assertFalse(self.export.exists())


if __name__ == '__main__':
    unittest.main()
