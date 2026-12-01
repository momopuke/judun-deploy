import json, os, subprocess, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
import feature_terminal_hold_delivery as h

class Transport:
    t=SimpleNamespace(save_new=lambda p,b:p.write_bytes(b))
    @staticmethod
    def secure_dir(p):
        if not p.is_dir() or p.is_symlink():raise ValueError('DIR')
    @staticmethod
    def git(args,repo,env,timeout=30):
        return subprocess.check_output(['git','-C',str(repo),*args],env=env,stderr=subprocess.STDOUT,timeout=timeout,text=True).strip()

class Tests(unittest.TestCase):
    def setUp(self):
        self.plan={'identity':{'source_tree_sha256':'a'*64},'checks':['native_model_trace'],'target_model':'gemini-fixture','plan_sha256':'b'*64,'native_receipt_sha256':'c'*64}
        self.native={'configured_model':'gemini-fixture','core_model':'gemini-fixture','core_fallback':False,'paid_theme_models':{k:{'model':'gemini-fixture','fallback':False} for k in h.THEMES},'secret':'DO_NOT_EXPORT'}
        self.commit='d'*40
    def classify(self):return h.classify(self.plan,self.native,self.commit)
    def test_pass_not_exported(self):self.assertIsNone(self.classify())
    def test_core_hold(self):
        self.native['core_fallback']=True
        d=self.classify();self.assertEqual(d['code'],'MODEL_TARGET_NOT_PROVEN');self.assertFalse(d['release_approval']);self.assertNotIn(b'DO_NOT_EXPORT',h.raw_doc(d))
    def test_paid_hold(self):
        self.native['paid_theme_models']['g2']['model']='other'
        d=self.classify();self.assertEqual(d['code'],'PAID_THEME_TARGET_NOT_PROVEN');self.assertEqual(d['trace_counts']['paid_target'],4)
    def test_missing_paid(self):
        self.native['paid_theme_models'].pop('g1');self.assertEqual(self.classify()['code'],'PAID_THEME_TARGET_NOT_PROVEN')
    def test_bad_identity(self):
        self.native['core_fallback']=True;self.commit='bad'
        with self.assertRaises(ValueError):self.classify()
    def test_non_model_plan(self):
        self.plan['checks']=['vendor_markup'];self.native['core_fallback']=True;self.assertIsNone(self.classify())
    def test_foreign_theme_rejected(self):
        self.native['paid_theme_models']['foreign']={}
        with self.assertRaises(ValueError):self.classify()
    def test_no_pass_ref(self):
        with self.assertRaises(ValueError):h.branch_for({'status':'PASS','release_approval':True})
    def test_real_git_idempotent_and_conflict(self):
        self.native['core_fallback']=True;d=self.classify();x=Transport()
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);state=root/'state';state.mkdir();remote=root/'remote.git';env={**os.environ,'GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_TERMINAL_PROMPT':'0'}
            subprocess.run(['git','init','--bare','-q',str(remote)],check=True)
            one=h.deliver(x,d,state,env,str(remote));self.assertEqual(one,h.deliver(x,d,state,env,str(remote)))
            self.assertEqual(x.git(['rev-parse',h.branch_for(d)],remote,env),one)
            self.assertEqual(x.git(['ls-tree','-r','--name-only',one],remote,env),'diagnostic.json')
            self.assertEqual(json.loads(x.git(['show',one+':diagnostic.json'],remote,env)),d)
            repo=next(state.glob('*/repo'));(repo/'diagnostic.json').write_text('tamper')
            with self.assertRaises(ValueError):h.deliver(x,d,state,env,str(remote))

    def functional(self):
        self.plan.update(model_policy='functional_core_with_signed_routes', allowed_core_models=['gemini-fixture','gemini-backup'])
        self.native.update(core_model='gemini-backup',core_fallback=True,report_cache_hit=False,performance={'core_incremental_cache_hit':0})
        self.native['paid_theme_models']={}
    def test_v2_valid_fallback_no_false_hold(self):
        self.functional();self.assertIsNone(self.classify())
    def test_v2_unlisted_route_negative_only(self):
        self.functional();self.native['core_model']='gemini-unlisted'
        d=self.classify();self.assertEqual(d['schema'],'judun.feature-terminal-hold.v2')
        self.assertEqual(d['code'],'CORE_MODEL_NOT_ALLOWED');self.assertFalse(d['release_approval'])
        self.assertNotIn(b'DO_NOT_EXPORT',h.raw_doc(d));self.assertNotIn('trace_counts',d)
    def test_v2_cache_or_inconsistent_fallback_holds(self):
        self.functional();self.native['report_cache_hit']=True
        self.assertEqual(self.classify()['code'],'FRESH_CORE_MODEL_NOT_PROVEN')
        self.native['report_cache_hit']=False;self.native['core_fallback']=False
        self.assertEqual(self.classify()['code'],'CORE_FALLBACK_NOT_PROVEN')

if __name__=='__main__':unittest.main()
