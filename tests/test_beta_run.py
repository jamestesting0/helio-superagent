import hermetic  # noqa: F401  # must precede anything that reads HOME or PATH
import os,runpy,subprocess,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT=Path(__file__).resolve().parent.parent
M=runpy.run_path(str(ROOT/'scripts'/'helio_beta_run.py'))
BETA=runpy.run_path(str(ROOT/'scripts'/'helio-beta.py'))
# What Atlas reports for the real beta login: read-write on elo_beta only.
BETA_ONLY=[{'resource':{'db':'elo_beta','collection':''},'actions':['find','insert','update','remove','listCollections']}]
ELO_BETA,ELO_BOT='1245032861245898783','1212767017917218876'
ALSO_PRODUCTION=BETA_ONLY+[{'resource':{'db':'elo_bot','collection':''},'actions':['find']}]


def probe_reporting(privileges):
    """helio-beta.py's own privilege judgement, over what a MongoDB login would report."""
    return lambda python,uri:BETA['evaluate_privileges']({'authenticatedUsers':[{'user':'beta'}],'authenticatedUserPrivileges':privileges})


class BetaRunTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.home=Path(self.tmp.name)
  self.project=self.home/'PythonProjects/elo-bot';self.project.mkdir(parents=True)
  # A thin launcher, as Elo Bot has had since its startup moved into elo_bot/app: nothing for Helio to inspect.
  (self.project/'beta.py').write_text('from elo_bot.app.bootstrap import run\nrun(__file__)\n')
  python=self.project/'.venv/bin/python';python.parent.mkdir(parents=True);python.write_text('#!/bin/sh\n');python.chmod(0o700)
  config=self.home/'.dori/elobot';config.mkdir(parents=True)
  (config/'beta.env').write_text('BOT_BETA_TOKEN=test\nMONGO_DB_URL=mongodb://beta\n')
  (config/'beta-mongo.env').write_text('MONGO_DB_URL=mongodb://beta\n')
  for name in ('beta.env','beta-mongo.env'):(config/name).chmod(0o600)
  setting=patch.dict(os.environ,{'HELIO_BETA_BOT_ID':ELO_BETA});setting.start();self.addCleanup(setting.stop)
 def tearDown(self):self.tmp.cleanup()
 def prepare(self,**kwargs):
  g=M['prepare'].__globals__
  with patch.dict(g,{'pwd':SimpleNamespace(getpwnam=lambda _:SimpleNamespace(pw_uid=os.getuid()))}):
   return M['prepare'](self.home,kwargs.get('cwd',self.project),kwargs.get('broker',True),kwargs.get('uid',os.getuid()),
                       kwargs.get('entry','beta.py'),kwargs.get('probe',probe_reporting(BETA_ONLY)),
                       kwargs.get('identify',lambda token:ELO_BETA))
 def test_a_thin_launcher_starts_with_only_the_beta_identity(self):
  with patch.dict(os.environ,{'BOT_MAIN_TOKEN':'main-secret','DORI_DISCORD_TOKEN':'discord-secret','MONGO_DB_URL':'mongodb://main',
                              'HELIO_PROD_READ_MONGO_URL':'mongodb://production-read'}):
   python,script,env=self.prepare()
  self.assertTrue(python.endswith('/.venv/bin/python'));self.assertTrue(script.endswith('/beta.py'))
  self.assertNotIn('BOT_MAIN_TOKEN',env);self.assertNotIn('DORI_DISCORD_TOKEN',env);self.assertNotIn('HELIO_PROD_READ_MONGO_URL',env);self.assertEqual(env['MONGO_DB_URL'],'mongodb://beta')
 def test_the_entry_file_comes_from_the_setting(self):
  (self.project/'run_beta.py').write_text('')
  self.assertTrue(self.prepare(entry='run_beta.py')[1].endswith('/run_beta.py'))
  for entry in ('missing.py','../outside.py'):
   with self.subTest(entry),self.assertRaisesRegex(M['RunError'],'HELIO_BETA_ENTRY'):self.prepare(entry=entry)
 def test_refuses_wrong_scope_or_disabled_broker(self):
  for kwargs in ({'broker':False},{'uid':os.getuid()+1},{'cwd':self.home}):
   with self.subTest(kwargs=kwargs),self.assertRaises(M['RunError']):self.prepare(**kwargs)
 def test_a_login_that_reaches_production_or_cannot_be_checked_is_refused(self):
  with self.assertRaisesRegex(M['RunError'],'not limited to elo_beta'):self.prepare(probe=probe_reporting(ALSO_PRODUCTION))
  def unreachable(python,uri):raise TimeoutError('no route to the cluster')
  with self.assertRaisesRegex(M['RunError'],'could not check the beta database login'):self.prepare(probe=unreachable)
 def test_the_probe_checks_the_exact_login_beta_gets_and_never_quotes_it(self):
  """2026-12-08 review: the probe reread the file (which could change mid-launch) and echoed driver text, where an
  unescaped '/' in a password makes PyMongo quote the rest of it."""
  seen=[]
  def replaced_meanwhile(python,uri):
   (self.home/'.dori/elobot/beta-mongo.env').write_text('MONGO_DB_URL=mongodb://other\n')
   seen.append(uri);return True,'limited to elo_beta'
  env=self.prepare(probe=replaced_meanwhile)[2]
  self.assertEqual((seen,env['MONGO_DB_URL']),(['mongodb://beta'],'mongodb://beta'))
  import sys
  with self.assertRaises(M['RunError']) as raised:M['database_probe'](sys.executable,'mongodb://beta:abc/secretpart@host:27017/elo_beta')
  self.assertIn('could not check the beta database login',str(raised.exception))
  self.assertNotIn('secretpart',str(raised.exception))
 def test_a_production_token_or_a_different_database_is_refused(self):
  env=self.home/'.dori/elobot/beta.env'
  for content in ('BOT_BETA_TOKEN=test\nBOT_MAIN_TOKEN=secret\nMONGO_DB_URL=mongodb://beta\n',
                  'BOT_BETA_TOKEN=test\nMONGO_DB_URL=mongodb://other\n'):
   env.write_text(content)
   with self.subTest(content),self.assertRaises(M['RunError']):self.prepare()

 def test_a_production_token_stored_as_the_beta_token_is_refused(self):
  """2026-12-08 review: only the variable name was checked, so the live bot's token would have run beta's code."""
  with self.assertRaisesRegex(M['RunError'],f'belongs to bot {ELO_BOT}, not Elo Beta'):self.prepare(identify=lambda token:ELO_BOT)
  def offline(token):raise OSError('no route')
  with self.assertRaisesRegex(M['RunError'],'could not confirm the beta bot token'):self.prepare(identify=offline)
  with patch.dict(os.environ,{'HELIO_BETA_BOT_ID':''}),self.assertRaisesRegex(M['RunError'],'HELIO_BETA_BOT_ID=unset'):self.prepare()


class MainCheckTests(unittest.TestCase):
 def git(self,*args,cwd=None):
  return subprocess.run(['git','-C',str(cwd or self.repo),'-c','user.name=t','-c','user.email=t@t',*args],check=True,capture_output=True,text=True).stdout.strip()
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.home=Path(self.tmp.name)
  self.repo=self.home/'.dori/elobot/state/worktrees/lane';self.repo.mkdir(parents=True)
  self.git('init','-q','-b','main');(self.repo/'a').write_text('1');self.git('add','a');self.git('commit','-qm','base')
  self.git('checkout','-qb','pr');(self.repo/'b').write_text('pr');self.git('add','b');self.git('commit','-qm','pr change')
  self.git('checkout','-q','main');(self.repo/'a').write_text('2');self.git('commit','-qam','guard on main')
  self.git('update-ref','refs/remotes/origin/main','main')
  self.git('checkout','-q','pr')
 def run_on(self,**kwargs):return M['with_main'](self.home,self.repo,fetch=False,**kwargs)
 def test_main_is_fetched_even_when_the_remote_is_configured_for_other_branches(self):
  """2026-12-08 review: with such a refspec `git fetch origin main` filled FETCH_HEAD only, so beta and the canary
  used an old origin/main after a successful fetch."""
  remote=self.home/'remote.git';subprocess.run(['git','init','-q','--bare',str(remote)],check=True)
  self.git('push','-q',str(remote),'main:main')
  self.git('remote','add','origin',str(remote));self.git('config','remote.origin.fetch','+refs/heads/other:refs/remotes/origin/other')
  self.git('checkout','-q','main');(self.repo/'a').write_text('3');self.git('commit','-qam','newer guard');self.git('push','-q','origin','main')
  newest=self.git('rev-parse','HEAD');self.git('checkout','-q','pr')
  self.assertEqual(M['fetch_main'](self.repo),0)
  self.assertEqual(self.git('rev-parse','origin/main'),newest)
 def test_a_branch_behind_main_with_uncommitted_changes_is_not_run_without_them(self):
  """2026-12-08 review: the merged copy is made from the last commit, so a worker's uncommitted fix went untested."""
  (self.repo/'b').write_text('uncommitted fix')
  with self.assertRaisesRegex(M['RunError'],'commit it first'):
   self.run_on()
  self.assertEqual(self.git('worktree','list').count('\n'),0)
 def test_beta_does_not_start_when_current_main_cannot_be_fetched(self):
  """2026-12-08 review: an older fetched main can lack a guard current main has."""
  self.git('remote','add','origin',str(self.home/'missing'))
  with self.assertRaisesRegex(M['RunError'],'could not fetch origin/main'):
   M['with_main'](self.home,self.repo)
  self.assertEqual(self.git('worktree','list').count('\n'),0)
 def test_a_branch_behind_main_runs_merged_with_it_locally_without_touching_the_branch(self):
  pr=self.git('rev-parse','HEAD')
  checkout=self.run_on()
  self.assertNotEqual(checkout,self.repo)
  self.assertEqual(((checkout/'a').read_text(),(checkout/'b').read_text()),('2','pr'))
  self.assertEqual(self.git('rev-parse','HEAD'),pr)
  self.assertEqual(self.run_on(),checkout)  # the same branch and main reuse the merge
 def test_a_branch_that_contains_main_runs_in_place(self):
  self.git('merge','-q','--no-edit','origin/main')
  self.assertEqual(self.run_on(),self.repo)
 def test_a_conflict_with_main_names_the_files_and_leaves_nothing_behind(self):
  (self.repo/'a').write_text('pr edit');self.git('commit','-qam','conflicting edit')
  with self.assertRaisesRegex(M['RunError'],'conflicts with current main in a;'):self.run_on()
  self.assertEqual([path for path in (self.home/'.dori/elobot/state/worktrees/.beta').iterdir() if path.is_dir()],[])
 def test_old_merged_checkouts_are_removed_unless_a_beta_still_runs_there(self):
  old=self.run_on()
  self.git('checkout','-q','-b','other','main~1');(self.repo/'c').write_text('c');self.git('add','c');self.git('commit','-qm','other')
  import time
  later=lambda:time.time()+M['KEEP_MERGED_S']+60
  self.run_on(clock=later,busy=lambda path:path==old)
  self.assertTrue(old.exists())
  self.run_on(clock=later)
  self.assertFalse(old.exists())
 def test_a_branch_main_already_contains_reuses_its_checkout_on_the_next_launch(self):
  """2026-12-08 review: a fast-forward merge had no second parent, so the retry deleted the checkout and failed."""
  self.git('checkout','-q','-b','behind','main~1')
  first=self.run_on()
  self.assertEqual((first/'a').read_text(),'2')
  self.assertEqual(self.run_on(),first)
 def test_a_merged_checkout_edited_since_is_made_again_rather_than_reused(self):
  """2026-12-08 review: a debugging edit left in the cached checkout ran under the same reported revision."""
  first=self.run_on();(first/'a').write_text('debugging')
  again=self.run_on()
  self.assertEqual((again/'a').read_text(),'2')

if __name__=='__main__':unittest.main()
