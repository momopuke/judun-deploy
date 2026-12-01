"""Commissioning verifier fixtures only: no live OIDC or host writes."""
import copy
from pathlib import Path
import sys
import tempfile
import unittest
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

if __name__=='__main__':unittest.main()
