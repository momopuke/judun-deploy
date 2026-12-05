import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import feature_terminal_hold_delivery as exporter


class ExpiredPreviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db_path = self.root / 'app_data.db'
        self.reader = SimpleNamespace(ROOT=self.root, read=lambda p, size: p.read_bytes())
        self.plan = dict(identity={'source_tree_sha256': 'a'*64}, checks=['preview_110'],
                         model_policy='functional_core_with_signed_routes', plan_sha256='b'*64,
                         native_receipt_sha256='c'*64, max_preview_seconds=110)
        self.job = str(UUID(int=123))
        self.state = dict(identity=self.plan['identity'], plan_sha256=self.plan['plan_sha256'],
                          phase='confirmed', confirmed_at=10, job_id=self.job, nonce='0123456789abcdef')
        self.cp = self.root / ('a'*64 + '.feature110.json')
        self.cp.write_text(json.dumps(self.state))
        with sqlite3.connect(self.db_path) as db:
            db.execute('CREATE TABLE jobs(id, contact_email, tier, status, evaluated_data)')
            db.execute('CREATE TABLE payment_orders(job_id)')
            db.execute('INSERT INTO jobs VALUES (?,?,?,?,?)', (self.job, 'judun-feature110-0123456789abcdef@example.invalid',
                       'free', '完成', json.dumps({'full_item_analysis': {'expected':110,'completed':110,'pending':0}})))

    def observe(self, now=121):
        return exporter.expired_preview(self.reader, self.plan, self.root, 'd'*40, now)

    def sql(self, sql, args=()):
        with sqlite3.connect(self.db_path) as db:
            db.execute(sql, args)

    def test_complete_is_only_negative_and_has_no_case_data(self):
        before = self.db_path.read_bytes(), self.cp.read_bytes()
        doc = self.observe()
        self.assertFalse(doc['release_approval'])
        self.assertEqual(doc['code'], 'PREVIEW_COMPLETE_WITHOUT_TIMELY_RECEIPT')
        self.assertEqual(set(doc), {'schema','status','code','candidate_commit','tree','plan_sha256','native_receipt_sha256','release_approval'})
        self.assertEqual(doc, self.observe())
        self.assertEqual(before, (self.db_path.read_bytes(), self.cp.read_bytes()))

    def test_deadline_and_still_running(self):
        self.assertIsNone(self.observe(120))
        self.sql('UPDATE jobs SET status=?', ('精算中',))
        self.assertIsNone(self.observe())

    def test_partial_and_failed(self):
        self.sql('UPDATE jobs SET evaluated_data=?', (json.dumps({'full_item_analysis':{'expected':110,'completed':83,'pending':27}}),))
        self.assertEqual(self.observe()['code'], 'PREVIEW_PARTIAL_WITHOUT_TIMELY_RECEIPT')
        self.sql("UPDATE jobs SET status='錯誤'")
        self.assertEqual(self.observe()['code'], 'PREVIEW_FAILED_WITHOUT_TIMELY_RECEIPT')

    def test_receipt_or_unconfirmed(self):
        self.cp.write_text(json.dumps(dict(self.state, phase='confirm_pending')))
        self.assertIsNone(self.observe())
        self.cp.write_text(json.dumps(self.state))
        (self.root / ('a'*64 + '.feature110.receipt.json')).touch()
        self.assertIsNone(self.observe())

    def test_wrong_checkpoint_and_clock(self):
        for field, value in [('plan_sha256','1'*64), ('identity',{}), ('confirmed_at', float('nan')), ('confirmed_at',True)]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.cp.write_text(json.dumps(dict(self.state, **{field:value})))
                self.observe()

    def test_payment_and_wrong_job(self):
        self.sql('INSERT INTO payment_orders VALUES (?)', (self.job,))
        with self.assertRaisesRegex(ValueError, 'PAYMENT_ORDER'):
            self.observe()
        self.sql("UPDATE jobs SET contact_email='unrelated'")
        with self.assertRaisesRegex(ValueError, 'CASE_BINDING'):
            self.observe()

    def test_malformed_and_bool_counts(self):
        for counts in [{}, {'expected':110,'completed':True,'pending':109}, {'expected':110,'completed':110,'pending':2}]:
            with self.subTest(counts=counts), self.assertRaisesRegex(ValueError, 'COUNTS'):
                self.sql('UPDATE jobs SET evaluated_data=?', (json.dumps({'full_item_analysis':counts}),))
                self.observe()

if __name__ == '__main__':
    unittest.main()
