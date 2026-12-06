import hermetic  # noqa: F401  # must precede anything that reads HOME or PATH
import datetime,runpy,unittest,os,json,sqlite3,tempfile,sys
from unittest.mock import patch
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path
m=runpy.run_path(str(Path(__file__).resolve().parent.parent/'scripts/release-check.py'))
def stamp(minutes_ago=1): return (datetime.datetime.now(datetime.timezone.utc)-datetime.timedelta(minutes=minutes_ago)).isoformat()
class ReleaseCheckTests(unittest.TestCase):
 def setUp(self):
  self.sha='a'*40; self.target='jamestesting0/elo-bot#42'; self.text='yep merge #42 please'
  self.payload={'author_id':'42','channel_id':'50','message_id':'60','content':self.text}
  self.live={'id':'60','channel_id':'50','author':{'id':'42','bot':False},'content':self.text,'timestamp':stamp()}
 def check(self,**kw):
  args=dict(payload=self.payload,live=self.live,action='merge',target=self.target,revision=self.sha,owner='1',trusted={'42'},channel_ok=True,is_dm=False,bot_id='7'); args.update(kw); return m['verify'](**args)
 def test_natural_approval_from_current_approver(self): self.assertEqual(self.check(),'42')
 def test_revoked_sender_and_wrong_target_refused(self):
  with self.assertRaises(m['Refused']): self.check(trusted=set())
  with self.assertRaises(m['Refused']): self.check(target='jamestesting0/elo-bot#43')
 def test_edited_unrelated_stale_and_bot_messages_refused(self):
  self.live['content']='yep merge #42 and also #43'
  with self.assertRaises(m['Refused']): self.check()
  self.payload['content']=self.live['content']='lol'
  with self.assertRaises(m['Refused']): self.check()
  self.payload['content']=self.live['content']=self.text; self.live['timestamp']=stamp(721)
  with self.assertRaises(m['Refused']): self.check()
  self.live['timestamp']=stamp(); self.live['author']['bot']=True
  with self.assertRaises(m['Refused']): self.check()
 def test_link_approval_matches_by_fingerprint_not_rewritten_text(self):
  import hashlib
  raw='merge https://github.com/jamestesting0/elo-bot/pull/42 please'
  self.live['content']=raw
  self.payload['content']='merge jamestesting0/elo-bot#42 (pull request) please'
  self.payload['discord_origin']={'content_sha256':hashlib.sha256(raw.encode()).hexdigest()}
  self.assertEqual(self.check(),'42')
  self.live['content']=raw+' and #43'
  with self.assertRaises(m['Refused']): self.check()
 def test_yes_reply_to_helio_question_is_an_approval(self):
  self.payload['content']=self.live['content']='yes'
  self.live['referenced_message']={'content':'Merge jamestesting0/elo-bot#42 (head aaaaaaa)?','author':{'id':'7'}}
  self.assertEqual(self.check(),'42')
 def test_owner_requires_permitted_location(self):
  with self.assertRaises(m['Refused']): self.check(owner='42',channel_ok=False)
  self.assertEqual(self.check(owner='42',channel_ok=True),'42')
def snowflake(minutes_ago): return str(int(((datetime.datetime.now(datetime.timezone.utc)-datetime.timedelta(minutes=minutes_ago)).timestamp()*1000-1420070400000))<<22)
class AcceptedWorkSourceTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
  self.base=Path(self.tmp.name);(self.base/'trusted-users').write_text('42')
  with sqlite3.connect(self.base/'discord-delivery.sqlite') as db:
   db.execute('CREATE TABLE delivery(stream TEXT,id TEXT,payload TEXT)')
   db.execute('CREATE TABLE acceptance(stream TEXT,id TEXT)')
   db.execute("INSERT INTO delivery VALUES('inbound','60',NULL)")
   db.execute("INSERT INTO acceptance VALUES('inbound','60')")
  self.live={'id':'60','channel_id':'50','author':{'id':'42'},'content':'implement #42 what was the checker?',
             'timestamp':stamp(8*24*60),'edited_timestamp':None}
  def api(path,token):
   if path=='/users/@me':return {'id':'7'}
   if '/messages/' in path:return dict(self.live)
   return {'id':'50','type':0}
  self.env=patch.dict(os.environ,{'DORI_DISCORD_TOKEN':'fake','DORI_DISCORD_OWNER_ID':'1','DORI_DISCORD_ALLOWED':'50'})
  self.globals=patch.dict(m['load'].__globals__,{'BASE':self.base,'STATE':self.base,'api':api})
  self.env.start();self.globals.start()
  self.addCleanup(self.env.stop);self.addCleanup(self.globals.stop)
 def test_acknowledged_accepted_work_survives_elapsed_time_but_never_becomes_release_approval(self):
  source=m['load']('60','50')
  self.assertEqual(m['verify'](**source,action='work',target='jamestesting0/elo-bot#42',revision='-'),'42')
  with self.assertRaises(m['Refused']):m['load']('60')
 def test_unaccepted_and_edited_legacy_sources_cannot_be_reconstructed(self):
  self.live['edited_timestamp']=stamp()
  with self.assertRaises(m['Refused']):m['load']('60','50')
  self.live['edited_timestamp']=None
  with sqlite3.connect(self.base/'discord-delivery.sqlite') as db:db.execute('DELETE FROM acceptance')
  with self.assertRaises(m['Refused']):m['load']('60','50')
 def test_recorded_fingerprint_rechecks_changed_content_and_current_trust_after_ack(self):
  import hashlib
  fingerprint=hashlib.sha256(self.live['content'].encode()).hexdigest()
  self.live['edited_timestamp']=stamp()
  source=m['load']('60','50',fingerprint)
  self.assertEqual(m['verify_source'](source['payload'],source['live'],'1',{'42'},True),'42')
  self.live['content']='cancel the work'
  source=m['load']('60','50',fingerprint)
  with self.assertRaises(m['Refused']):m['verify_source'](source['payload'],source['live'],'1',{'42'},True)
  with self.assertRaises(m['Refused']):m['verify_source'](source['payload'],source['live'],'1',set(),True)

class ButtonConfirmationTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
  self.base=Path(self.tmp.name); self.state=self.base/'state'; self.state.mkdir(); (self.base/'trusted-users').write_text('42')
  self.sha='a'*40; self.target='jamestesting0/elo-bot#42'; self.pid='0'*19+'1'
  self.prompt={'id':snowflake(3),'channel_id':'50','author':{'id':'7','bot':True},'content':'Merge #42 · `aaaaaaa`?'}
  click=snowflake(2)
  self.result={'id':str(int(click)+(1<<22)),'channel_id':'50','author':{'id':'7','bot':True},'webhook_id':'7','content':'✅ <@42> confirmed merge #42 · `aaaaaaa`',
   'interaction_metadata':{'id':click,'type':3,'user':{'id':'42','username':'staff'},'interacted_message_id':self.prompt['id']}}
  self.row={'id':self.pid,'kind':'confirm','action':'merge','target':self.target,'revision':self.sha,'status':'confirmed','channel_id':'50',
   'message_id':self.prompt['id'],'result_message_id':self.result['id']}
  self.pr={'state':'OPEN','headRefOid':self.sha,'headRefName':'fix','baseRefName':'main','body':'',
   'mergeable':'MERGEABLE','mergeStateStatus':'CLEAN',
   'statusCheckRollup':[{'name':'Unit tests','status':'COMPLETED','conclusion':'SUCCESS'}]}
  self.base_sha='b'*40
  self.common=self.base_sha
 def run_cli(self,*extra):
  db=sqlite3.connect(self.state/'discord-prompts.sqlite'); db.execute('DROP TABLE IF EXISTS prompts')
  db.execute('CREATE TABLE prompts('+','.join(self.row)+')'); db.execute('INSERT INTO prompts VALUES('+','.join('?'*len(self.row))+')',tuple(self.row.values())); db.commit(); db.close()
  def api(path,token):
   if path=='/users/@me': return {'id':'7'}
   if path.endswith('/'+self.prompt['id']): return json.loads(json.dumps(self.prompt))
   if '/messages/' in path: return json.loads(json.dumps(self.result))
   return {'id':'50','type':0}
  def run(argv,**kw):
   class R: returncode=0; stdout=json.dumps(self.pr)
   if argv[:2]==['gh','api']:
    R.stdout=self.base_sha if '/branches/' in argv[2] else self.common
   return R()
  g=m['main'].__globals__; env={'DORI_DISCORD_TOKEN':'fake','DORI_DISCORD_OWNER_ID':'1','DORI_DISCORD_ALLOWED':'50'}
  argv=['release-check',*(extra or ('--confirmation',self.pid)),'--action','merge','--target',self.target,'--revision',self.sha]
  out,err=StringIO(),StringIO()
  with patch.dict(os.environ,env),patch.dict(g,{'BASE':self.base,'STATE':self.state,'api':api}),patch.object(sys,'argv',argv),patch.object(g['subprocess'],'run',run),redirect_stdout(out),redirect_stderr(err):
   return m['main'](),out.getvalue()+err.getvalue()
 def test_a_recorded_click_by_a_trusted_user_is_valid(self):
  code,out=self.run_cli()
  self.assertEqual(code,0,out); self.assertIn('APPROVAL_VALID action=merge',out); self.assertIn('sender=42',out); self.assertIn(f'helio confirm use {self.pid}',out)
 def test_unconfirmed_mismatched_or_untrusted_clicks_are_refused(self):
  cases={'cancelled':lambda:self.row.update(status='cancelled'),'used':lambda:self.row.update(status='used'),
   'other target':lambda:self.row.update(target='jamestesting0/elo-bot#43'),
   'untrusted':lambda:(self.result['interaction_metadata']['user'].update(id='5'),self.result.update(content='✅ <@5> confirmed merge #42 · `aaaaaaa`')),
   'other channel':lambda:self.row.update(channel_id='51'),
   'head moved':lambda:self.pr.update(headRefOid='b'*40)}
  for name,change in cases.items():
   with self.subTest(name):
    self.setUp(); change(); code,out=self.run_cli()
    self.assertEqual(code,2,out); self.assertIn('APPROVAL_REFUSED',out)
 def test_preflight_checks_github_without_any_approval(self):
  code,out=self.run_cli('--preflight'); self.assertEqual(code,0,out); self.assertIn('PREFLIGHT_OK',out)
  self.pr['state']='MERGED'; code,out=self.run_cli('--preflight'); self.assertEqual(code,4); self.assertIn('RELEASE_ALREADY_MERGED',out)
 def test_green_head_checks_do_not_override_merge_conflicts_or_unknown_readiness(self):
  for mergeable,status in [('CONFLICTING','DIRTY'),('UNKNOWN','UNKNOWN'),('MERGEABLE','BEHIND'),('MERGEABLE','BLOCKED')]:
   with self.subTest(mergeable=mergeable,status=status):
    self.pr.update(mergeable=mergeable,mergeStateStatus=status)
    code,out=self.run_cli('--preflight')
    self.assertEqual(code,2,out)
    self.assertNotIn('PREFLIGHT_OK',out)
 def test_clean_merge_status_cannot_hide_a_head_behind_the_current_base(self):
  self.common='c'*40
  code,out=self.run_cli('--preflight')
  self.assertEqual(code,2,out)
  self.assertNotIn('PREFLIGHT_OK',out)
class ReleaseCliTests(unittest.TestCase):
 def test_fresh_reply_to_expired_release_prompt_keeps_its_pinned_revision(self):
  sha='a'*40;changed='c'*40
  g=m['main'].__globals__
  for action in ('merge','restart'):
   with self.subTest(action=action),tempfile.TemporaryDirectory() as temp:
    target='jamestesting0/elo-bot#42' if action=='merge' else 'elobot'
    prompt='Merge #42 · `aaaaaaa`?' if action=='merge' else 'Restart Elo Bot on `aaaaaaa`?'
    live={'id':'60','channel_id':'50','author':{'id':'42'},'content':'yes','timestamp':stamp(1),
          'referenced_message':{'id':snowflake(800),'author':{'id':'7','bot':True},
                                'content':prompt+'\n⌛ Expired'}}
    payload={'author_id':'42','channel_id':'50','message_id':'60','content':'yes'}
    loaded=dict(payload=payload,live=live,owner='1',trusted={'42'},channel_ok=True,is_dm=False,bot_id='7')
    with sqlite3.connect(Path(temp)/'discord-delivery.sqlite') as db:db.execute('CREATE TABLE delivery(id TEXT)')
    argv=['release-check','--message','60','--action',action,'--target',target,'--revision',sha]
    current=[sha]
    def pr_view(*a):
     return {'state':'OPEN','headRefOid':current[0],'headRefName':'fix','baseRefName':'main','mergeable':'MERGEABLE','mergeStateStatus':'CLEAN','statusCheckRollup':[
      {'name':'unit','status':'COMPLETED','conclusion':'SUCCESS'}]}
    def read_base(argv,**kwargs):
     class R:
      returncode=0
      stdout='b'*40
     return R()
    approval=g['APPROVAL']['check_revision'].__globals__
    # A newer main/branch push happened before the reply; the old prompt still pins its old SHA.
    activity=lambda *a:[{'after':current[0],'timestamp':stamp(5)}]
    with patch.dict(g,{'STATE':Path(temp),'load':lambda _:loaded,'pr_view':pr_view}),patch.object(g['subprocess'],'run',read_base),patch.object(sys,'argv',argv),patch.dict(
     approval,{'github_activity':activity}):
     original=approval['check_revision'].__defaults__
     approval['check_revision'].__defaults__=(activity,*original[1:])
     try:
      out=StringIO()
      with redirect_stdout(out),redirect_stderr(out):self.assertEqual(m['main'](),0,out.getvalue())
      current[0]=changed
      argv[-1]=changed
      out=StringIO()
      with redirect_stdout(out),redirect_stderr(out):self.assertEqual(m['main'](),2,out.getvalue())
     finally:approval['check_revision'].__defaults__=original

 def test_combined_restart_uses_broker_running_revision_and_github_coverage(self):
  revision='a'*40;running='b'*40
  text='merge PR #42 and restart the bot'
  live={'id':'60','channel_id':'50','author':{'id':'42'},'content':text,'timestamp':stamp(660)}
  payload={'author_id':'42','channel_id':'50','message_id':'60','content':text}
  loaded=dict(payload=payload,live=live,owner='1',trusted={'42'},channel_ok=True,is_dm=False,bot_id='7')
  api={'/branches/main':{'commit':{'sha':revision}},'/pulls/42':{'merged':True,'merge_commit_sha':revision},
       '/pulls/42/commits?per_page=100&page=1':[],
       f'/compare/{running}...{revision}?per_page=100&page=1':{'status':'ahead','merge_base_commit':{'sha':running},
        'total_commits':1,'commits':[{'sha':revision}]}}
  g=m['main'].__globals__
  with tempfile.TemporaryDirectory() as temp:
   with sqlite3.connect(Path(temp)/'discord-delivery.sqlite') as db:
    db.execute('CREATE TABLE delivery(id TEXT)')
   argv=['release-check','--message','60','--action','restart','--target','elobot','--revision',revision]
   with patch.dict(g,{'STATE':Path(temp),'load':lambda _:loaded,'release_gate':lambda *a:'main',
                      'running_revision':lambda:running}),patch.object(sys,'argv',argv),patch.dict(
                      g['APPROVAL']['check_revision'].__globals__,{'github_json':lambda repo,path:api[path]}):
    out=StringIO()
    with redirect_stdout(out),redirect_stderr(out):self.assertEqual(m['main'](),0,out.getvalue())
    self.assertIn('APPROVAL_VALID action=restart',out.getvalue())
    api['/branches/main']['commit']['sha']='d'*40
    out=StringIO()
    with redirect_stdout(out),redirect_stderr(out):self.assertEqual(m['main'](),2,out.getvalue())
    self.assertIn('ask',out.getvalue().lower())

 def test_pending_approval_must_match_live_message_head_and_checks(self):
  with tempfile.TemporaryDirectory() as tmp:
   base=Path(tmp); state=base/'state'; state.mkdir(); (base/'trusted-users').write_text('42'); (base/'release-approvers').write_text('42')
   sha='a'*40; target='jamestesting0/elo-bot#42'; text=f'merge #42 at {sha[:7]}'
   payload={'author_id':'42','channel_id':'50','message_id':'60','content':text}
   db=sqlite3.connect(state/'discord-delivery.sqlite'); db.execute('CREATE TABLE delivery(stream TEXT,id TEXT,payload TEXT)'); db.execute('INSERT INTO delivery VALUES(?,?,?)',('inbound','60',json.dumps(payload))); db.commit(); db.close()
   live={'id':'60','channel_id':'50','author':{'id':'42','bot':False},'content':text,'timestamp':stamp()}
   def api(path,token): return {'id':'7'} if path=='/users/@me' else live if '/messages/' in path else {'id':'50','type':0}
   def run(argv,**kw):
    class R: returncode=0; stdout=json.dumps({'state':'OPEN','headRefOid':sha,'headRefName':'fix','baseRefName':'main','mergeable':'MERGEABLE','mergeStateStatus':'CLEAN',
     'statusCheckRollup':[{'__typename':'CheckRun','name':'Unit tests','status':'COMPLETED','conclusion':'SUCCESS'}]})
    if argv[:2]==['gh','api']:
     R.stdout='b'*40
    return R()
   g=m['main'].__globals__; env={'DORI_DISCORD_TOKEN':'fake','DORI_DISCORD_OWNER_ID':'1','DORI_DISCORD_ALLOWED':'50'}
   argv=['release-check','--message','60','--action','merge','--target',target,'--revision',sha]
   with patch.dict(os.environ,env),patch.dict(g,{'BASE':base,'STATE':state,'api':api}),patch.object(sys,'argv',argv),patch.object(g['subprocess'],'run',run),redirect_stdout(StringIO()):
    self.assertEqual(m['main'](),0)
    live['content']='changed'
    with redirect_stderr(StringIO()): self.assertEqual(m['main'](),2)
    live['content']=text; live['timestamp']=stamp(120)
    def merged(argv,**kw):
     result=run(argv,**kw); result.stdout=json.dumps({'state':'MERGED','headRefOid':sha})
     return result
    output=StringIO()
    with patch.object(g['subprocess'],'run',merged),redirect_stdout(output):
     self.assertEqual(m['main'](),4)
    self.assertIn('RELEASE_ALREADY_MERGED',output.getvalue())
    self.assertIn('no merge or fresh approval',output.getvalue())
class PullRequestStateTests(unittest.TestCase):
 def run_results(self,*results):
  calls=[]
  def run(argv,**kw):
   calls.append(argv); r=results[len(calls)-1]
   if isinstance(r,Exception): raise r
   return r
  return run,calls
 def result(self,code,out='',err=''):
  class R: pass
  r=R(); r.returncode=code; r.stdout=out; r.stderr=err; return r
 def test_one_transient_failure_is_retried_and_the_view_includes_checks(self):
  ok=self.result(0,json.dumps({'state':'OPEN','statusCheckRollup':[]}))
  run,calls=self.run_results(self.result(1,err='HTTP 502: Bad Gateway'),ok)
  self.assertEqual(m['pr_view']('o/r','6',run=run,sleep=lambda s:None)['state'],'OPEN')
  self.assertEqual(len(calls),2); self.assertIn('statusCheckRollup',calls[0][-1])
 def test_two_failures_report_ghs_own_reason(self):
  run,_=self.run_results(self.result(1,err='HTTP 502: Bad Gateway'),m['subprocess'].TimeoutExpired('gh',30))
  with self.assertRaisesRegex(m['Refused'],'after one retry: gh timed out'): m['pr_view']('o/r','6',run=run,sleep=lambda s:None)
  run,_=self.run_results(self.result(1,err='HTTP 502: Bad Gateway'),self.result(1,err='HTTP 401: Bad credentials'))
  with self.assertRaisesRegex(m['Refused'],'Bad credentials'): m['pr_view']('o/r','6',run=run,sleep=lambda s:None)
 def discord(self,*outcomes):
  calls=[]; waits=[]; outcomes=list(outcomes)
  class Response:
   def __init__(self,body): self.body=body
   def __enter__(self): return self
   def __exit__(self,*a): return False
   def read(self,*a): return self.body
  def urlopen(req,timeout):
   calls.append(req.full_url); outcome=outcomes.pop(0)
   if isinstance(outcome,Exception): raise outcome
   return Response(outcome)
  return urlopen,calls,waits
 def http_error(self,code,headers=None):
  import email.message,urllib.error
  h=email.message.Message()
  for k,v in (headers or {}).items(): h[k]=v
  return urllib.error.HTTPError('https://discord.com/api/v10/x',code,'error',h,None)
 def test_discord_reads_retry_transient_failures(self):
  import urllib.error
  # One dropped connection or Discord hiccup must not fail a PR submit: the 2026-12-06 incident.
  for first in (urllib.error.URLError('timed out'),TimeoutError('read timed out'),self.http_error(503),self.http_error(429,{'Retry-After':'2.5'})):
   with self.subTest(first=repr(first)):
    urlopen,calls,waits=self.discord(first,b'{"id":"7"}')
    self.assertEqual(m['api']('/users/@me','t',urlopen=urlopen,sleep=waits.append),{'id':'7'})
    self.assertEqual(len(calls),2)
  for header,wait in (('2.5',2.5),('600',10),('nan',1),('soon',1)):
   with self.subTest(header=header):
    urlopen,calls,waits=self.discord(self.http_error(429,{'Retry-After':header}),b'{}')
    m['api']('/users/@me','t',urlopen=urlopen,sleep=waits.append); self.assertEqual(waits,[wait])
  self.assertEqual(m['retry_after']('Thu, 01 Jan 2099 00:00:06 GMT',1,now=4070908800),6)
 def test_discord_reads_report_a_definite_answer_at_once_and_persistent_outages_by_cause(self):
  import urllib.error
  urlopen,calls,_=self.discord(self.http_error(404))
  with self.assertRaisesRegex(m['Refused'],'Discord verification failed: HTTP 404 on /channels/5/messages/6'):
   m['api']('/channels/5/messages/6','t',urlopen=urlopen,sleep=lambda s:None)
  self.assertEqual(len(calls),1)
  urlopen,calls,_=self.discord(*[urllib.error.URLError('Temporary failure in name resolution')]*3)
  with self.assertRaisesRegex(m['Refused'],'Discord unreachable after 3 attempts.*name resolution.*try again'):
   m['api']('/users/@me','t',urlopen=urlopen,sleep=lambda s:None)
  self.assertEqual(len(calls),3)
 def test_check_results_name_what_blocks_the_merge(self):
  run=lambda name,status='COMPLETED',conclusion='SUCCESS':{'__typename':'CheckRun','name':name,'status':status,'conclusion':conclusion}
  m['require_passing']([run('Unit tests'),run('Lint',conclusion='SKIPPED'),{'__typename':'StatusContext','context':'ci/legacy','state':'SUCCESS'}])
  for rollup,reason in (([run('Unit tests'),run('Integration tests',conclusion='FAILURE')],'failing: Integration tests=FAILURE'),
                        ([run('Unit tests',status='IN_PROGRESS',conclusion='')],'still running: Unit tests'),
                        ([{'__typename':'StatusContext','context':'ci/legacy','state':'ERROR'}],'failing: ci/legacy=ERROR'),
                        ([run('Lint',conclusion='SKIPPED')],'no passing check'),([],'no passing check')):
   with self.subTest(reason=reason),self.assertRaisesRegex(m['Refused'],reason): m['require_passing'](rollup)
if __name__=='__main__': unittest.main()
