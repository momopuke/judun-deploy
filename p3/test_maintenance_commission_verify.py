"""Commissioning verifier fixtures only: no live OIDC or host writes."""
import copy
from pathlib import Path
import sys
import tempfile
import unittest
import subprocess
from unittest import mock
import maintenance_commission_verify as q

class Commission(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        dest = Path(cls.tmp.name)
        q.extract_feature_reviewed(q.FEATURE_BUNDLE.read_bytes(),dest)
        sys.path.insert(0,str(dest))
        import maintenance_gate
        import maintenance_oidc_receipt
        import receipt_git_transport
        cls.gate=maintenance_gate
        cls.summary=maintenance_oidc_receipt
        cls.delivery=receipt_git_transport

    def setUp(self):
        self.commit='a'*40
        self.head='b'*40
        self.req={'request_id':'1'*64,'artifact':'JUDUN-1.2.201-FIXTURE','tree':'2'*64,
                  'receipt_sha256':'3'*64,'operation':'attest_r2'}
        self.raw=self.delivery.canonical(self.req)
        receipt={**self.req,'request_sha256':q.sha(self.raw),'status':'PASS','result':'ATTESTED'}
        self.body=self.delivery.envelope(self.commit,self.raw,receipt)
        s=self.summary.derive(self.raw,receipt,{'status':'GIT_DELIVERY_READBACK_ONLY',
            'request_commit':self.commit,'delivery_commit':self.head,
            'delivery_sha256':q.sha(self.body),'receipt_sha256':q.sha(self.delivery.canonical(receipt))})
        self.build={'status':'ok','manifest_status':'ok','payment_mode':'test_unlock',
            'native_qa_status':'PASS','artifact_id':self.req['artifact'],
            'source_tree_sha256':self.req['tree'],'native_qa_receipt_sha256':self.req['receipt_sha256'],
            'maintenance_receipt':s}

    def proof(self,first=None,second=None,body=None):
        builds=iter([first if first is not None else self.build,
                     second if second is not None else self.build])
        return q.await_delivery(self.commit,self.raw,self.req,self.gate,self.summary,
            lookup=lambda *_:self.head,clock=lambda:0,sleep=lambda _:None,
            token_factory=lambda:'fixture',fetch=lambda *_:next(builds),
            read=lambda *_:self.body if body is None else body)

    def test_null_pointer_cannot_pass_commissioning(self):
        with self.assertRaisesRegex(ValueError,'NO_MAINTENANCE_REQUEST_HOLD'):
            q.commissioning_commit({'maintenance_commit':None})
        self.assertEqual(q.commissioning_commit({'maintenance_commit':self.commit}),self.commit)

    def test_invalid_pointer_cannot_pass_commissioning(self):
        for p in ({}, {'maintenance_commit':'bad'}, {'maintenance_commit':self.commit,'extra':True}):
            with self.subTest(p=p), self.assertRaises(ValueError):
                q.commissioning_commit(p)

    def test_exact_binding(self):
        proof=self.proof()
        self.assertEqual(proof['result'],'OIDC_HOST_LEDGER_GIT_BOUND_NOT_RELEASE_APPROVAL')
        self.assertEqual((proof['operation'],proof['operation_result']),('attest_r2','ATTESTED'))

    def test_feature_bundle_pin(self):
        with self.assertRaisesRegex(ValueError,'FEATURE_BUNDLE_PIN'):
            q.extract_feature_reviewed(b'wrong',Path(self.tmp.name))

    def test_feature_diagnostic_receipt(self):
        self.req.update(operation='inspect_feature_extraction',plan_sha256='5'*64)
        self.raw=self.delivery.canonical(self.req)
        receipt={k:self.req[k] for k in ('request_id','artifact','tree','receipt_sha256','operation')}
        receipt.update(request_sha256=q.sha(self.raw),status='PASS',result='FEATURE_STORED_COUNT_MISMATCH')
        self.body=self.delivery.envelope(self.commit,self.raw,receipt)
        self.build['maintenance_receipt']=self.summary.derive(self.raw,receipt,{'status':'GIT_DELIVERY_READBACK_ONLY','request_commit':self.commit,'delivery_commit':self.head,'delivery_sha256':q.sha(self.body),'receipt_sha256':q.sha(self.delivery.canonical(receipt))})
        proof=self.proof()
        self.assertEqual(proof['operation_result'],'FEATURE_STORED_COUNT_MISMATCH')
        self.assertEqual(proof['result'],'OIDC_HOST_LEDGER_GIT_BOUND_NOT_RELEASE_APPROVAL')
        with self.assertRaises(ValueError):self.proof(body=self.body.replace(b'FEATURE_STORED_COUNT_MISMATCH',b'ATTESTED'))

    def test_mutation_never_accepted(self):
        self.req['operation']='reconcile_existing_native_summary'
        with self.assertRaisesRegex(ValueError,'READONLY_COMMISSIONING_ONLY'):self.proof()

    def test_wrong_delivery_commit(self):
        a=copy.deepcopy(self.build)
        a['maintenance_receipt']['delivery_commit']='c'*40
        with self.assertRaisesRegex(ValueError,'DELIVERY_COMMIT_CONFLICT'):self.proof(first=a)

    def test_noncanonical_git_bytes(self):
        with self.assertRaisesRegex(ValueError,'GIT_CANONICAL_BINDING'):self.proof(body=self.body+b'\n')

    def test_second_oidc_changed(self):
        a=copy.deepcopy(self.build)
        a['maintenance_receipt']['delivery_sha256']='4'*64
        with self.assertRaisesRegex(ValueError,'OIDC_SUMMARY_CHANGED_OR_STALE'):self.proof(second=a)

    def test_stale_candidate(self):
        a=copy.deepcopy(self.build)
        a['artifact_id']='JUDUN-1.2.200-FIXTURE'
        with self.assertRaisesRegex(ValueError,'OIDC_SUMMARY_CHANGED_OR_STALE'):self.proof(first=a)

    def test_installer_pin(self):
        with self.assertRaisesRegex(ValueError,'INSTALLER_PIN'):q.extract_reviewed(b'wrong',Path(self.tmp.name))

    def advisory_fixture(self, **changes):
        body = {'schema': 'judun.maintenance-negative-observation.v1',
                'status': 'GIT_ADVISORY_ONLY_NOT_HOST_PROOF', 'request_commit': self.commit,
                'request_sha256': q.sha(self.raw), 'request_id': self.req['request_id'],
                'operation': self.req['operation'], 'artifact': self.req['artifact'],
                'tree': self.req['tree'], 'native_receipt_sha256': self.req['receipt_sha256'],
                'phase': 'ADMISSION', 'reason': 'EXPIRED_NOT_ADMITTED'}
        body.update(changes)
        raw = self.delivery.canonical(body)
        blob = q.git_object_sha('blob', raw)
        tree = q.git_object_sha('tree', b'100644 maintenance-hold.json\0' + bytes.fromhex(blob))
        head = q.git_object_sha('commit', (f'tree {tree}\n'
               'author Judun Maintenance Advisory <judun-qa@users.noreply.github.com> 946684800 +0000\n'
               'committer Judun Maintenance Advisory <judun-qa@users.noreply.github.com> 946684800 +0000\n'
               '\nFixed maintenance negative observation\n').encode())
        return head, raw

    def test_advisory_exact(self):
        head, raw = self.advisory_fixture()
        r = q.timeout_advisory(self.commit, self.raw, self.req, self.gate,
                               lookup=lambda *_: head, read=lambda *_: raw)
        self.assertEqual(r['reason'], 'EXPIRED_NOT_ADMITTED')
        self.assertEqual(r['status'], 'ADVISORY_OBSERVED_NOT_HOST_PROOF')
        self.assertFalse(r['oidc_pass'])
        self.assertFalse(r['release_authorized'])

    def test_advisory_missing(self):
        self.assertIsNone(q.timeout_advisory(self.commit, self.raw, self.req, self.gate,
                                            lookup=lambda *_: None))

    def test_advisory_wrong_object_or_drift(self):
        head, raw = self.advisory_fixture()
        for heads in ((self.head, self.head), (head, self.head), (head, None)):
            with self.subTest(heads=heads), self.assertRaises(ValueError):
                it = iter(heads)
                q.timeout_advisory(self.commit, self.raw, self.req, self.gate,
                                   lookup=lambda *_: next(it), read=lambda *_: raw)

    def test_advisory_binding_and_enum(self):
        for changes in ({'reason':'UNREVIEWED'}, {'phase':'UNREVIEWED'}, {'request_id':'0'*64},
                        {'release_authorized':True}, {'operation':'reconcile_existing_native_summary'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                head, raw = self.advisory_fixture(**changes)
                q.timeout_advisory(self.commit, self.raw, self.req, self.gate,
                                   lookup=lambda *_: head, read=lambda *_: raw)

    def test_positive_does_not_inspect_advisory(self):
        self.assertEqual(q.await_or_report_advisory(self.commit, self.raw, self.req, self.gate,
                         self.summary, await_positive=lambda *_: 'existing-proof',
                         inspect=lambda *_: self.fail('unexpected advisory read')), 'existing-proof')

    def test_timeout_routes_are_never_success(self):
        def fail(*_): raise ValueError('MAINTENANCE_DELIVERY_TIMEOUT_HOLD')
        def unavailable(*_): raise OSError('private diagnostic not logged')
        for inspect, expected in (
                (lambda *_: None, 'MAINTENANCE_DELIVERY_TIMEOUT_HOLD'),
                (unavailable, 'MAINTENANCE_ADVISORY_UNVERIFIED_HOLD'),
                (lambda *_: {'status':'ADVISORY_OBSERVED_NOT_HOST_PROOF'},
                 'MAINTENANCE_ADVISORY_OBSERVED_NOT_HOST_PROOF_HOLD')):
            with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, expected):
                q.await_or_report_advisory(self.commit, self.raw, self.req, self.gate,
                                           self.summary, await_positive=fail, inspect=inspect)

    def test_non_timeout_failure_is_preserved(self):
        def fail(*_): raise ValueError('OIDC_SUMMARY_CHANGED_OR_STALE')
        with self.assertRaisesRegex(ValueError, 'OIDC_SUMMARY_CHANGED_OR_STALE'):
            q.await_or_report_advisory(self.commit, self.raw, self.req, self.gate, self.summary,
                                       await_positive=fail,
                                       inspect=lambda *_: self.fail('unexpected advisory read'))


    def test_advisory_read_process_deadline_and_hold(self):
        # A continuously progressing child must still be killed at the total
        # deadline, not given a fresh timeout for each byte.
        code = ("import sys,time; "
                "exec('for i in range(100):\\n sys.stdout.buffer.write(b\"x\"); "
                "sys.stdout.buffer.flush(); time.sleep(0.05)')")
        with mock.patch.object(q, 'ADVISORY_READER_CODE', code), \
             mock.patch.object(q, 'ADVISORY_HTTP_SECONDS', 0.3):
            with self.assertRaises(subprocess.TimeoutExpired):
                q.advisory_read(self.head+'/maintenance-hold.json', 8192)
            def fail(*_):
                raise ValueError('MAINTENANCE_DELIVERY_TIMEOUT_HOLD')
            def inspect(*_):
                return q.advisory_read(self.head+'/maintenance-hold.json', 8192)
            with self.assertRaisesRegex(ValueError, 'MAINTENANCE_ADVISORY_UNVERIFIED_HOLD'):
                q.await_or_report_advisory(self.commit, self.raw, self.req, self.gate,
                                           self.summary, await_positive=fail, inspect=inspect)

    def test_advisory_read_scope_and_bounded_output(self):
        with mock.patch.object(q, 'ADVISORY_READER_CODE',
                               "import sys; sys.stdout.buffer.write(b'valid')"):
            self.assertEqual(q.advisory_read(self.head+'/maintenance-hold.json', 8192), b'valid')
        with mock.patch.object(q.subprocess, 'run') as run:
            for path, limit in (('other/maintenance-hold.json', 8192),
                                (self.head+'/maintenance-receipt.json', 8192),
                                (self.head+'/maintenance-hold.json', 8193)):
                with self.subTest(path=path, limit=limit), self.assertRaisesRegex(ValueError, 'ADVISORY_READ_SCOPE'):
                    q.advisory_read(path, limit)
            run.assert_not_called()
        with mock.patch.object(q, 'ADVISORY_READER_CODE',
                               "import sys; sys.stdout.buffer.write(b'x'*8193)"):
            with self.assertRaisesRegex(ValueError, 'ADVISORY_READ_SIZE'):
                q.advisory_read(self.head+'/maintenance-hold.json', 8192)



    def readiness_fixture(self):
        self.req.update(operation='verify_existing_native_readiness',
                        target_sha256='5'*64, target_tree='6'*64)
        self.raw=self.delivery.canonical(self.req)
        receipt={k:self.req[k] for k in ('request_id','artifact','tree','receipt_sha256','operation')}
        receipt.update(request_sha256=q.sha(self.raw),status='PASS',
                       result='NATIVE_AUTHORIZED_READ_ZERO_PAYMENT')
        self.body=self.delivery.envelope(self.commit,self.raw,receipt)
        self.build['maintenance_receipt']=self.summary.derive(self.raw,receipt,{
            'status':'GIT_DELIVERY_READBACK_ONLY','request_commit':self.commit,
            'delivery_commit':self.head,'delivery_sha256':q.sha(self.body),
            'receipt_sha256':q.sha(self.delivery.canonical(receipt))})

    def test_native_readiness_proof_and_target_binding(self):
        self.readiness_fixture()
        proof=self.proof()
        self.assertEqual(proof['operation_result'],'NATIVE_AUTHORIZED_READ_ZERO_PAYMENT')
        self.assertEqual(proof['result'],'OIDC_HOST_LEDGER_GIT_BOUND_NOT_RELEASE_APPROVAL')
        for field in ('target_tree','target_sha256'):
            with self.subTest(field=field):
                original=self.raw
                self.raw=self.delivery.canonical(dict(self.req,**{field:'7'*64}))
                try:
                    with self.assertRaises(ValueError):self.proof()
                finally:self.raw=original

    def test_native_readiness_wrong_result_or_stale_summary(self):
        self.readiness_fixture()
        with self.assertRaises(ValueError):
            self.proof(body=self.body.replace(b'NATIVE_AUTHORIZED_READ_ZERO_PAYMENT',b'ATTESTED'))
        stale=copy.deepcopy(self.build)
        stale['native_qa_receipt_sha256']='8'*64
        with self.assertRaises(ValueError):self.proof(first=stale)

    def test_native_readiness_advisory_is_not_proof(self):
        self.readiness_fixture()
        head,raw=self.advisory_fixture(reason='NATIVE_READINESS_TIMEOUT')
        result=q.timeout_advisory(self.commit,self.raw,self.req,self.gate,
                                  lookup=lambda *_:head,read=lambda *_:raw)
        self.assertEqual(result['status'],'ADVISORY_OBSERVED_NOT_HOST_PROOF')
        self.assertFalse(result['oidc_pass'])
        self.assertFalse(result['release_authorized'])
        head,raw=self.advisory_fixture(reason='UNREVIEWED')
        with self.assertRaises(ValueError):
            q.timeout_advisory(self.commit,self.raw,self.req,self.gate,
                               lookup=lambda *_:head,read=lambda *_:raw)

if __name__=='__main__':unittest.main()
