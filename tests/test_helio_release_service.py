import hermetic  # noqa: F401  # must precede anything that reads HOME or PATH
import datetime,runpy,tempfile,unittest,json,io
from contextlib import redirect_stdout
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace

M=runpy.run_path(str(__import__('pathlib').Path(__file__).resolve().parent.parent/'scripts'/'helio_release_service.py'))
OWNER='123456789012345678';TRUSTED='234567890123456789';CHANNEL='345678901234567890';MESSAGE='456789012345678901';REV='a'*40;OLD='b'*40

BOT='777000000000000001'
def snowflake(minutes_ago):
 return str(int(((datetime.datetime.now(datetime.timezone.utc)-datetime.timedelta(minutes=minutes_ago)).timestamp()*1000-1420070400000))<<22)

class ButtonReleaseTests(unittest.TestCase):
 def setUp(self):
  self.config={'token':'dummy','owner':OWNER,'trusted':[TRUSTED],'allowed':[CHANNEL]}
  self.prompt_id=snowflake(3);self.click=snowflake(2);self.result_id=str(int(self.click)+(1000<<22))
  self.prompt={'id':self.prompt_id,'channel_id':CHANNEL,'author':{'id':BOT,'bot':True},'content':'Restart Elo Bot on `aaaaaaa`?'}
  self.result={'id':self.result_id,'channel_id':CHANNEL,'author':{'id':BOT,'bot':True},'webhook_id':BOT,
   'content':f'✅ <@{TRUSTED}> confirmed restart on `aaaaaaa`','interaction_metadata':{'id':self.click,'type':3,'user':{'id':TRUSTED},'interacted_message_id':self.prompt_id}}
  self.state={'ok':True,'clean':True,'head':OLD,'tip':REV,'branch':'main','update_on_start':True,'start_file':'main.py','expected_service':True,'active':True,'restart_permission':True}
 def fetch(self,path,token):
  if path=='/users/@me':return {'id':BOT}
  if path.endswith('/'+self.prompt_id):return json.loads(json.dumps(self.prompt))
  if '/messages/' in path:return json.loads(json.dumps(self.result))
  return {'id':CHANNEL,'type':0}
 def verify(self):return M['verify_confirmation'](CHANNEL,self.result_id,REV,self.config,self.fetch)
 def test_a_trusted_click_on_the_exact_prompt_is_accepted(self):
  self.assertEqual(self.verify(),(TRUSTED,self.prompt_id))
 def test_every_mismatch_is_refused(self):
  cases={
   'untrusted clicker':lambda:(self.result['interaction_metadata'].update(user={'id':'999999999999999999'}),self.result.update(content='✅ <@999999999999999999> confirmed restart on `aaaaaaa`')),
   'other commit':lambda:self.prompt.update(content='Restart Elo Bot on `ccccccc`?'),
   'cancelled prompt':lambda:self.prompt.update(content='Restart Elo Bot on `aaaaaaa`?\n❌ Cancelled by <@1>'),
   'cancel shown as confirm':lambda:self.result.update(content='❌ Cancelled'),
   'other prompt':lambda:self.result['interaction_metadata'].update(interacted_message_id=snowflake(4)),
   'human author':lambda:self.result['author'].update(id=TRUSTED,bot=False),
   'not a click':lambda:self.result['interaction_metadata'].update(type=2),
   'clicked after expiry':lambda:self.prompt.update(id=snowflake(730)),
   'stale click':lambda:(self.prompt.update(id=snowflake(723)),self.result['interaction_metadata'].update(id=snowflake(722)),self.result.update(id=snowflake(722))),
  }
  for name,change in cases.items():
   with self.subTest(name):
    self.setUp();change()
    if name in ('clicked after expiry','stale click'):self.result['interaction_metadata']['interacted_message_id']=self.prompt['id'];self.prompt_id=self.prompt['id']
    with self.assertRaises(M['Refused']):self.verify()
 def test_a_train_click_restarts_exactly_its_listed_merges(self):
  line=lambda n,sha:f'#{n} · `{sha[:7]}` Change {n}'
  h18,h20,m18='1'*40,'2'*40,'3'*40
  self.prompt['content']='\n'.join(['Merge 2 PRs and restart Elo Bot?',line(18,h18),line(20,h20),'Tested together: unit and integration tests passed.'])
  self.result['content']=f'✅ <@{TRUSTED}> approved merging #18 and #20 and restarting Elo Bot'
  pulls={18:{'merged':True,'merge_commit_sha':m18,'head':{'sha':h18}},20:{'merged':True,'merge_commit_sha':REV,'head':{'sha':h20}}}
  shipped=[{'sha':h18},{'sha':m18},{'sha':h20},{'sha':REV}]
  files={'d'*40:[{'filename':'elo_bot/x.py'}]}
  def github(repo,path):
   if path.startswith('/commits/'):return {'files':files[path.split('/')[2]]}
   if path.startswith('/pulls/') and path.endswith('/commits?per_page=100&page=1'):return [{'sha':h18 if '/18/' in path else h20}]
   if path.startswith('/pulls/'):return pulls[int(path.split('/')[2])]
   if path=='/branches/main':return {'commit':{'sha':REV}}
   return {'status':'ahead','merge_base_commit':{'sha':OLD},'total_commits':len(shipped),'commits':list(shipped)}
  scope=M['APPROVAL']['require_only'].__globals__
  with patch.dict(scope,{'github_json':github}):
   self.assertEqual(M['verify_confirmation'](CHANNEL,self.result_id,REV,self.config,self.fetch,running_revision=OLD),(TRUSTED,self.prompt_id))
   shipped.append({'sha':'d'*40})
   with self.assertRaisesRegex(M['Refused'],'other commits would ship'):
    M['verify_confirmation'](CHANNEL,self.result_id,REV,self.config,self.fetch,running_revision=OLD)
   # An unnamed commit that changes only what the bot never loads (CI, tests, docs) ships nothing and needs no approval.
   files['d'*40]=[{'filename':'.github/workflows/python-tests.yml'},{'filename':'tests/integration/conftest.py'},{'filename':'README.md'}]
   self.assertEqual(M['verify_confirmation'](CHANNEL,self.result_id,REV,self.config,self.fetch,running_revision=OLD),(TRUSTED,self.prompt_id))
   for unsafe in ([{'filename':'assets/embeds/information.md'}],[{'filename':'tests/x.py','previous_filename':'elo_bot/x.py'}],[]):
    files['d'*40]=unsafe
    with self.assertRaisesRegex(M['Refused'],'other commits would ship'):
     M['verify_confirmation'](CHANNEL,self.result_id,REV,self.config,self.fetch,running_revision=OLD)
   shipped.pop();pulls[20]['head']['sha']='4'*40
   with self.assertRaisesRegex(M['Refused'],'different head than the approved'):
    M['verify_confirmation'](CHANNEL,self.result_id,REV,self.config,self.fetch,running_revision=OLD)
   # A member the train left out (changed after approval) stays open; the rest still ships, and nothing of it does.
   pulls[20].update(merged=False,merge_commit_sha=None,head={'sha':'4'*40});pulls[18]['merge_commit_sha']=REV
   shipped[:]=[{'sha':h18},{'sha':REV}]
   self.assertEqual(M['verify_confirmation'](CHANNEL,self.result_id,REV,self.config,self.fetch,running_revision=OLD),(TRUSTED,self.prompt_id))
 def test_one_prompt_restarts_once_even_with_another_result_message(self):
  calls=[]
  def run(*args,**kwargs):calls.append(args);return SimpleNamespace(returncode=0)
  with tempfile.TemporaryDirectory() as temp:
   db=Path(temp)/'audit.db'
   request={'action':'restart','channel_id':CHANNEL,'message_id':self.result_id,'revision':REV}
   M['perform'](request,self.config,'/ssh',db,self.fetch,lambda _:dict(self.state,head=REV),run)
   self.result['id']=str(int(self.result_id)+(1<<22))
   with self.assertRaises(M['Refused']):M['perform'](dict(request,message_id=self.result['id']),self.config,'/ssh',db,self.fetch,lambda _:dict(self.state),run)
  self.assertEqual(len(calls),1)

class ReleaseTests(unittest.TestCase):
 def setUp(self):
  self.config={'token':'dummy','owner':OWNER,'trusted':[TRUSTED],'allowed':[CHANNEL]}
  self.message={'id':MESSAGE,'channel_id':CHANNEL,'author':{'id':TRUSTED},'content':'approve restart elobot '+REV,'timestamp':datetime.datetime.now(datetime.timezone.utc).isoformat()}
  self.state={'ok':True,'clean':True,'head':OLD,'tip':REV,'branch':'main','update_on_start':True,'start_file':'main.py','expected_service':True,'active':True,'restart_permission':True}
  self.request={'action':'restart','channel_id':CHANNEL,'message_id':MESSAGE,'revision':REV}
 def fetch(self,path,token):
  if path=='/users/@me':return {'id':'777000000000000001'}
  return dict(self.message) if '/messages/' in path else {'id':CHANNEL,'type':0}
 def test_quoted_restart_never_reaches_the_production_runner(self):
  self.message['content']='> restart the bot '+REV
  calls=[]
  with tempfile.TemporaryDirectory() as temp, self.assertRaises(M['Refused']):
   M['perform'](self.request,self.config,'/ssh',Path(temp)/'audit.db',self.fetch,lambda _:self.state,
                 lambda *a,**k:(calls.append(a) or SimpleNamespace(returncode=0)))
  self.assertEqual(calls,[])
 def test_natural_restart_request_pinned_by_push_time(self):
  pushed=(datetime.datetime.now(datetime.timezone.utc)-datetime.timedelta(minutes=5)).isoformat()
  self.message['content']='ok go ahead and restart the bot'
  activity=lambda repo,branch:[{'after':REV,'timestamp':pushed}]
  self.assertEqual(M['verify_confirmation'](CHANNEL,MESSAGE,REV,self.config,self.fetch,activity=activity),(TRUSTED,None))
  self.message['content']='nice'
  with self.assertRaises(M['Refused']):M['verify_confirmation'](CHANNEL,MESSAGE,REV,self.config,self.fetch,activity=activity)
  self.message['content']='restart it'
  later=lambda repo,branch:[{'after':REV,'timestamp':datetime.datetime.now(datetime.timezone.utc).isoformat()}]
  with self.assertRaises(M['Refused']):M['verify_confirmation'](CHANNEL,MESSAGE,REV,self.config,self.fetch,activity=later)
 def test_fresh_reply_to_expired_restart_prompt_cannot_ship_a_new_head(self):
  self.message['content']='do it'
  self.message['referenced_message']={'author':{'id':BOT,'bot':True},
                                     'content':'Restart Elo Bot on `aaaaaaa`?\n⌛ Expired'}
  activity=lambda repo,branch:[{'after':REV,'timestamp':(datetime.datetime.now(datetime.timezone.utc)-datetime.timedelta(minutes=5)).isoformat()}]
  self.assertEqual(M['verify_confirmation'](CHANNEL,MESSAGE,REV,self.config,self.fetch,activity=activity),(TRUSTED,None))
  with self.assertRaises(M['Refused']):
   M['verify_confirmation'](CHANNEL,MESSAGE,'c'*40,self.config,self.fetch,
                            activity=lambda *a:[{'after':'c'*40,'timestamp':activity('','')[0]['timestamp']}])
 def test_trusted_confirmation_and_owner_confirmation(self):
  self.assertEqual(M['verify_confirmation'](CHANNEL,MESSAGE,REV,self.config,self.fetch),(TRUSTED,None))
  self.message['author']={'id':OWNER}
  self.assertEqual(M['verify_confirmation'](CHANNEL,MESSAGE,REV,self.config,self.fetch),(OWNER,None))
 def test_combined_merge_restart_ships_only_the_named_pr_and_reserves_once(self):
  self.message['content']='merge PR #42 and restart the bot'
  self.state['running_revision']=OLD
  calls=[]
  api={
   '/branches/main':{'commit':{'sha':REV}},
   '/pulls/42':{'merged':True,'merge_commit_sha':REV},
   '/pulls/42/commits?per_page=100&page=1':[{'sha':'c'*40}],
   '/commits/'+'d'*40:{'files':[{'filename':'main.py'}]},
   f'/compare/{OLD}...{REV}?per_page=100&page=1':{
    'status':'ahead','merge_base_commit':{'sha':OLD},'total_commits':2,'commits':[{'sha':'c'*40},{'sha':REV}]},
  }
  def github(repo,path):return api[path]
  approval=M['verify_confirmation'].__globals__['APPROVAL']
  with patch.dict(approval['check_revision'].__globals__, {'github_json':github}):
   # The pre-merge message cannot pin the new main push through the old revision check.
   activity=lambda repo,branch:[{'after':REV,'timestamp':(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=1)).isoformat()}]
   self.assertEqual(M['verify_confirmation'](CHANNEL,MESSAGE,REV,self.config,self.fetch,activity=activity,
                    running_revision=OLD),(TRUSTED,None))
   with tempfile.TemporaryDirectory() as temp:
    def run(*a,**k):calls.append(a);return SimpleNamespace(returncode=0)
    result=M['perform'](self.request,self.config,'/ssh',Path(temp)/'audit.db',self.fetch,
                        lambda _:dict(self.state,head=REV),run)
    self.assertEqual(result['status'],'restarted')
    with self.assertRaises(M['Refused']):
     M['perform'](self.request,self.config,'/ssh',Path(temp)/'audit.db',self.fetch,lambda _:self.state,run)
   self.assertEqual(len(calls),1)
   for mutation in ('extra commit','main moved','wrong merge','unmerged','no running revision','merge only'):
    with self.subTest(mutation=mutation):
     changed=json.loads(json.dumps(api))
     text=self.message['content']
     running=OLD
     if mutation=='extra commit':
      changed[f'/compare/{OLD}...{REV}?per_page=100&page=1']['commits'].append({'sha':'d'*40})
      changed[f'/compare/{OLD}...{REV}?per_page=100&page=1']['total_commits']=3
     elif mutation=='main moved':changed['/branches/main']['commit']['sha']='d'*40
     elif mutation=='wrong merge':changed['/pulls/42']['merge_commit_sha']='d'*40
     elif mutation=='unmerged':changed['/pulls/42']['merged']=False
     elif mutation=='no running revision':running=None
     else:self.message['content']='merge PR #42'
     with patch.dict(approval['check_revision'].__globals__, {'github_json':lambda repo,path:changed[path]}):
      with self.assertRaises(M['Refused']):
       M['verify_confirmation'](CHANNEL,MESSAGE,REV,self.config,self.fetch,activity=activity,running_revision=running)
     self.message['content']=text
 def test_rejects_wrong_sender_wrong_revision_and_expired_message(self):
  for change in ('sender','content','age'):
   with self.subTest(change=change):
    original=dict(self.message)
    if change=='sender':self.message['author']={'id':'999999999999999999'}
    elif change=='content':self.message['content']='approve restart elobot '+('c'*40)
    else:self.message['timestamp']=(datetime.datetime.now(datetime.timezone.utc)-datetime.timedelta(hours=13)).isoformat()
    with self.assertRaises(M['Refused']):M['verify_confirmation'](CHANNEL,MESSAGE,REV,self.config,self.fetch)
    self.message=original
 def test_dirty_or_different_revision_blocks_without_restart(self):
  calls=[]
  with tempfile.TemporaryDirectory() as temp:
   for change in ('clean','tip','expected_service','restart_permission'):
    state=dict(self.state);state[change]=False if change!='tip' else 'c'*40
    with self.subTest(change=change),self.assertRaises(M['Refused']):
     M['perform'](self.request,self.config,'/ssh',Path(temp)/'audit.db',self.fetch,lambda _:state,lambda *a,**k:calls.append(a))
   self.assertEqual(calls,[])
 def test_one_confirmation_cannot_restart_twice_and_no_false_login_claim(self):
  calls=[];states=[dict(self.state),dict(self.state,head=REV)]
  def inspect(_):return states.pop(0) if states else dict(self.state)
  def run(*args,**kwargs):calls.append(args);return SimpleNamespace(returncode=0)
  with tempfile.TemporaryDirectory() as temp:
   db=Path(temp)/'audit.db'
   result=M['perform'](self.request,self.config,'/ssh',db,self.fetch,inspect,run)
   self.assertEqual(result['status'],'restarted');self.assertFalse(result['bot_login_verified'])
   with self.assertRaises(M['Refused']):M['perform'](self.request,self.config,'/ssh',db,self.fetch,inspect,run)
   self.assertEqual(len(calls),1)
 def test_uncertain_result_blocks_replay(self):
  def fail(*a,**k):raise TimeoutError()
  with tempfile.TemporaryDirectory() as temp:
   db=Path(temp)/'audit.db'
   result=M['perform'](self.request,self.config,'/ssh',db,self.fetch,lambda _:self.state,fail)
   self.assertEqual(result['status'],'uncertain')
   with self.assertRaises(M['Refused']):M['perform'](self.request,self.config,'/ssh',db,self.fetch,lambda _:self.state,fail)

class RemoteEvidenceTests(unittest.TestCase):
 def test_gateway_probe_matches_resolved_ipv4_and_service_uid(self):
  script=M['REMOTE_INSPECT'].split("try:\n with open",1)[0]
  namespace={}
  exec(script,namespace)
  probe=namespace['gateway_health']
  addresses='162.159.133.234 STREAM gateway.discord.gg\n162.159.134.234 DGRAM\n'
  for sockets,uid,expected in (
   ('0 0 10.0.0.2:42300 162.159.133.234:443 uid:1001 ino:3', '1001', 'connected'),
   ('0 0 10.0.0.2:42300 162.159.133.234:443 uid:1002 ino:3', '1001', 'no_connection'),
   ('0 0 10.0.0.2:42300 162.159.13.234:443 uid:1001 ino:3', '1001', 'no_connection'),
   ('0 0 10.0.0.2:443 162.159.133.234:8443 uid:1001 ino:3', '1001', 'no_connection'),
   ('', '1001', 'no_connection'),
   ('0 0 10.0.0.2:42300 162.159.133.234:443 uid:1001', '', 'unavailable'),
  ):
   with self.subTest(sockets=sockets,uid=uid):
    self.assertEqual(probe(uid,addresses,sockets),expected)

 def probe(self,reflog_time,updater=False,probes=None,show_failure=False):
  def run(argv,**kw):
   if probes and tuple(argv) in probes:
    code,out=probes[tuple(argv)]
    return SimpleNamespace(returncode=code,stdout=out)
   out=''
   if 'status' in argv:out=''
   elif 'rev-parse' in argv:out=REV
   elif 'ls-remote' in argv:out=REV+' refs/heads/main'
   elif 'reflog' in argv:out=REV+' HEAD@{'+str(reflog_time)+'}'
   elif argv[0]=='date':out='200'
   elif argv[0]=='systemctl':
    if show_failure:return SimpleNamespace(returncode=1,stdout='')
    self.assertTrue({'User','InvocationID','MainPID'} <= set(argv))
    out='InvocationID='+'a'*32+'\nUser=elobot\nActiveState=active\nNRestarts=0\nExecMainStartTimestamp=Wed 2026-11-04 16:28:58 UTC\n'
   elif argv[0]=='journalctl':
    entries=[('Logged in as',201000000),(OWNER,202000000),('1212767017917218876',203000000)]
    if updater:entries.insert(0,('[git] Already up to date at '+REV[:7]+'.',200000000))
    if '--reverse' in argv:entries.reverse()
    out='\n'.join(json.dumps({'MESSAGE':text,'__REALTIME_TIMESTAMP':str(stamp)}) for text,stamp in entries)
   return SimpleNamespace(returncode=0,stdout=out)
  output=io.StringIO()
  with patch('subprocess.run',run),patch('builtins.open',lambda *a,**k:io.StringIO('{"repository_branch":"main"}')),redirect_stdout(output):
   exec(M['REMOTE_INSPECT'],{})
  return json.loads(output.getvalue())
 def test_remote_gateway_observation_uses_bounded_readonly_probe_results(self):
  commands={
   ('getent','ahostsv4','gateway.discord.gg'):(0,'162.159.133.234 STREAM gateway.discord.gg\n'),
   ('id','-u','elobot'):(0,'1001\n'),
   ('ss','-tneH','state','established','( dport = :443 )'):(0,'0 0 10.0.0.2:42300 162.159.133.234:443 uid:1001 ino:3\n'),
  }
  self.assertEqual(self.probe(100,probes=commands)['gateway_health'],'connected')
  sockets=('ss','-tneH','state','established','( dport = :443 )')
  self.assertEqual(self.probe(100,probes={**commands,sockets:(0,'')})['gateway_health'],'no_connection')
  self.assertEqual(self.probe(100,probes=commands,show_failure=True)['gateway_health'],'unavailable')
  for command in commands:
   with self.subTest(command=command):
    self.assertEqual(self.probe(100,probes={**commands,command:(1,'')})['gateway_health'],'unavailable')
 def test_login_and_revision_have_separate_evidence(self):
  result=self.probe(100)
  self.assertEqual(result['login_evidence'],'observed')
  self.assertEqual(result['running_revision'],REV)
  self.assertEqual(result['gateway_health'],'unavailable')
 def test_checkout_moved_after_start_is_never_running_revision(self):
  result=self.probe(300)
  self.assertIsNone(result['running_revision'])
  self.assertEqual(result['login_evidence'],'observed')
 def test_updater_record_binds_revision_despite_same_second_reflog(self):
  result=self.probe(200,updater=True)
  self.assertEqual(result['running_revision'],REV)
  self.assertEqual(result['revision_evidence'],'invocation_updater_log')

class BrokerOptimizationTests(unittest.TestCase):
 def setUp(self):
  self.config={'token':'dummy','owner':OWNER,'trusted':[TRUSTED],'allowed':[CHANNEL]}
  self.message={'id':MESSAGE,'channel_id':CHANNEL,'author':{'id':TRUSTED},'content':'approve restart elobot '+REV,'timestamp':datetime.datetime.now(datetime.timezone.utc).isoformat()}
  self.state={'ok':True,'clean':True,'head':OLD,'tip':REV,'branch':'main','update_on_start':True,'start_file':'main.py','expected_service':True,'active':True,'restart_permission':True,'invocation':'a'*32,'phase':'running','login_evidence':'observed','running_revision':REV,'bot_login_verified':True}
 def fetch(self,path,token):
  if path=='/users/@me':return {'id':BOT}
  return dict(self.message) if '/messages/' in path else {'id':CHANNEL,'type':0}
 def test_version_action_never_invokes_remote_inspect(self):
  called=[]
  result=M['perform']({'action':'version'},self.config,'/ssh','/db',inspect=lambda _:called.append(1))
  self.assertEqual(result,{'broker_version':M['broker_version']()})
  self.assertEqual(called,[])
 def test_wait_action_inspects_only_on_transition_and_validates_inputs(self):
  inspects=[]
  pending=M['perform']({'action':'wait','invocation':'a'*32,'seconds':10},self.config,'/ssh','/db',
                       inspect=lambda _:inspects.append(1) or self.state,
                       waiter=lambda s,inv,sec:{'ok':True,'readiness':'pending','invocation':inv,'phase':'running','active':True})
  self.assertEqual(pending['readiness'],'pending')
  self.assertEqual(inspects,[])
  ready=M['perform']({'action':'wait','invocation':'a'*32,'seconds':10},self.config,'/ssh','/db',
                     inspect=lambda _:inspects.append(1) or self.state,
                     waiter=lambda s,inv,sec:{'ok':True,'readiness':'login_observed','invocation':inv,'phase':'running','active':True})
  self.assertEqual(ready['readiness'],'login_observed')
  self.assertEqual(len(inspects),1)
  self.assertEqual(ready['observation']['running_revision'],REV)
  for bad in ({'action':'wait','seconds':31},{'action':'wait','seconds':True},{'action':'wait','invocation':'bad space'}):
   with self.subTest(bad=bad),self.assertRaises(M['Refused']):
    M['perform'](bad,self.config,'/ssh','/db')
 def test_concurrent_inspect_does_not_wait_while_duplicate_restart_is_refused(self):
  import threading
  started,release=threading.Event(),threading.Event()
  def slow_restart(*args,**kwargs):
   started.set();release.wait(5)
   return SimpleNamespace(returncode=0)
  with tempfile.TemporaryDirectory() as temp:
   db=Path(temp)/'audit.db'
   req={'action':'restart','channel_id':CHANNEL,'message_id':MESSAGE,'revision':REV}
   box={}
   worker=threading.Thread(target=lambda:box.setdefault('res',M['perform'](req,self.config,'/ssh',db,self.fetch,lambda _:dict(self.state,head=REV),slow_restart)))
   worker.start()
   self.assertTrue(started.wait(5))
   try:
    inspected=M['perform']({'action':'inspect'},self.config,'/ssh',db,inspect=lambda _:dict(self.state))
    self.assertEqual(inspected['head'],OLD)
    with self.assertRaisesRegex(M['Refused'],'already in progress'):
     M['perform']({**req,'message_id':'999999999999999999'},self.config,'/ssh',db,self.fetch,lambda _:dict(self.state),slow_restart)
   finally:
    release.set();worker.join(5)
   self.assertEqual(box['res']['status'],'restarted')
 def test_ssh_readonly_recovers_from_mux_255_while_restart_never_uses_mux_or_retries(self):
  seen=[]
  def mux_flaky(argv,**kw):
   seen.append(argv)
   if len(seen)==1:return SimpleNamespace(returncode=255,stdout='')
   return SimpleNamespace(returncode=0,stdout=json.dumps({'ok':True,'head':REV}))
  out=M['inspect_remote']('/ssh',runner=mux_flaky)
  self.assertEqual(out['head'],REV)
  self.assertEqual(len(seen),2)
  self.assertIn('ControlMaster=auto',seen[0])
  self.assertIn('ControlMaster=no',seen[1])
  restart_calls=[]
  def fail_255(argv,**kw):
   restart_calls.append(argv);return SimpleNamespace(returncode=255,stdout='')
  with tempfile.TemporaryDirectory() as temp:
   res=M['perform']({'action':'restart','channel_id':CHANNEL,'message_id':MESSAGE,'revision':REV},
                    self.config,'/ssh',Path(temp)/'audit.db',self.fetch,lambda _:self.state,fail_255)
  self.assertEqual(res['status'],'uncertain')
  self.assertEqual(len(restart_calls),1)
  self.assertIn('ControlMaster=no',restart_calls[0])
 def test_restart_verifies_confirmation_once_and_train_fetches_each_pull_once(self):
  fetch_calls=[]
  def counting_fetch(path,token):
   fetch_calls.append(path);return self.fetch(path,token)
  with tempfile.TemporaryDirectory() as temp:
   M['perform']({'action':'restart','channel_id':CHANNEL,'message_id':MESSAGE,'revision':REV},
                self.config,'/ssh',Path(temp)/'audit.db',counting_fetch,lambda _:dict(self.state,head=REV),
                lambda *a,**k:SimpleNamespace(returncode=0))
  self.assertEqual(fetch_calls.count('/channels/'+CHANNEL+'/messages/'+MESSAGE),1)
  pull_calls=[]
  h18='1'*40
  def github(repo,path):
   if path.startswith('/pulls/') and '/commits' not in path:pull_calls.append(path);return {'merged':True,'merge_commit_sha':REV,'head':{'sha':h18}}
   if path.endswith('/commits?per_page=100&page=1'):return [{'sha':h18}]
   if path=='/branches/main':return {'commit':{'sha':REV}}
   return {'status':'ahead','merge_base_commit':{'sha':OLD},'total_commits':2,'commits':[{'sha':h18},{'sha':REV}]}
  with patch.dict(M['APPROVAL']['require_only'].__globals__,{'github_json':github}):
   M['APPROVAL']['require_train_subset']({18:h18[:7]},REV,'o/r',OLD)
  self.assertEqual(pull_calls,['/pulls/18'])
 def test_github_token_header_and_config_validation(self):
  seen_headers=[]
  class FakeResp:
   def __enter__(self):return self
   def __exit__(self,*a):return False
   def read(self):return b'{}'
  def fake_urlopen(req,timeout=12):
   seen_headers.append(dict(req.header_items()));return FakeResp()
  with patch('urllib.request.urlopen',fake_urlopen):
   with M['APPROVAL']['with_github_token']('ghp_secret'):
    M['APPROVAL']['github_json']('o/r','/branches/main')
   M['APPROVAL']['github_json']('o/r','/branches/main')
  self.assertEqual(seen_headers[0].get('Authorization'),'Bearer ghp_secret')
  self.assertNotIn('Authorization',seen_headers[1])
  # Empty wait invocation normalizes to None, and whitespace inside github_token is refused.
  waited=M['perform']({'action':'wait','invocation':'','seconds':1},self.config,'/ssh','/db',
                      waiter=lambda _s,inv,sec:{'ok':True,'readiness':'pending','invocation':inv,'phase':'updating','active':False})
  self.assertEqual(waited['readiness'],'pending')
  with tempfile.TemporaryDirectory() as temp:
   cfg_path=Path(temp)/'auth.json'
   cfg_path.write_text(json.dumps({**self.config,'github_token':'ghp_bad\r\nX-Injected: 1'}))
   cfg_path.chmod(0o640)
   with patch.object(Path,'lstat',return_value=SimpleNamespace(st_mode=0o100640,st_uid=0)):
    with self.assertRaises(M['Refused']):
     M['load_config'](cfg_path)

if __name__=='__main__':unittest.main()
