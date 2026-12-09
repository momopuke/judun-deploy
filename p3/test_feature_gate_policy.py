import base64,copy,json,subprocess,tempfile,unittest
from pathlib import Path
import feature_gate_policy as p
import feature_evidence as f
class Gate(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  cls.tmp=tempfile.TemporaryDirectory();d=Path(cls.tmp.name);cls.k=d/'k';cls.pub=d/'pub';subprocess.run(['openssl','genpkey','-algorithm','ED25519','-out',str(cls.k)],check=True,capture_output=True);subprocess.run(['openssl','pkey','-in',str(cls.k),'-pubout','-out',str(cls.pub)],check=True,capture_output=True);cls.pin=f.sha(cls.pub.read_bytes())
 @classmethod
 def tearDownClass(cls):cls.tmp.cleanup()
 def sign(self,x):
  raw=json.dumps(x,sort_keys=True).encode();msg=Path(self.tmp.name)/'msg';msg.write_bytes(raw);sig=subprocess.check_output(['openssl','pkeyutl','-sign','-inkey',str(self.k),'-rawin','-in',str(msg)]);return raw,base64.b64encode(sig)+b'\n'
 def setUp(self):
  self.target={'expected_display_version':'v1.2.195','target_artifact_id':'JUDUN-1.2.195-FIXTURE','target_build_instance_id':'1.2.195-FIXTURE','expected_source_tree_sha256':p.V195_TREE,'expected_managed_file_count':98,'candidate_acceptance_sha256':'d'*64};i=p.target_identity(self.target);self.plan={'schema':'judun.feature-qa-plan.v1','identity':i,'checks':sorted(f.CHECKS),'target_model':'gemini-fixture','max_preview_seconds':900};raw,sig=self.sign(self.plan);self.proof={'identity':i,'feature_receipt_sha256':'a'*64,'plan_sha256':f.sha(raw),'native_receipt_sha256':'c'*64,'feature_qa_status':'EVIDENCE_READY_NOT_RELEASE_APPROVAL'};b={**i,'status':'ok','manifest_status':'ok','payment_mode':'test_unlock','native_qa_status':'PASS','native_qa_receipt_sha256':'c'*64,'native_qa_file_count':98};b.update(f.summarize_live(self.proof,b));self.att={'native_qa':{k:b[k] for k in ('native_qa_status','native_qa_receipt_sha256','native_qa_file_count')},'feature_qa_builds':[b,copy.deepcopy(b)]};self.review={'schema':'judun.feature-release-review.v1','identity':i,'native_receipt_sha256':'c'*64,'feature_receipt_sha256':'a'*64,'plan_sha256':f.sha(raw),'candidate_acceptance_sha256':'d'*64,'review_checks':{k:'e'*64 for k in f.REVIEW_CHECKS},'status':'PASS'};self.paths=p.paths(self.target);self.files=dict(zip(self.paths,[raw,sig,*self.sign(self.review)]))
 def verify(self):return p.verify(self.target,lambda path,limit:self.files[path],self.pub.read_bytes(),self.att,pin=self.pin)
 def test_positive_fixture(self):self.assertEqual(self.verify(),'a'*64)
 def test_required_missing_plan(self):self.assertTrue(p.required(self.target,lambda x:False));del self.files[self.paths[0]];self.assertRaises(KeyError,self.verify)
 def test_required_missing_review(self):del self.files[self.paths[2]];self.assertRaises(KeyError,self.verify)
 def test_missing_oidc(self):del self.att['feature_qa_builds'];self.assertRaises(ValueError,self.verify)
 def test_native_drift(self):self.att['feature_qa_builds'][1]['native_qa_receipt_sha256']='f'*64;self.assertRaises(ValueError,self.verify)
 def test_feature_drift(self):self.att['feature_qa_builds'][1]['feature_receipt_sha256']='f'*64;self.assertRaises(ValueError,self.verify)
 def test_unsigned_plan(self):self.files[self.paths[0]]+=b' ';self.assertRaises(ValueError,self.verify)
 def test_partial_plan(self):self.plan['checks']=['vendor_markup'];self.files.update(zip(self.paths[:2],self.sign(self.plan)));self.assertRaises(ValueError,self.verify)
 def test_wrong_approval(self):self.review['candidate_acceptance_sha256']='f'*64;self.files.update(zip(self.paths[2:],self.sign(self.review)));self.assertRaises(ValueError,self.verify)
 def test_v196_missing_plan_required(self):
  t={**self.target,'expected_display_version':'v1.2.196','target_artifact_id':'JUDUN-1.2.196-FIXTURE','target_build_instance_id':'1.2.196-FIXTURE','expected_source_tree_sha256':'f'*64}
  self.assertTrue(p.required(t,lambda x:False))
 def test_v196_tree_required_even_if_version_changes(self):
  t={**self.target,'expected_display_version':'v1.2.197','target_artifact_id':'JUDUN-1.2.197-FIXTURE','target_build_instance_id':'1.2.197-FIXTURE','expected_source_tree_sha256':p.V196_TREE}
  self.assertTrue(p.required(t,lambda x:False))
 def test_v196_partial_plan_rejected(self):
  self.target={**self.target,'expected_display_version':'v1.2.196','target_artifact_id':'JUDUN-1.2.196-FIXTURE','target_build_instance_id':'1.2.196-FIXTURE','expected_source_tree_sha256':p.V196_TREE}
  self.paths=p.paths(self.target);self.plan['identity']=p.target_identity(self.target);self.plan['checks']=['vendor_markup'];self.files=dict(zip(self.paths[:2],self.sign(self.plan)))
  with self.assertRaisesRegex(ValueError,'MANDATORY_ALL_CHECKS_REQUIRED'):self.verify()
 def test_legacy_version_scope(self):t={**self.target,'expected_display_version':'v1.2.194','target_artifact_id':'JUDUN-1.2.194-FIXTURE','target_build_instance_id':'1.2.194-FIXTURE','expected_source_tree_sha256':'f'*64};self.assertFalse(p.required(t,lambda x:False));self.assertTrue(p.required(t,lambda x:x==p.paths(t)[0]))
 def test_v197_mandatory_version_and_tree(self):
  t={**self.target,'expected_display_version':'v1.2.197','target_artifact_id':'JUDUN-1.2.197-FIXTURE','target_build_instance_id':'1.2.197-FIXTURE','expected_source_tree_sha256':'f'*64}
  self.assertTrue(p.required(t,lambda x:False))
  t.update(expected_display_version='v1.2.199',target_artifact_id='JUDUN-1.2.199-FIXTURE',target_build_instance_id='1.2.199-FIXTURE',expected_source_tree_sha256=p.V197_TREE)
  self.assertTrue(p.required(t,lambda x:False))
 def test_v197_partial_plan_rejected(self):
  self.target={**self.target,'expected_display_version':'v1.2.197','target_artifact_id':'JUDUN-1.2.197-FIXTURE','target_build_instance_id':'1.2.197-FIXTURE','expected_source_tree_sha256':p.V197_TREE}
  self.paths=p.paths(self.target);self.plan['identity']=p.target_identity(self.target);self.plan['checks']=['vendor_markup'];self.files=dict(zip(self.paths[:2],self.sign(self.plan)))
  with self.assertRaisesRegex(ValueError,'MANDATORY_ALL_CHECKS_REQUIRED'):self.verify()
 def test_v198_mandatory_version_and_tree(self):
  t={**self.target,'expected_display_version':'v1.2.198','target_artifact_id':'JUDUN-1.2.198-FIXTURE','target_build_instance_id':'1.2.198-FIXTURE','expected_source_tree_sha256':'f'*64}
  self.assertTrue(p.required(t,lambda x:False))
  t.update(expected_display_version='v1.2.199',target_artifact_id='JUDUN-1.2.199-FIXTURE',target_build_instance_id='1.2.199-FIXTURE',expected_source_tree_sha256=p.V198_TREE)
  self.assertTrue(p.required(t,lambda x:False))
 def test_v198_missing_or_partial_plan_rejected(self):
  self.target={**self.target,'expected_display_version':'v1.2.198','target_artifact_id':'JUDUN-1.2.198-FIXTURE','target_build_instance_id':'1.2.198-FIXTURE','expected_source_tree_sha256':p.V198_TREE}
  self.paths=p.paths(self.target);self.plan['identity']=p.target_identity(self.target);self.files={}
  with self.assertRaises(KeyError):self.verify()
  self.plan['checks']=['vendor_markup'];self.files=dict(zip(self.paths[:2],self.sign(self.plan)))
  with self.assertRaisesRegex(ValueError,'MANDATORY_ALL_CHECKS_REQUIRED'):self.verify()
 def test_future_lineage_mandatory(self):
  for v in ('1.2.199','1.2.200','1.2.999','1.2.1000'):
   t={**self.target,'expected_display_version':'v'+v,'target_artifact_id':'JUDUN-'+v+'-FIXTURE','target_build_instance_id':v+'-FIXTURE','expected_source_tree_sha256':'f'*64}
   self.assertTrue(p.required(t,lambda x:False))
 def test_historical_tree_legacy_version_mandatory(self):
  for tree in (p.V195_TREE,p.V196_TREE,p.V197_TREE,p.V198_TREE,p.V199_TREE):
   t={**self.target,'expected_display_version':'v1.2.194','target_artifact_id':'JUDUN-1.2.194-FIXTURE','target_build_instance_id':'1.2.194-FIXTURE','expected_source_tree_sha256':tree}
   self.assertTrue(p.required(t,lambda x:False))
 def test_future_partial_plan_rejected(self):
  self.target={**self.target,'expected_display_version':'v1.2.200','target_artifact_id':'JUDUN-1.2.200-FIXTURE','target_build_instance_id':'1.2.200-FIXTURE','expected_source_tree_sha256':'f'*64}
  self.paths=p.paths(self.target);self.plan['identity']=p.target_identity(self.target);self.plan['checks']=['vendor_markup'];self.files=dict(zip(self.paths[:2],self.sign(self.plan)))
  with self.assertRaisesRegex(ValueError,'MANDATORY_ALL_CHECKS_REQUIRED'):self.verify()

 def functional(self):
  self.plan.update(schema='judun.feature-qa-plan.v2',model_policy='functional_core_with_signed_routes',allowed_core_models=['gemini-fixture','gemini-fixture-fallback'],max_preview_seconds=110)
  raw,sig=self.sign(self.plan);self.files.update(zip(self.paths[:2],(raw,sig)))
  self.proof['plan_sha256']=f.sha(raw)
  for b in self.att['feature_qa_builds']:b.update(f.summarize_live(self.proof,b))
  self.review.update(schema='judun.feature-release-review.v2',plan_sha256=f.sha(raw),review_checks={k:'e'*64 for k in f.FUNCTIONAL_REVIEW_CHECKS})
  self.files.update(zip(self.paths[2:],self.sign(self.review)))
 def test_functional_plan_positive(self):
  self.functional();self.assertEqual(self.verify(),'a'*64)
 def test_functional_paid_entitlement_required(self):
  self.functional();del self.review['review_checks']['paid_entitlement'];self.files.update(zip(self.paths[2:],self.sign(self.review)));self.assertRaises(ValueError,self.verify)
 def test_functional_old_review_rejected(self):
  self.functional();self.review['schema']='judun.feature-release-review.v1';self.files.update(zip(self.paths[2:],self.sign(self.review)));self.assertRaises(ValueError,self.verify)
 def test_functional_old_plan_oidc_rejected(self):
  old=self.proof['plan_sha256'];self.functional()
  for b in self.att['feature_qa_builds']:b['feature_plan_sha256']=old
  self.assertRaises(ValueError,self.verify)

 def deferred_visual(self):
  self.functional()
  self.review.update(schema=f.DEFERRED_VISUAL_SCHEMA)
  self.review['review_checks']['pdf_visual']=f.DEFERRED_VISUAL
  self.files.update(zip(self.paths[2:],self.sign(self.review)))
 def test_deferred_visual_signed_functional_passes(self):
  self.deferred_visual();self.assertEqual(self.verify(),'a'*64)
 def test_deferred_visual_requires_explicit_new_schema(self):
  self.deferred_visual();self.review['schema']='judun.feature-release-review.v2'
  self.files.update(zip(self.paths[2:],self.sign(self.review)))
  self.assertRaises(ValueError,self.verify)
 def test_deferred_visual_never_waives_native(self):
  self.deferred_visual();self.att['native_qa']['native_qa_status']='PENDING'
  self.assertRaises(ValueError,self.verify)
 def test_deferred_visual_other_checks_required(self):
  for name in f.FUNCTIONAL_REVIEW_CHECKS-{'pdf_visual'}:
   with self.subTest(name=name):
    self.deferred_visual();del self.review['review_checks'][name]
    self.files.update(zip(self.paths[2:],self.sign(self.review)))
    self.assertRaises(ValueError,self.verify)
 def test_deferred_visual_does_not_accept_failure_or_arbitrary_marker(self):
  for value in ('FAIL','PENDING','NOT_RUN','PASS','e'*64,None):
   with self.subTest(value=value):
    self.deferred_visual();self.review['review_checks']['pdf_visual']=value
    self.files.update(zip(self.paths[2:],self.sign(self.review)))
    self.assertRaises(ValueError,self.verify)
 def test_deferred_visual_rejects_tamper_and_live_drift(self):
  self.deferred_visual();self.files[self.paths[2]]+=b' '
  self.assertRaises(ValueError,self.verify)
  self.deferred_visual();self.att['feature_qa_builds'][1]['feature_receipt_sha256']='f'*64
  self.assertRaises(ValueError,self.verify)
 def test_deferred_visual_rejects_nonfunctional_plan(self):
  self.review.update(schema=f.DEFERRED_VISUAL_SCHEMA,review_checks={k:'e'*64 for k in f.FUNCTIONAL_REVIEW_CHECKS})
  self.review['review_checks']['pdf_visual']=f.DEFERRED_VISUAL
  self.files.update(zip(self.paths[2:],self.sign(self.review)))
  self.assertRaises(ValueError,self.verify)

if __name__=='__main__':unittest.main(verbosity=2)
