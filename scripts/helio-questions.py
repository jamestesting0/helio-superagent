#!/usr/bin/env python3
"""Persist task questions, deliver them to Discord, and watch for answers."""
from __future__ import annotations
import argparse, hashlib, json, os, re, runpy, sqlite3, subprocess, sys, time, urllib.error, urllib.request, uuid
from pathlib import Path
from datetime import datetime

BASE='https://discord.com/api/v10'
QUESTION_TTL_MS=72*3600*1000
ID=re.compile(r'^[0-9]{1,30}$'); LANE=re.compile(r'^[a-z0-9][a-z0-9._-]{1,60}$')
STATE=Path(os.environ.get('DORI_STATE_DIR',''))
TOKEN=os.environ.get('DORI_DISCORD_TOKEN','')
OWNER=os.environ.get('DORI_DISCORD_OWNER_ID','')
ALLOWED=set(x.strip() for x in os.environ.get('DORI_DISCORD_ALLOWED','').split(',') if x.strip())
STAFF=os.environ.get('HELIO_STAFF_CHAT','').strip()
POLICY=runpy.run_path(str(Path(__file__).with_name('helio_runtime_policy.py')))

def trusted_now():
 return {x.strip() for x in POLICY['values'](os.environ).get('DORI_DISCORD_TRUSTED_IDS','').split(',') if ID.fullmatch(x.strip())}

def may_answer(row,author):
 # Staff questions accept the owner or anyone trusted at the moment they answer.
 if row['audience']=='staff':return author==OWNER or author in trusted_now()
 # Asked in the requester's conversation, for a choice only the owner or a trusted user may make (live beta): anyone
 # trusted now settles it, the requester included while they still are.
 if row['audience']=='conversation':return author==OWNER or author in trusted_now()
 return author==OWNER or (row['audience']=='thread' and author==row['recipient'])

def clear_blockers(id,lane):
 # A work blocker recorded with this question clears once its answer is handled; unblock rechecks who answered.
 path=next((p for p in (STATE/'lanes'/f'{lane}.json',STATE/'lanes'/'archive'/f'{lane}.json') if p.is_file() and not p.is_symlink()),None)
 job=re.fullmatch(r'issue-(\d+)',json.loads(path.read_text()).get('job') or '') if path else None
 if not job:return []
 here=Path(__file__).resolve().parent
 p=subprocess.run([sys.executable,str(here/'helio-plan.py'),'work','unblock','--issue',job[1],'--question',id,'--named'],capture_output=True,text=True,timeout=300)
 if p.returncode:
  print(f'QUESTION_WARN blocker on issue {job[1]} not cleared: '+(p.stdout+p.stderr).strip().replace(chr(10),' ')[-300:],file=sys.stderr);return []
 return [int(job[1])] if 'changed=true' in p.stdout else []

def db_connect():
 if not STATE.is_absolute():raise ValueError('DORI_STATE_DIR must be an absolute path')
 STATE.mkdir(parents=True,exist_ok=True,mode=0o700);p=STATE/'discord-questions.sqlite'
 if p.is_symlink():raise ValueError('refusing symlinked question database')
 fd=os.open(p,os.O_CREAT|os.O_WRONLY|os.O_NOFOLLOW,0o600);os.close(fd);os.chmod(p,0o600)
 db=sqlite3.connect(p,timeout=10);db.row_factory=sqlite3.Row
 db.execute('PRAGMA busy_timeout=10000');db.execute('PRAGMA journal_mode=WAL')
 db.execute("""CREATE TABLE IF NOT EXISTS questions (
 id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, lane TEXT NOT NULL, audience TEXT NOT NULL,
 recipient TEXT NOT NULL, question TEXT NOT NULL, status TEXT NOT NULL, channel_id TEXT,
 message_id TEXT, answer_id TEXT, answer_author TEXT, answer_role TEXT, answer_scope TEXT,
 answer_text TEXT, error TEXT, updated INTEGER NOT NULL)""")
 present={r[1] for r in db.execute('PRAGMA table_info(questions)')}
 for name,kind in (('options','TEXT'),('components','TEXT'),('answer_source','TEXT'),('announced_at','INTEGER'),
                   ('cleared_at','INTEGER'),('pending_by','TEXT'),('pending_at','INTEGER'),('reminded_at','INTEGER'),
                   ('disposition','TEXT')):
  if name not in present:db.execute(f'ALTER TABLE questions ADD COLUMN {name} {kind}')
 db.commit();return db

def components_for(id,options,allow_other):
 # The button index maps to the stored label; typed answers arrive as replies.
 return [{'type':1,'components':[
  {'type':2,'style':2,'label':label,'custom_id':f'h1:q:{id}:o{i}'} for i,label in enumerate(options)
 ]}] if options else []

def clean_options(options,allow_other):
 options=[o.strip() for o in options or []]
 if options and not 2<=len(options)<=5:raise ValueError('give 2-5 options')
 if any(not 1<=len(o)<=80 for o in options) or len(set(options))!=len(options):raise ValueError('options must be unique and 1-80 characters')
 if not options and not allow_other:raise ValueError('--no-other needs --option choices')
 return options

def request(method,path,body=None):
 if not TOKEN:raise ValueError('DORI_DISCORD_TOKEN is missing')
 data=None if body is None else json.dumps(body).encode()
 req=urllib.request.Request(BASE+path,data=data,method=method,headers={'Authorization':'Bot '+TOKEN,'Content-Type':'application/json','User-Agent':'DiscordBot (https://discord.com, 1.0)'})
 try:
  with urllib.request.urlopen(req,timeout=15) as response:return json.load(response)
 except urllib.error.HTTPError as e:raise DiscordError(e.code) from None

class DiscordError(Exception):
 def __init__(self,status):self.status=status;super().__init__(f'Discord HTTP {status}')

def event(row):
 return {k:row[k] for k in ('id','lane','audience','recipient','question','status','channel_id','message_id','answer_id','answer_author','answer_role','answer_scope','answer_text','error')}

def summary(row: sqlite3.Row) -> str:
 fields={k:row[k] for k in ('id','lane','audience','status','answer_role','answer_scope')}
 fields.update(preview=(row['answer_text'] or row['question'] or row['error'] or '')[:200],read=f"helio question show {row['id']}")
 encoded=json.dumps(fields,ensure_ascii=True,separators=(',',':'))
 while len(encoded)>950:
  fields['preview']=fields['preview'][:-20]
  encoded=json.dumps(fields,ensure_ascii=True,separators=(',',':'))
 return encoded

CUSTODY=re.compile(r'^custody-issue([0-9]+)$')
def close(db: sqlite3.Connection, id: str) -> None:
 """`helio pr phase decide` closes a custody question only after applying its answer."""
 row=db.execute('SELECT * FROM questions WHERE id=?',(id,)).fetchone()
 if not row or not CUSTODY.fullmatch(row['lane']):raise ValueError('not a custody question')
 if row['status']=='done':return
 unposted=row['answer_source']=='component' and row['announced_at'] is None
 write(db,id,'done',row['status'],question='',**({} if unposted else {'answer_text':None}))

def transfer(db: sqlite3.Connection, id: str, lane: str) -> sqlite3.Row:
 """Move an open worker question to its issue's custody lane, so the worker's slot can be released while it waits."""
 if not CUSTODY.fullmatch(lane):raise ValueError('questions transfer only to a custody-issueN lane')
 row=db.execute('SELECT * FROM questions WHERE id=?',(id,)).fetchone()
 if not row:raise ValueError('unknown question')
 if row['lane']!=lane:
  if row['status'] not in ('queued','send_failed','delivery_unknown','sending','awaiting_answer','answered'):
   raise ValueError('only an open question can be transferred')
  db.execute('UPDATE questions SET lane=? WHERE id=? AND lane=?',(lane,id,row['lane']));db.commit()
 return db.execute('SELECT * FROM questions WHERE id=?',(id,)).fetchone()

def poll(db: sqlite3.Connection, lane: str | None, seen: dict[str,tuple[str,int,str]]) -> None:
 pending=0
 for row in db.execute("SELECT * FROM questions WHERE status NOT IN ('done','cancelled') ORDER BY updated,id"):
  if lane and row['lane']!=lane:continue
  if row['status']=='answering':continue
  stuck=row['status']=='sending' and int(time.time()*1000)-row['updated']>30000
  kind='EXPIRED' if row['status']=='expired' else 'ANSWERED' if row['status']=='answered' else 'DELIVERY_ERROR' if row['status'] in ('send_failed','delivery_unknown') or stuck else 'PENDING'
  version=(row['status'],row['updated'],kind)
  if seen.get(row['id'])==version:
   if row['status']=='answered':pending+=1
   continue
  seen[row['id']]=version
  print('QUESTION_'+kind+' '+summary(row),flush=True)
 if pending:
  print(f'QUESTION_PENDING count={pending} status=answered read="helio question list"',flush=True)

def detail(row: sqlite3.Row, offset: int) -> str:
 text=json.dumps(event(row),ensure_ascii=True)
 content=text[offset:offset+6000];next_offset=offset+len(content)
 return json.dumps({'id':row['id'],'status':row['status'],'offset':offset,'content':content,
  'truncated':next_offset<len(text),'read_more':f"helio question show {row['id']} --offset {next_offset}" if next_offset<len(text) else None})

def write(db,id,status,when=None,**values):
 # `when` makes the change conditional on the status just read: a Discord click may claim the question in between.
 fields={'status':status,'updated':int(time.time()*1000),**values}
 changed=db.execute('UPDATE questions SET '+','.join(k+'=?' for k in fields)+' WHERE id=?'+(' AND status=?' if when else ''),
  (*fields.values(),id,*([when] if when else []))).rowcount;db.commit()
 if when and not changed:raise ValueError('question changed while this command ran; inspect it again')

def in_scope(channel,scope):
 # Same boundary as intake (filter.ts insideCategory): a child of the scope category, or a thread in one.
 meta=request('GET',f'/channels/{channel}');parent=meta.get('parent_id') or ''
 if parent==scope:return True
 return meta.get('type') in (10,11,12) and bool(ID.fullmatch(parent)) and request('GET',f'/channels/{parent}').get('parent_id')==scope

def allowed_channel(channel):
 settings=POLICY['values'](os.environ)
 scope=settings.get('DORI_DISCORD_SCOPE_CATEGORY','').strip()
 if not ID.fullmatch(channel) or scope and not in_scope(channel,scope):return False
 allowed=set(filter(None,settings.get('DORI_DISCORD_ALLOWED',','.join(ALLOWED)).split(',')))
 ignored=set(filter(None,settings.get('DORI_DISCORD_IGNORED_CHANNELS','').split(',')))
 current=channel;seen=set();permitted=False
 for _ in range(3):
  if current in ignored:return False
  if not ignored and current in allowed:return True
  if current in allowed:permitted=True
  if not ID.fullmatch(current) or current in seen:return False
  seen.add(current);meta=request('GET',f'/channels/{current}');current=meta.get('parent_id') or ''
  if not current:return permitted
 return permitted and current not in ignored

def channel_for(row):
 if row['audience']=='owner':
  if not ID.fullmatch(OWNER) or row['recipient']!=OWNER:raise ValueError('owner identity not configured')
  dm=request('POST','/users/@me/channels',{'recipient_id':OWNER});channel=str(dm.get('id',''))
 elif row['audience']=='thread':
  lane_path=STATE/'lanes'/f"{row['lane']}.json"
  if lane_path.is_symlink() or not lane_path.is_file():raise ValueError('no registered lane for this question')
  lane=json.loads(lane_path.read_text());channel=str(lane.get('thread','')).removeprefix('discord:')
  if not ID.fullmatch(channel) or not allowed_channel(channel):raise ValueError('lane has no authorized Discord work thread')
 elif row['audience']=='conversation':
  link=runpy.run_path(str(Path(__file__).with_name('helio_obligations.py')))['question_link'](STATE,row['id']) or {}
  channel=str(link.get('channel') or '')
  if not ID.fullmatch(channel):raise ValueError('the question has no conversation to post in')
  meta=request('GET',f'/channels/{channel}')
  ignored=set(filter(None,POLICY['values'](os.environ).get('DORI_DISCORD_IGNORED_CHANNELS','').split(',')))
  # A DM qualifies only as the requester's own DM with Helio, even when its ID is allowlisted; anything else must
  # be an allowed channel.
  if meta.get('type')==1:
   if [str(u.get('id')) for u in meta.get('recipients') or []]!=[row['recipient']] or channel in ignored:
    raise ValueError("a direct message conversation must be the requester's own DM with Helio")
  elif not allowed_channel(channel):raise ValueError('the conversation is not in an allowed channel')
 elif row['audience']=='staff':
  channel=STAFF
  if not ID.fullmatch(channel) or not allowed_channel(channel):raise ValueError('HELIO_STAFF_CHAT is not an allowed channel')
 else:raise ValueError('invalid question audience')
 if not ID.fullmatch(channel):raise ValueError('invalid Discord channel')
 return channel

def answer_policy(origin,author,bot,chain,mentions):
 """(role, scope) for a reply posted in this channel chain, under the policy current now; None if it may not answer."""
 settings=POLICY['values'](os.environ)
 def ids(name,default=''):
  return {x.strip() for x in settings.get(name,default).split(',') if x.strip()}
 allowed,ignored=ids('DORI_DISCORD_ALLOWED',','.join(ALLOWED)),ids('DORI_DISCORD_IGNORED_CHANNELS')
 trusted_ids,trusted_channels,normal_channels,report_channels=(ids(name) for name in
  ('DORI_DISCORD_TRUSTED_IDS','DORI_DISCORD_TRUSTED_CHANNELS','DORI_DISCORD_NORMAL_CHANNELS','DORI_DISCORD_REPORT_CHANNELS'))
 if not ID.fullmatch(OWNER) or not allowed or any(not ID.fullmatch(x) for group in (allowed,ignored,trusted_ids,trusted_channels,normal_channels,report_channels) for x in group):
  return None
 if trusted_channels & normal_channels:
  return None
 if origin['channel_id'] in ignored:  # a DM too: the ignore list is the one channel rule DMs share
  return None
 ancestors={channel_id for channel_id,_ in chain}
 kind=chain[0][1].get('type')
 if origin['guild_id'] is None:
  if kind not in (1,3) or (author!=OWNER and author not in trusted_ids):
   return None
 else:
  if kind not in (0,5,10,11,12,15):
   return None
  if any(channel_id in trusted_channels | normal_channels and channel.get('type') not in (0,5,10,11,12,15) for channel_id,channel in chain[1:]):
   return None
  if not ancestors & allowed or ancestors & ignored:
   return None
  category=settings.get('DORI_DISCORD_SCOPE_CATEGORY','').strip()
  if category and category not in ancestors-{origin['channel_id']}:
   return None
  if ancestors & trusted_channels and ancestors & normal_channels:
   return None
  if not ancestors & trusted_channels and bot not in mentions:
   return None
 role='OWNER_REQUEST' if author==OWNER else 'TRUSTED_REQUEST' if author in trusted_ids else 'STAFF_QUESTION'
 scope='may-request-work' if author==OWNER else 'trusted-pr-merge-restart' if author in trusted_ids else 'may-report-issue' if origin['guild_id'] is not None and ancestors & report_channels else 'answer-only'
 return role,scope

def reconcile_pending(db):
 delivery=STATE/'discord-delivery.sqlite'
 if not delivery.is_file() or delivery.is_symlink():return
 incoming=sqlite3.connect(f'file:{delivery}?mode=ro',uri=True)
 try:
  rows=incoming.execute("SELECT id,payload FROM delivery WHERE stream='inbound' AND payload IS NOT NULL").fetchall()
  accepted={r[0] for r in incoming.execute("SELECT id FROM acceptance WHERE stream='inbound'")} if incoming.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='acceptance'").fetchone() else set()
 finally:incoming.close()
 for delivery_id,raw in rows:
  try:message=json.loads(raw)
  except (ValueError,TypeError):continue
  if not isinstance(message,dict) or message.get('role')=='BOT_BUG_REPORT' or not message.get('reply_to'):continue
  if any(not isinstance(message.get(k),str) or not ID.fullmatch(message[k]) for k in ('message_id','channel_id','author_id','reply_to')):
   continue
  row=db.execute("SELECT * FROM questions WHERE status='awaiting_answer' AND channel_id=? AND message_id=?",(message.get('channel_id'),message.get('reply_to'))).fetchone()
  if not row:continue
  if row['updated']+QUESTION_TTL_MS<=int(time.time()*1000):continue
  author=message.get('author_id')
  if not may_answer(row,author):continue
  if not ID.fullmatch(str(message.get('message_id',''))) or not isinstance(message.get('content'),str):continue
  # Stored roles and channel_policy are historical decisions, not current authority.
  origin=message.get('discord_origin')
  if message.get('preparation_complete') is not True or not isinstance(origin,dict) or type(origin.get('version')) is not int or origin['version']!=1:
   continue
  if delivery_id!=message['message_id'] or any(origin.get(k)!=message.get(k) for k in ('message_id','channel_id','author_id','reply_to')):
   continue
  if any(not isinstance(origin.get(k),str) or not ID.fullmatch(origin[k]) for k in ('message_id','channel_id','author_id','reply_to')):
   continue
  if origin.get('bot') is not False or 'webhook_id' not in origin or origin['webhook_id'] is not None:
   continue
  if 'guild_id' not in origin or (origin['guild_id'] is not None and (not isinstance(origin['guild_id'],str) or not ID.fullmatch(origin['guild_id']))):
   continue
  if 'reply_author_id' not in origin or (origin['reply_author_id'] is not None and (not isinstance(origin['reply_author_id'],str) or not ID.fullmatch(origin['reply_author_id']))):
   continue
  mentions=origin.get('mention_ids')
  if not isinstance(mentions,list) or any(not isinstance(x,str) or not ID.fullmatch(x) for x in mentions):
   continue
  sent_at=message.get('sent_at')
  if not isinstance(sent_at,str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})',sent_at):
   continue
  try:
   timestamp=datetime.fromisoformat(sent_at.replace('Z','+00:00')).timestamp()
   if delivery_id not in accepted and time.time()-timestamp>72*60*60:
    continue
   # Discord facts first. Policy and trust can change during these lookups, so they are decided below, under the
   # write lock, from the policy current then.
   bot=request('GET','/users/@me').get('id')
   if not isinstance(bot,str) or not ID.fullmatch(bot) or author==bot:
    continue
   channel=request('GET',f"/channels/{origin['channel_id']}")
   if channel.get('guild_id')!=origin['guild_id']:
    continue
   chain=[(origin['channel_id'],channel)]
   if origin['guild_id'] is not None:
    for _ in range(2):
     parent=channel.get('parent_id')
     if parent is None:
      break
     if not isinstance(parent,str) or not ID.fullmatch(parent) or parent in dict(chain):
      raise ValueError('unverifiable channel ancestry')
     channel=request('GET',f'/channels/{parent}')
     if channel.get('guild_id')!=origin['guild_id']:
      raise ValueError('channel ancestry changed')
     chain.append((parent,channel))
  except (DiscordError,OSError,TimeoutError):
   print('QUESTION_WARN '+json.dumps({'message_id':delivery_id,'reason':'authorization-unavailable','retained_pending':True}),file=sys.stderr)
   continue
  except ValueError:
   continue
  db.execute('BEGIN IMMEDIATE')
  try:
   decided=answer_policy(origin,author,bot,chain,mentions) if may_answer(row,author) else None
   if decided:
    now=int(time.time()*1000)
    db.execute("UPDATE questions SET status='answered',answer_id=?,answer_author=?,answer_role=?,answer_scope=?,answer_text=?,answer_source='reply',updated=? WHERE id=? AND status='awaiting_answer' AND updated>?",(message['message_id'],author,*decided,message['content'],now,row['id'],now-QUESTION_TTL_MS))
  except OSError:
   print('QUESTION_WARN '+json.dumps({'message_id':delivery_id,'reason':'authorization-unavailable','retained_pending':True}),file=sys.stderr)
  except ValueError:
   pass
  finally:
   db.commit()

TEXT=runpy.run_path(str(Path(__file__).with_name('helio_discord_text.py')))
format_links,clip_links=TEXT['format_links'],TEXT['clip_links']

def send_question(db,id):
 row=db.execute('SELECT * FROM questions WHERE id=?',(id,)).fetchone()
 if not row:raise ValueError('unknown question')
 if row['status'] not in ('queued','send_failed'):raise ValueError('question already sent or delivery uncertain; inspect before retry')
 try:channel=channel_for(row)
 except (DiscordError,ValueError,OSError) as e:
  db.execute("UPDATE questions SET status='send_failed',error=?,updated=? WHERE id=? AND status IN ('queued','send_failed')",(str(e),int(time.time()*1000),id));db.commit()
  return event(db.execute('SELECT * FROM questions WHERE id=?',(id,)).fetchone())
 # Claim once before POST. A crash or timeout is ambiguous: never blindly retry.
 db.execute('BEGIN IMMEDIATE')
 changed=db.execute("UPDATE questions SET status='sending',channel_id=?,error=NULL,updated=? WHERE id=? AND status IN ('queued','send_failed')",(channel,int(time.time()*1000),id)).rowcount
 db.commit()
 if not changed:return event(db.execute('SELECT * FROM questions WHERE id=?',(id,)).fetchone())
 pings=[x for x in dict.fromkeys([OWNER,*sorted(trusted_now())]) if ID.fullmatch(x)] if row['audience']=='staff' else []
 mention=' '.join(f'<@{x}>' for x in pings)
 hint='Choose below or reply to this message.' if json.loads(row['options'] or '[]') else 'Please reply directly to this message so I can route your answer to the right task.'
 prefix=(mention+'\n' if mention else '')+f"Question [{id}]\n"
 content=prefix+clip_links(format_links(row['question']),2000-len(prefix)-len(hint)-2)+'\n\n'+hint
 body={'content':content,'allowed_mentions':{'parse':[],**({'users':pings[:100]} if pings else {})},'nonce':id,'enforce_nonce':True}
 if row['components'] and json.loads(row['components']):body['components']=json.loads(row['components'])
 try:
  result=request('POST',f'/channels/{channel}/messages',body)
  mid=str(result.get('id',''))
  if not ID.fullmatch(mid):raise ValueError('Discord returned an invalid message ID')
  write(db,id,'awaiting_answer',message_id=mid,error=None)
  reconcile_pending(db)
 except DiscordError as e:write(db,id,'delivery_unknown' if e.status>=500 else 'send_failed',error=str(e))
 except (OSError,ValueError,TimeoutError) as e:write(db,id,'delivery_unknown',error='Discord delivery could not be confirmed')
 return event(db.execute('SELECT * FROM questions WHERE id=?',(id,)).fetchone())

def create_question(db,lane,audience,recipient,text,options=None,allow_other=True,route=None):
 if not LANE.fullmatch(lane) or '..' in lane:raise ValueError('invalid lane key')
 if audience=='owner':recipient=OWNER
 if audience=='staff':recipient=STAFF
 if audience=='conversation':
  found=runpy.run_path(str(Path(__file__).with_name('helio_obligations.py')))['conversation'](STATE,route[0]) if route and route[0] else None
  if not found:raise ValueError('a conversation question needs --for, the anchor of the requester\'s conversation')
  recipient=str(found['user_id'])
 if audience not in ('owner','thread','staff','conversation') or not ID.fullmatch(recipient):raise ValueError('expected a valid recipient ID')
 text=text.strip()
 if not text or len(text)>1500:raise ValueError('question must have 1-1500 characters')
 options=clean_options(options,allow_other)
 identity=[lane,audience,recipient,text,options,allow_other]
 if route is not None:
  identity.append(route)
 fingerprint=hashlib.sha256(json.dumps(identity,ensure_ascii=False).encode()).hexdigest()
 db.execute('BEGIN IMMEDIATE')
 existing=db.execute("SELECT * FROM questions WHERE fingerprint=? AND status NOT IN ('done','cancelled')",(fingerprint,)).fetchone()
 if existing:db.commit();return event(existing)
 id=uuid.uuid4().hex[:20]
 if route is not None:
  runpy.run_path(str(Path(__file__).with_name('helio_obligations.py')))['link_question'](STATE,id,*route)
 db.execute('INSERT INTO questions (id,fingerprint,lane,audience,recipient,question,status,updated,options,components) VALUES (?,?,?,?,?,?,?,?,?,?)',
  (id,fingerprint,lane,audience,recipient,text,'queued',int(time.time()*1000),json.dumps(options),json.dumps(components_for(id,options,allow_other))));db.commit()
 return send_question(db,id)

def recover(db,id):
 row=db.execute('SELECT * FROM questions WHERE id=?',(id,)).fetchone()
 if not row or row['status'] not in ('sending','delivery_unknown'):raise ValueError('question does not have uncertain delivery')
 if not row['channel_id']:raise ValueError('question has no recorded target channel')
 me=request('GET','/users/@me');messages=request('GET',f"/channels/{row['channel_id']}/messages?limit=100")
 if not ID.fullmatch(str(me.get('id',''))) or not isinstance(messages,list):raise ValueError('cannot verify bot identity or message history')
 marker=f"Question [{id}]"
 # Staff posts start with mentions; the question marker is the next complete line.
 matches=[x for x in messages if x.get('author',{}).get('id')==me.get('id')
          and (x.get('content','').startswith(marker) or x.get('content','').splitlines()[1:2]==[marker])
          and ID.fullmatch(str(x.get('id','')))]
 if len(matches)==1:
  write(db,id,'awaiting_answer',message_id=matches[0]['id'],error=None);reconcile_pending(db)
 elif len(matches)>1:write(db,id,'delivery_unknown',error='Multiple matching messages; inspect manually')
 else:write(db,id,'delivery_unknown',error='No matching recent message; delivery is still uncertain')
 return event(db.execute('SELECT * FROM questions WHERE id=?',(id,)).fetchone())

def read_stamp() -> str:
 """Read the deployed monitor version, including an absent initial stamp."""
 try:
  return (Path.home()/'.dori/elobot/monitors-version').read_text()
 except FileNotFoundError:
  return ''

def watch(db,lane):
 if lane and (not LANE.fullmatch(lane) or '..' in lane):raise ValueError('invalid lane key')
 stamp=read_stamp()
 check_seconds=min(30.0,float(os.environ.get('HELIO_STAMP_CHECK_SECONDS','30')))
 if check_seconds<=0:raise ValueError('HELIO_STAMP_CHECK_SECONDS must be positive')
 seen={}
 print('QUESTION_READY '+json.dumps({'lane':lane or 'all'}),flush=True)
 while True:
  poll(db,lane,seen)
  deadline=time.monotonic()+3
  while True:
   new_stamp=read_stamp()
   if new_stamp and new_stamp!=stamp:
    version=next(iter(new_stamp.split()),'')[:100]
    print(f'QUESTION_WARN updated to {version}; restarting to load it',flush=True)
    os.execv(sys.executable,[sys.executable,*sys.argv])
   remaining=deadline-time.monotonic()
   if remaining<=0:break
   time.sleep(min(check_seconds,remaining))

def confirm_argv(a):
 """`ask --action` is an approval prompt: `helio confirm ask` owns its wording, click proof and expiry."""
 if a.text is not None or a.option or a.other or a.no_other or a.audience or a.recipient:
  raise ValueError('--action takes no --text, --option, --other, --no-other, --audience or --recipient: the prompt wording is fixed')
 if a.lane not in (None,'lead'):raise ValueError('only the lead asks for approvals; report to the lead instead')
 if a.reply_to and not a.channel:raise ValueError('--reply-to needs the --channel it is in')
 channel=a.channel or STAFF
 if not channel:raise ValueError('HELIO_STAFF_CHAT is not set; pass --channel')
 # The prompt line already links the PR or issue; the note only pings the approvers when no channel was given.
 note=[]
 if not a.channel:note+=[f'<@{x}>' for x in dict.fromkeys([OWNER,*sorted(trusted_now())]) if ID.fullmatch(x)]
 argv=['helio','confirm','ask','--action',a.action,'--target',a.target or '','--revision',a.revision or '','--channel',channel]
 if a.reply_to:argv+=['--reply-to',a.reply_to]
 return argv+(['--note',' '.join(note)] if note else [])

def main():
 parser=argparse.ArgumentParser();sub=parser.add_subparsers(dest='cmd',required=True)
 ask=sub.add_parser('ask');ask.error=lambda m:(ask.print_usage(sys.stderr),ask.exit(2,f'{ask.prog}: error: {m}\nexample: helio question ask --lane issue23-example --audience staff --text "Round to whole seconds?" --option yes --option no\n'));ask.add_argument('--lane');ask.add_argument('--audience',choices=('owner','staff','thread','conversation'));ask.add_argument('--recipient',default='');ask.add_argument('--text')
 ask.add_argument('--option',action='append');ask.add_argument('--other',action='store_true',help='accepted; a typed answer is allowed by default')
 ask.add_argument('--no-other',action='store_true',help='menu only, no typed answer')
 ask.add_argument('--for',dest='for_topic',metavar='TOPIC',help="the anchor message of the conversation whose requester must hear the answer")
 ask.add_argument('--internal',metavar='REASON',help='why no requester needs the answer (for example an owner-only decision)')
 for name in ('--action','--target','--revision','--channel','--reply-to'):ask.add_argument(name,choices=('pr','merge','restart') if name=='--action' else None)
 for name in ('retry','recover','ack','cancel','withdraw','show','transfer'):
  command=sub.add_parser(name);command.add_argument('id')
  if name=='transfer':command.add_argument('--lane',required=True)
  if name=='show':command.add_argument('--offset',type=int,default=0)
  if name=='ack':
   command.add_argument('--no-relay',metavar='REASON',help='acknowledge a linked answer the requester must not hear, with the reason')
   command.add_argument('--unsettled',metavar='REASON',help='the reply did not settle the decision (for example it asks a question back): keep the blockers it would clear')
 w=sub.add_parser('watch');w.add_argument('--lane')
 listing=sub.add_parser('list');listing.add_argument('--offset',type=int,default=0)
 sub.add_parser('reconcile')
 a=parser.parse_args()
 if a.cmd=='ask' and a.action:
  # Before the question database opens: the router's confirm route sets the release-check environment.
  argv=confirm_argv(a);os.execvp(argv[0],argv)
 if a.cmd=='ask' and (not a.lane or not a.audience or a.text is None or a.target or a.revision or a.channel or a.reply_to):
  ask.error('ask needs --lane, --audience and --text; --target/--revision/--channel/--reply-to need --action')
 obligations=runpy.run_path(str(Path(__file__).with_name('helio_obligations.py'))) if a.cmd in ('ask','ack') else None
 if a.cmd=='ask':
  # Before anything is sent: an answer nobody is told about is how Rascal's correction request went unanswered.
  if (a.for_topic is None)==(a.internal is None):
   ask.error("say who the answer is for: --for TOPIC (the requester's conversation) or --internal REASON")
  if a.for_topic is not None and not obligations['conversation'](STATE,a.for_topic):
   ask.error(f'no conversation is anchored at {a.for_topic}')
  if a.internal is not None and not a.internal.strip():
   ask.error('--internal needs a reason')
 db=db_connect()
 try:
  if getattr(a,'offset',0)<0:parser.error('--offset must be nonnegative')
  if a.cmd=='ask':
   result=create_question(db,a.lane,a.audience,a.recipient,a.text,a.option,not a.no_other,(a.for_topic,a.internal))
   result['for']=obligations['question_link'](STATE,result['id'])
  elif a.cmd=='retry':result=send_question(db,a.id)
  elif a.cmd=='recover':result=recover(db,a.id)
  elif a.cmd=='watch':return watch(db,a.lane)
  elif a.cmd=='reconcile':
   reconcile_pending(db);result=[event(r) for r in db.execute("SELECT * FROM questions WHERE status='answered' ORDER BY updated")]
  elif a.cmd=='list':
   rows=db.execute("SELECT * FROM questions WHERE status NOT IN ('done','cancelled') ORDER BY updated,id LIMIT 26 OFFSET ?",(a.offset,)).fetchall()
   result={'items':[json.loads(summary(r)) for r in rows[:25]],'next':f'helio question list --offset {a.offset+25}' if len(rows)>25 else None}
  else:
   row=db.execute('SELECT * FROM questions WHERE id=?',(a.id,)).fetchone()
   if not row:raise ValueError('unknown question')
   if a.cmd=='transfer':row=transfer(db,a.id,a.lane)
   elif a.cmd=='ack':
    if a.unsettled is not None and not a.unsettled.strip():raise ValueError('--unsettled needs a reason')
    # A worker's staff question transferred to custody may still get a reply that settles nothing; only that ack is allowed.
    if CUSTODY.fullmatch(row['lane']) and not (a.unsettled and row['audience']!='owner'):
     raise ValueError(f"custody question: apply the answer with helio pr phase decide --issue {CUSTODY.fullmatch(row['lane'])[1]} --question {a.id}")
    if row['status']!='answered':raise ValueError('cannot acknowledge an unanswered question')
    obligations['activate_question'](STATE,a.id)
    link=obligations['question_link'](STATE,a.id)
    if link and link['topic'] and not obligations['reconcile'](STATE,f'question:{a.id}')[0]:
     if not a.no_relay:
      raise ValueError(f"the requester has not been told: reply to anchor {link['topic']} in channel {link['channel']} "
                       f"with --event {obligations['relay_event'](a.id)}, close it with helio conversation close {link['topic']} OUTCOME, "
                       "then acknowledge; or acknowledge with --no-relay REASON")
     obligations['waive'](STATE,f'question:{a.id}',a.no_relay)
    if link and link['topic']:
     topic=obligations['conversation'](STATE,link['topic'])
     if topic and topic['status'] in ('open','on_hold') and not a.unsettled:  # an unsettled reply keeps it open
      raise ValueError(f"close the conversation after handling the decision: helio conversation close {link['topic']} OUTCOME")
    # A clicked answer keeps its text until the watcher has posted it publicly; it clears the text afterwards.
    unposted=row['answer_source']=='component' and row['announced_at'] is None
    # The unsettled mark is part of the same conditional update; answer_source stays as is for the click announcement.
    write(db,a.id,'done','answered',question='',**({} if unposted else {'answer_text':None}),
          **({'disposition':'unsettled'} if a.unsettled else {}));row=db.execute('SELECT * FROM questions WHERE id=?',(a.id,)).fetchone()
    # Issue 67: a staff reply that asked a question back cleared the worker's decision blocker, and the lead had to
    # re-block it without a question, which only the owner could then clear. An unsettled reply keeps the blocker,
    # still named by this question, so the decision that follows clears it.
    unblocked=[] if a.unsettled else clear_blockers(a.id,row['lane'])
   elif a.cmd=='withdraw':
    # A sent question that no longer matters (policy changed, answered elsewhere) would otherwise stay pending forever.
    if row['status']!='awaiting_answer':raise ValueError('can only withdraw a sent, unanswered question; use cancel for unsent ones')
    write(db,a.id,'cancelled','awaiting_answer',question='',answer_text=None);row=db.execute('SELECT * FROM questions WHERE id=?',(a.id,)).fetchone()
   elif a.cmd=='cancel':
    if row['status'] not in ('queued','send_failed'):raise ValueError('can only cancel a question known not to have been sent')
    write(db,a.id,'cancelled',row['status'],question='',answer_text=None);row=db.execute('SELECT * FROM questions WHERE id=?',(a.id,)).fetchone()
   if a.cmd=='show':print(detail(row,a.offset));return 0
   result=event(row)
   if a.cmd=='ack' and unblocked:result['unblocked_issues']=unblocked
  text=json.dumps(result,ensure_ascii=False)
  if isinstance(result,dict) and len(text.encode())>45000:
   print(detail(db.execute('SELECT * FROM questions WHERE id=?',(result['id'],)).fetchone(),0))
  else:print(text)
  return 1 if isinstance(result,dict) and result.get('status') in ('send_failed','delivery_unknown','sending') else 0
 finally:db.close()

if __name__=='__main__':
 try:sys.exit(main())
 except (OSError,ValueError,sqlite3.Error,DiscordError) as e:print(('QUESTION_ERROR '+str(e)).replace('\n',' ')[:1000],file=sys.stderr);sys.exit(1)
