"""Live Elo Beta QA through BrowserSkill, one deterministic call per step.

    helio beta qa start [--profile qa-a] [--channel ID]
    helio beta qa run "<command>" [--opt name=value ...] [--channel ID]
    helio beta qa select --message ID --menu "<current label>" --option "<label>"
    helio beta qa click --message ID --button "<label>"
    helio beta qa form --field "<label>=<value>" ... [--submit "<label>"]
    helio beta qa read [--message ID]
    helio beta qa where ID ...
    helio beta qa doctor
    helio beta qa stop [--profile P | --all]

Every call prints one JSON line. Exit 0: done (state done, failed or modal). Exit 2: refused before submission; check for partial UI progress.
Exit 3: input may have been sent without an observed answer; never resend, follow up with `read`. Exit 4: a person holds the tab.
"""
import contextlib, io, json, os, re, runpy, secrets, subprocess, time, traceback
from pathlib import Path

COMMANDS = runpy.run_path(str(Path(__file__).with_name('helio_beta_commands.py')))
EDITOR = COMMANDS['EDITOR']
QA = ('qa-a', 'qa-b', 'qa-c')
CHOICE_TYPES = {3, 4, 10}
ID_TYPES = {6, 7, 8, 9}


class Refused(Exception):
    code = 2

    def __init__(self, message, unexecuted=False):
        super().__init__(message)
        self.unexecuted = unexecuted

    @property
    def covered(self):
        return bool(re.search(r'\b(?:target_)?covered\b', str(self), re.I))


class Uncertain(Exception): code = 3
class HumanHold(Exception): code = 4


CONTEXTS, OBSERVATIONS = {}, {}
STRICT = {'evaluate', 'navigate'}


def bsk(*args, timeout=60):
    """Run one bsk command with --json under BrowserSkill's cooperation rules.

    Scripts and navigation have no DOM recipient, so BrowserSkill accepts each only with an unused observation from
    the latest sync; every such call gets its own, and any action invalidates it. Retry stale observations only
    when nothing ran. A covered target needs inspection before another attempt.
    """
    session = args[args.index('--session') + 1] if '--session' in args else None
    for attempt in range(4):
        args = _fresh(args, session)
        try:
            out = _bsk_once(*args, timeout=timeout)
        except Refused as error:
            if error.covered or not error.unexecuted or attempt == 3 or session is None:
                raise
            sync(session)
            continue
        OBSERVATIONS.pop(session, None)
        return out


def _fresh(args, session):
    args = list(args)
    if session is None or '--context' not in args:
        return tuple(args)
    if args[0] in STRICT:
        if session not in OBSERVATIONS:
            sync(session)
        observation = OBSERVATIONS.pop(session, None)
        if '--observation' in args:
            args[args.index('--observation') + 1] = observation
        elif observation:
            args[1:1] = ['--observation', observation]
    if session in CONTEXTS:
        args[args.index('--context') + 1] = CONTEXTS[session]
    return tuple(args)


def _bsk_once(*args, timeout=60):
    proc = subprocess.run([os.environ.get('BSK_BIN', 'bsk'), *args, '--json'], capture_output=True, text=True, timeout=timeout)
    try:
        out = json.loads(proc.stdout) if proc.stdout.strip() else {}
    except ValueError:
        out = {'raw': proc.stdout.strip()}
    if proc.returncode:
        detail = out.get('message') if isinstance(out, dict) else None
        data = out.get('data') if isinstance(out, dict) and isinstance(out.get('data'), dict) else {}
        unexecuted = data.get('effect_state') == 'none' and out.get('code') in ('permission_denied', 'target_covered')
        raise Refused(f"bsk {args[0]} failed: {out.get('code', '') if isinstance(out, dict) else ''} {detail or proc.stderr.strip()[:300]}",
                      unexecuted=unexecuted)
    return out


def evaluate(session, ctx, expression, timeout='60s'):
    out = bsk('evaluate', '--session', session, '--context', ctx, '--timeout', timeout, expression, timeout=120)
    if isinstance(out, dict) and out.get('ok') is False:
        raise Refused(f"page script failed: {str(out.get('error') or out.get('message') or out)[:300]}")
    value = out.get('result', out.get('value', out)) if isinstance(out, dict) else out
    return json.loads(value) if isinstance(value, str) and value.startswith(('{', '[')) else value


# In-page helpers shared by every script: stable Discord hooks only (ids and roles, never hashed classes).
PAGE = "const composer=()=>" + COMMANDS['COMPOSER'] + ";" + r"""
const lis=()=>[...document.querySelectorAll('li[id^="chat-messages-"]')];
const li=id=>lis().find(l=>l.id.endsWith('-'+id));
const mid=l=>l.id.split('-').pop();
const header=l=>{for(let x=l;x;x=x.previousElementSibling){const n=x.querySelector&&x.querySelector('[id^="message-username-"]');if(n)return n;}return null;};
const author=l=>{const n=header(l);return n?n.innerText.trim():'';};
const authorId=l=>{const h=header(l),h3=h&&h.closest('h3'),i=h3&&h3.parentElement&&h3.parentElement.querySelector(':scope > img[src*="/avatars/"]');const m=i&&i.src.match(/avatars\/(\d+)\//);return m?m[1]:'';};
const norm=s=>(s||'').toLowerCase().replace(/[^a-z0-9]/g,'');
const fieldName=i=>{const own=i.getAttribute('aria-label');if(own)return own.trim();
 const by=(i.getAttribute('aria-labelledby')||'').split(/\s+/).map(id=>id&&document.getElementById(id)).filter(Boolean).map(e=>e.innerText.trim()).join(' ');if(by)return by;
 const f=i.id&&document.querySelector('label[for="'+CSS.escape(i.id)+'"]');if(f)return f.innerText.trim();
 const d=i.closest('[role=dialog]');for(let x=i.parentElement;x&&x!==d;x=x.parentElement){const s=(x.innerText||'').split('\n').map(v=>v.trim()).filter(Boolean)[0];if(s)return s;}return '';};
const fields=d=>[...d.querySelectorAll('input,textarea')].filter(i=>i.type!=='hidden');
// The author's ID when the avatar shows it; otherwise the exact name, with Discord's APP tag, never a prefix.
const isBot=(l,b)=>{const id=authorId(l);if(id)return id===b.id;const a=norm(author(l)),n=norm(b.name);return !!n&&(a===n||a===n+'app');};
const view=l=>{const acc=l.querySelector('[id^="message-accessories-"]')||l;
 return {message_id:mid(l),author:author(l),ephemeral:/Only you can see this/.test(l.innerText),thinking:/is thinking/i.test(l.innerText),
  failed:/did not respond|interaction failed/i.test(l.innerText),text:(l.querySelector('[id^="message-content-"]')||{}).innerText||'',
  embeds:[...l.querySelectorAll('article')].map(a=>a.innerText),
  components:[...acc.querySelectorAll('button,[role=combobox],[aria-haspopup=listbox]')].map(b=>({type:b.getAttribute('aria-haspopup')||b.getAttribute('role')==='combobox'?'select':'button',label:(b.innerText||b.getAttribute('aria-label')||'').trim(),disabled:b.disabled||b.getAttribute('aria-disabled')==='true'}))};};
const mark=(el,t)=>{if(!el)return null;el.scrollIntoView({block:'center'});el.setAttribute('data-helio-qa',t);return t;};
const editorText=()=>{const e=composer();return e?e.innerText.replace(/\uFEFF/g,'').trim():null;};
"""


def page(body):
    return '(async()=>{' + PAGE + body + '})()'


def wait_script(baseline, target, bot, timeout_ms, before=None, dialog=False, tag=''):
    """Resolve with the answer to the last input: a new or edited Elo Beta message, a modal, or pending. A modal is
    marked with `tag`, so `form` acts on this very dialog and no other."""
    return page(f"""const base=new Set({json.dumps(baseline)}),target={json.dumps(target)},bot={json.dumps(bot)},tag={json.dumps(tag)};
const before={json.dumps(before)}??(target&&li(target)?li(target).innerText:null);const end=Date.now()+{int(timeout_ms)};
let gone={json.dumps(not dialog)};
while(Date.now()<end){{const d=document.querySelector('[role=dialog]');if(!d)gone=true;
 if(gone&&d&&d.querySelector('input,textarea')){{d.setAttribute('data-helio-qa-modal',tag);return JSON.stringify({{state:'modal',tag,title:(d.querySelector('h1,h2,[id*=title]')||{{}}).innerText||'',
  fields:fields(d).map(fieldName)}});}}
 const fresh=lis().filter(l=>!base.has(l.id)&&isBot(l,bot)).map(l=>({{...view(l),fresh:true}}));
 const edited=target&&li(target)&&li(target).innerText!==before?[{{...view(li(target)),fresh:false}}]:[];
 const done=[...fresh,...edited].filter(v=>!v.thinking);
 if(done.length)return JSON.stringify({{state:done[0].failed?'failed':'done',...done[0],also:done.slice(1).map(v=>v.message_id)}});
 await new Promise(r=>setTimeout(r,250));}}
const last=[...lis().filter(l=>!base.has(l.id)&&isBot(l,bot)).map(view)].pop()||(target&&li(target)?view(li(target)):null);
return JSON.stringify({{state:'pending',...(last||{{}}),expected:bot,
 seen:lis().filter(l=>!base.has(l.id)).slice(-3).map(l=>({{id:mid(l),author:author(l),author_id:authorId(l)}}))}});""")


def baseline_script(target=None, *, with_editor=False):
    """Message IDs and the target's text, taken before an action so even an instant edit is seen as an answer."""
    editor = "editor:editorText()," if with_editor else ""
    return page(f"const target={json.dumps(target)};return JSON.stringify({{{editor}ids:lis().map(l=>l.id),before:target&&li(target)?li(target).innerText:null,dialog:!!document.querySelector('[role=dialog]')}});")


def state_dir(home):
    return home / '.dori/elobot/state'


def sessions_file(home):
    return state_dir(home) / 'beta-qa-sessions.json'


def load_sessions(home):
    try:
        return json.loads(sessions_file(home).read_text())
    except (OSError, ValueError):
        return {}


def save_sessions(home, data):
    path = sessions_file(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1) + '\n')


def session_for(home, profile):
    entry = load_sessions(home).get(profile)
    if not entry:
        raise Refused(f'no QA session for {profile}; run helio beta qa start --profile {profile}')
    return entry


def sync(session):
    """One small sync per call: a context for DOM-targeted actions, and the human-hold check."""
    out = _bsk_once('cooperate', 'sync', '--session', session, '--max-tokens', '400', '--settle')
    state = out.get('state') or {}
    if state.get('editing') or state.get('mode') != 'ready' or not out.get('context_id'):
        raise HumanHold(f"tab is not ready for input (mode={state.get('mode')}, editing={state.get('editing')}); nothing was done")
    CONTEXTS[session] = out['context_id']
    if out.get('observation_id'):
        OBSERVATIONS[session] = out['observation_id']
    return out['context_id'], out.get('observation_id')


def act(kind, session, ctx, token, *extra):
    sel = f'[data-helio-qa="{token}"]'
    try:
        bsk(kind, '--session', session, '--context', ctx, '--selector', sel, *extra)
    except Refused as error:
        if not error.unexecuted:
            raise Uncertain(f'{error}; inspect the result before continuing. Do not replay the input') from None
        if not error.covered:
            raise
        top = evaluate(session, ctx, page(f"""const e=document.querySelector({json.dumps(sel)});if(!e)return 'the target is gone';
e.scrollIntoView({{block:'center'}});const r=e.getBoundingClientRect(),c=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
if(!c)return 'nothing at the target point';const d=c.closest('[role=dialog],[role=menu],[role=tooltip],[role=alert]');
return JSON.stringify({{covered_by:(c.tagName+' '+(c.getAttribute('aria-label')||c.innerText||'').slice(0,80)).trim(),
inside:d?(d.getAttribute('role')+': '+(d.innerText||'').slice(0,120)):''}});"""))
        raise Refused(f'{error} (on top of the target: {json.dumps(top, ensure_ascii=False)}). '
                      'This input did not run. Follow "Recover the test view" in discord-qa-workflow.md. '
                      'Inspect with BrowserSkill, dismiss only harmless UI and verify before resuming.') from None


def find(session, ctx, body, what):
    """Run a finder that marks one element and returns its token, or refuse before any input."""
    token = secrets.token_hex(4)
    got = evaluate(session, ctx, page(f"const t={json.dumps(token)};" + body))
    if got != token:
        raise Refused(f'{what} not found on the page; nothing was clicked. '
                      'Check for loading or an obstruction under "Recover the test view" in discord-qa-workflow.md.')
    return token


def rest(home):
    m = COMMANDS
    try:
        token = m['beta_token'](home)
    except m['CommandsError'] as error:  # before any input: a refusal, not an uncertain outcome
        raise Refused(str(error)) from None
    return m, token


def where(call, token, ids, category):
    """Each channel's place relative to the test category, from its parent chain."""
    out = {}
    for cid in ids:
        chain, current, verdict = [], cid, 'outside'
        try:
            for _ in range(4):
                if current == category:
                    verdict = 'inside'
                    break
                chain.append(current)
                current = (call(token, 'GET', f'/channels/{current}') or {}).get('parent_id')
                if not current:
                    break
        except Exception as error:  # noqa: BLE001 - a 403/404 is reported per ID, not fatal
            verdict = f'unverifiable ({error})'
        out[cid] = verdict
    return out


def in_scope(home, channel):
    if channel == os.environ.get('HELIO_TEST_CHANNEL', '').strip():
        return
    category = os.environ.get('HELIO_TEST_CATEGORY', '').strip()
    m, token = rest(home)
    if where(m['call'], token, [channel], category).get(channel) != 'inside':
        raise Refused(f'channel {channel} is not verified inside the test category; nothing was done')


def option_plan(options, given):
    """Required options in schema order, then requested optional ones; unknown or missing names are refused."""
    known = {o['name']: o for o in options}
    unknown = [name for name in given if name not in known]
    if unknown:
        raise Refused(f"unknown option(s) {', '.join(unknown)}; this command has {', '.join(known) or 'none'}")
    missing = [o['name'] for o in options if o.get('required') and o['name'] not in given]
    if missing:
        raise Refused(f"missing required option(s) {', '.join(missing)}")
    plan = []
    for o in sorted(options, key=lambda o: not o.get('required')):
        if o['name'] in given:
            value = given[o['name']]
            if o.get('type') in ID_TYPES and not value.isdigit():
                raise Refused(f"option {o['name']} takes a Discord ID, not {value!r}")
            check = bool(o.get('choices') or o.get('autocomplete'))
            if o.get('choices') and value not in [c['name'] for c in o['choices']]:
                raise Refused(f"option {o['name']} must be one of {', '.join(c['name'] for c in o['choices'])}")
            plan.append({'name': o['name'], 'value': value, 'required': bool(o.get('required')), 'check': check})
    return plan


def finish(home, result, session=None, ctx=None, screenshot=None):
    evidence = state_dir(home) / 'beta-qa'
    evidence.mkdir(parents=True, exist_ok=True)
    full = evidence / f"{time.strftime('%Y%m%dT%H%M%S')}-{result.get('message_id', 'result')}.json"
    full.write_text(json.dumps(result, indent=1) + '\n')
    shot = {}
    if screenshot and session:
        # Evidence only: the action has already happened, so a failed screenshot is reported, never a refusal (exit 2
        # would invite repeating the action).
        try:
            if result.get('message_id'):
                token = find(session, ctx, f"return mark(li({json.dumps(result['message_id'])}),t);", 'message')
                bsk('scroll-to', '--session', session, '--context', ctx, '--selector', f'[data-helio-qa="{token}"]')
            # BrowserSkill 0.6 takes no context for a capture: conditions apply only to guarded input and reads.
            bsk('screenshot', '--session', session, '--out', screenshot)
            shot = {'screenshot': screenshot}
        except (Refused, HumanHold) as error:
            shot = {'screenshot_error': f'{error}; take it with helio beta qa read --message <id> --screenshot <path>'}
    short = dict(result, embeds=[e[:1200] for e in result.get('embeds', [])], text=result.get('text', '')[:800],
                 full=str(full), **shot)
    print(json.dumps(short, ensure_ascii=False))
    if result.get('state') == 'pending':
        raise Uncertain(f"no answer observed yet; follow up with helio beta qa read --message {result.get('message_id', '')}")
    return 0


def bot_identity(home):
    m, token = rest(home)
    me = m['call'](token, 'GET', '/users/@me')
    return {'id': me['id'], 'name': me.get('global_name') or me['username']}


def require_beta_message(home, entry, message):
    """Refuses unless Elo Beta posted this message. A control on another bot's message, such as production Elo Bot's
    in a shared channel, would act on that bot. Discord's API confirms the author, except for an ephemeral reply,
    which it cannot fetch: one a QA action in this session received as Elo Beta's answer counts instead."""
    if not message:
        raise Refused('no message to act on; name it with --message; nothing was done')
    if message in entry.get('answers', []):
        return
    channel = entry['channel']
    m, token = rest(home)
    bot = bot_identity(home)
    try:
        posted = m['call'](token, 'GET', f'/channels/{channel}/messages/{message}') or {}
    except m['CommandsError'] as error:
        raise Refused(f'could not confirm who posted message {message} ({error}); nothing was done') from None
    author = str((posted.get('author') or {}).get('id', ''))
    if author != bot['id']:
        raise Refused(f"message {message} was posted by {author or 'unknown'}, not {bot['name']}; nothing was done")


def answer(session, ctx, baseline, bot, target, timeout):
    """Waits for Elo Beta's answer to input already sent: a refusal here is no longer safe to retry."""
    try:
        return evaluate(session, ctx, wait_script(baseline['ids'], target, bot, timeout * 1000, baseline['before'],
                                                    baseline.get('dialog', False), secrets.token_hex(8)),
                        timeout=f'{timeout + 15}s')
    except (Refused, HumanHold) as error:
        raise Uncertain(f'{error}; the input was sent, so never resend: follow up with helio beta qa read') from None


def note_answer(home, profile, result):
    """What a QA action received from Elo Beta. A form's mark: `form` fills only that dialog, since any other, even one
    with the same fields, could be another bot's. Answer messages: their controls may be used, ephemeral ones included."""
    sessions = load_sessions(home)
    if profile in sessions:
        entry = sessions[profile]
        if result.get('state') == 'modal' and result.get('tag'):
            entry['modal'] = result['tag']
        else:
            entry.pop('modal', None)
        # Only a new ephemeral reply from Elo Beta: it answers an interaction of this QA account, which acts only on Elo
        # Beta's commands and messages. An edited target is not one, whatever its text says, and any other message
        # can be, and is, checked with Discord.
        if result.get('state') in ('done', 'failed') and result.get('fresh') and result.get('ephemeral') and result.get('message_id'):
            entry['answers'] = (entry.get('answers', []) + [result['message_id']])[-50:]
        save_sessions(home, sessions)


def remember(home, profile, message):
    """The message whose controls were used last; a form opened from it edits that message."""
    sessions = load_sessions(home)
    if message and profile in sessions:
        sessions[profile]['last_message'] = message
        save_sessions(home, sessions)


def start(home, profile, channel):
    accounts = json.loads((home / '.dori/elobot/qa-accounts.json').read_text())
    entry = accounts.get(profile) or {}
    if not entry.get('browser'):
        raise Refused(f'{profile} has no recorded BrowserSkill instance; run helio browser setup {profile}')
    in_scope(home, channel)
    sessions = load_sessions(home)
    live = bsk('session', 'list')
    live = live if isinstance(live, list) else []
    mine = sessions.get(profile, {}).get('session')
    for s in live:
        if s.get('browser_instance_id') == entry['browser'] and s.get('session_id') != mine:
            raise Refused(f"{profile} is held by another BrowserSkill session ({s.get('session_id')}); not shared")
    created = []
    try:
        return _start(home, profile, channel, entry, sessions, live, mine, False, created)
    except BaseException:
        # A session this call started is stopped, so a failed start never leaves an orphan that blocks the retry.
        for session in created:
            try:
                _bsk_once('session', 'stop', session)
            except Refused:
                pass
        raise


def _start(home, profile, channel, entry, sessions, live, mine, opened, created):
    if not mine or not any(s.get('session_id') == mine for s in live):
        ready = subprocess.run(['helio', 'browser', 'ready', '--profile', profile], capture_output=True, text=True, timeout=180)
        if ready.returncode:
            raise Refused(f'helio browser ready failed: {(ready.stdout + ready.stderr).strip()[-300:]}')
        opened = 'already' not in ready.stdout.lower()
        mine = bsk('session', 'start', '--browser', entry['browser'])['session_id']
        created.append(mine)
        bsk('navigate', '--session', mine, discord_url(channel))
    else:
        ctx, observation = sync(mine)
        bsk('navigate', '--session', mine, '--context', ctx, '--observation', observation, discord_url(channel))
    bsk('wait-for-element', '--session', mine, '--selector', EDITOR, '--timeout', '30s')
    ctx, _ = sync(mine)
    seen = evaluate(mine, ctx, page("""const u=document.querySelector('[aria-label="User area"],section[class*="panels"]');
return JSON.stringify({path:location.pathname,account:u?u.innerText:''});"""))
    if not seen['path'].endswith('/' + channel):
        raise Refused(f"tab is at {seen['path']}, not channel {channel}")
    if entry.get('account', '').lower() not in seen['account'].lower():
        raise Refused(f"signed-in account could not be confirmed as {entry.get('account')}")
    present(mine, ctx)
    sessions[profile] = {'session': mine, 'browser': entry['browser'], 'account': entry.get('account'), 'channel': channel,
                         'opened_by_qa': opened or sessions.get(profile, {}).get('opened_by_qa', False)}
    save_sessions(home, sessions)
    print(json.dumps({'state': 'ready', 'profile': profile, **sessions[profile]}))
    return 0


JUMP = "const b=[...document.querySelectorAll('button,[role=button]')].find(e=>/^jump to present$/i.test((e.innerText||'').trim()));"


def present(session, ctx, message=None):
    """Discord opens a channel at its first unread message, so newer ones (a posted command mention, Elo Beta's answer,
    the messages the doctor checks) are not on the page. Jump to the latest first: it moves the view and sends nothing.
    A named message already on the page is left in view, since jumping could unload an older one."""
    token = secrets.token_hex(4)
    keep = f"if(li({json.dumps(message)}))return '';" if message else ''
    if evaluate(session, ctx, page(f"const t={json.dumps(token)};{keep}{JUMP}return b?mark(b,t):'';")) != token:
        return
    act('click', session, ctx, token)
    moved = evaluate(session, ctx, page(f"const end=Date.now()+8000;while(Date.now()<end){{{JUMP}if(!b)return 'present';"
                                        "await new Promise(r=>setTimeout(r,150));}return 'older';"))
    if moved != 'present':
        raise Refused('Discord still shows older messages after Jump To Present; nothing was sent')


def goto(session, ctx, observation, channel, current):
    if current != channel:
        bsk('navigate', '--session', session, '--context', ctx, '--observation', observation, discord_url(channel))
        bsk('wait-for-element', '--session', session, '--selector', EDITOR, '--timeout', '30s')
        return sync(session)[0]
    return ctx


def discord_url(channel):
    return f"https://discord.com/channels/{os.environ['HELIO_ADMIN_GUILD']}/{channel}"


def mention_finder(posted, path):
    """Discord can paint the command's outer span over its text. Stay inside the one mention we posted."""
    return rf"""const box=document.querySelector('li[id$="-{posted}"] [id^="message-content-"]');
const spans=box?[...box.querySelectorAll('span,div')].filter(e=>!e.children.length&&e.innerText.trim().endsWith({json.dumps(path.split()[-1])})):[];
const leaf=spans.at(-1);if(!leaf)return null;
leaf.scrollIntoView({{block:'center'}});const r=leaf.getBoundingClientRect();
const hit=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
if(!hit||!box.contains(hit))return null;
const label=hit.innerText.trim().replace(/^\//,'');
return hit===leaf||label==={json.dumps(path)}?mark(hit,t):null;"""


def run(home, profile, command, opts, channel, timeout, screenshot):
    entry = session_for(home, profile)
    channel = channel or entry['channel']
    in_scope(home, channel)
    m, token = rest(home)
    path = ' '.join(command.removeprefix('/').split())
    mentions, options = m['collect'](token, channel)
    plan = option_plan(options.get(path, []), opts)
    session = entry['session']
    ctx, observation = sync(session)
    ctx = goto(session, ctx, observation, channel, entry['channel'])
    entry['channel'] = channel
    present(session, ctx)
    draft = evaluate(session, ctx, page("return editorText();"))
    if draft is None:
        raise Refused('could not identify a single Discord message box; nothing was sent')
    if draft:
        raise Refused('the message box holds a draft; preserve it. Resume only your verified unfinished command under "Recover the test view"')
    table = m['placement'](mentions, m['source_root']())
    posted_output = io.StringIO()
    try:
        with contextlib.redirect_stdout(posted_output):
            m['mention'](token, home, table, os.environ['HELIO_TEST_CHANNEL'], path, channel)
    except m['CommandsError'] as error:
        raise Refused(f'QA_MENTION_FAILED {error}') from None
    posted_line = json.loads(posted_output.getvalue())
    posted, warning = posted_line['message_id'], posted_line.get('warning')
    filling = page(f"""const end=Date.now()+4000;while(Date.now()<end){{const x=editorText();
if(x&&x.includes({json.dumps('/' + path)}))return x;await new Promise(r=>setTimeout(r,150));}}return editorText()||'';""")
    filled = ''
    try:
        bsk('wait-for-element', '--session', session, '--selector', f'li[id$="-{posted}"] [id^="message-content-"]', '--timeout', '20s')
        finder = mention_finder(posted, path)
        # A mention click only fills this browser's message box; Discord can ignore a click made before it has
        # loaded the command, so up to three clicks are safe and nothing is sent.
        for _ in range(3):
            act('click', session, ctx, find(session, ctx, finder, 'the command mention'))
            filled = evaluate(session, ctx, filling)
            if f'/{path}' in (filled or ''):
                break
    finally:
        m['delete_mentions'](token, home)
    if f'/{path}' not in (filled or ''):
        seen = evaluate(session, ctx, page("""const a=document.activeElement,d=document.querySelector('[role=dialog]');
return JSON.stringify({focused:a?(a.getAttribute('role')||a.tagName):'',dialog:d?d.innerText.slice(0,200):'',editor:editorText()});"""))
        raise Refused(f'the mention did not fill /{path} after 3 clicks (page: {json.dumps(seen, ensure_ascii=False)}); nothing was sent')
    paste = m['paste_expression']
    for step in plan:
        if not step['required']:
            tok = find(session, ctx, f"""return mark([...document.querySelectorAll('[role=option]')].find(o=>o.innerText.trim().startsWith({json.dumps(step['name'])})),t);""",
                       f"optional option {step['name']}")
            act('click', session, ctx, tok)
        if evaluate(session, ctx, paste(step['value'])) != 'PASTED':
            raise Refused(f"could not paste {step['name']}; the draft is left in the message box")
        if step['check']:
            top = evaluate(session, ctx, page("""const end=Date.now()+4000;while(Date.now()<end){const o=document.querySelector('[role=option]');
if(o)return o.innerText.trim();await new Promise(r=>setTimeout(r,150));}return '';"""))
            if top.split('\n')[0].strip() != step['value']:
                raise Refused(f"QA_OPTION_MISMATCH {step['name']}: top suggestion is {top!r}, not {step['value']!r}; nothing was sent")
        bsk('press', 'Tab', '--session', session, '--context', ctx, '--selector', EDITOR)
    baseline = evaluate(session, ctx, baseline_script(with_editor=True))
    readback = baseline.pop('editor', None) or ''
    if f'/{path}' not in readback:
        raise Refused(f'the message box no longer shows /{path}; nothing was sent')
    for step in plan:
        if step['name'] not in readback or (not step['value'].isdigit() and step['value'] not in readback):
            raise Refused(f"message box does not show {step['name']}={step['value']} ({readback!r}); nothing was sent")
    bot = bot_identity(home)  # looked up before sending: a failure after it would invite a resend
    save_sessions(home, {**load_sessions(home), profile: entry})
    try:
        bsk('press', 'Enter', '--session', session, '--context', ctx, '--selector', EDITOR)
    except Refused as error:
        if error.unexecuted:
            raise
        raise Uncertain(f'{error}; the command may have been sent: follow up with helio beta qa read') from None
    result = answer(session, ctx, baseline, bot, None, timeout)
    note_answer(home, profile, result)
    remember(home, profile, result.get('message_id'))
    return finish(home, {**result, **({'warning': warning} if warning else {})}, session, ctx, screenshot)


def interact(home, profile, message, kind, label, option, timeout, screenshot):
    entry = session_for(home, profile)
    require_beta_message(home, entry, message)
    session = entry['session']
    ctx, _ = sync(session)
    present(session, ctx, message)
    baseline = evaluate(session, ctx, baseline_script(message))
    bot = bot_identity(home)
    remember(home, profile, message)
    if kind == 'button':
        tok = find(session, ctx, f"""const l=li({json.dumps(message)});const acc=l&&(l.querySelector('[id^="message-accessories-"]')||l);
return mark(acc&&[...acc.querySelectorAll('button')].find(b=>(b.innerText||b.getAttribute('aria-label')||'').trim()==={json.dumps(label)}&&!b.disabled),t);""",
                   f'enabled button {label!r} on message {message}')
        act('click', session, ctx, tok)
    else:
        tok = find(session, ctx, f"""const l=li({json.dumps(message)});const acc=l&&(l.querySelector('[id^="message-accessories-"]')||l);
return mark(acc&&[...acc.querySelectorAll('[role=combobox],[aria-haspopup=listbox]')].find(s=>s.innerText.trim().startsWith({json.dumps(label)})),t);""",
                   f'select {label!r} on message {message}')
        act('click', session, ctx, tok)
        tok = find(session, ctx, f"""const end=Date.now()+4000;while(Date.now()<end){{const o=[...document.querySelectorAll('[role=option]')].find(o=>o.innerText.trim().split('\\n')[0]==={json.dumps(option)});
if(o)return mark(o,t);await new Promise(r=>setTimeout(r,150));}}return null;""", f'option {option!r}')
        act('click', session, ctx, tok)
    result = answer(session, ctx, baseline, bot, message, timeout)
    note_answer(home, profile, result)
    return finish(home, result, session, ctx, screenshot)


def _norm(text):
    return re.sub(r'[^a-z0-9]', '', (text or '').lower())


def form(home, profile, fields, submit, timeout, screenshot, message=None):
    entry = session_for(home, profile)
    session, target = entry['session'], message or entry.get('last_message')
    opened = entry.get('modal')
    if not isinstance(opened, str):
        raise Refused('no form opened by an Elo Beta command or control in this session; open it with run, click or select '
                      'first; nothing was typed')
    selector = '[role=dialog][data-helio-qa-modal="' + opened + '"]'
    dialog = f"document.querySelector({json.dumps(selector)})"
    ctx, _ = sync(session)
    names = evaluate(session, ctx, page(f"const d={dialog};return JSON.stringify(d?{{fields:fields(d).map(fieldName)}}:{{}});")).get('fields')
    if names is None:
        raise Refused('the form Elo Beta opened is no longer open; open it again; nothing was typed')
    plan = []
    for label, value in fields:
        key = _norm(label)
        matches = [i for i, name in enumerate(names) if key and _norm(name) == key]
        if not matches:
            matches = [i for i, name in enumerate(names) if key and _norm(name).startswith(key)]
        if len(matches) != 1:
            raise Refused(f'cannot identify a unique form field for {label!r} in {names}; nothing was typed. '
                          'Inspect the dialog in BrowserSkill and verify the expected Elo Beta form before continuing.')
        plan.append((matches[0], value))
    for index, value in plan:
        tok = find(session, ctx, f"const d={dialog};return mark(d&&fields(d)[{index}],t);", f'form field {names[index]!r}')
        act('fill', session, ctx, tok, '--value', value)
    baseline = evaluate(session, ctx, baseline_script(target))
    bot = bot_identity(home)
    tok = find(session, ctx, f"""const d={dialog};return mark(d&&[...d.querySelectorAll('button')].find(b=>b.innerText.trim()==={json.dumps(submit)}),t);""",
               f'form button {submit!r}')
    act('click', session, ctx, tok)
    result = answer(session, ctx, baseline, bot, target, timeout)
    note_answer(home, profile, result)
    return finish(home, result, session, ctx, screenshot)


def read(home, profile, message, screenshot):
    session = session_for(home, profile)['session']
    ctx, _ = sync(session)
    present(session, ctx, message)
    bot = bot_identity(home)
    got = evaluate(session, ctx, page(f"""const l={f'li({json.dumps(message)})' if message else f'lis().filter(x=>isBot(x,{json.dumps(bot)})).pop()'};
return JSON.stringify(l?{{state:'done',...view(l)}}:{{state:'missing'}});"""))
    if got.get('state') == 'missing':
        raise Refused('message not found in the loaded channel')
    return finish(home, got, session, ctx, screenshot)


def doctor(home, profile):
    """Check of the page hooks, including Elo Beta authorship against Discord's own message history. Sends nothing; it
    only jumps the view to the latest messages."""
    entry = session_for(home, profile)
    session = entry['session']
    ctx, _ = sync(session)
    present(session, ctx)
    m, token = rest(home)
    bot = bot_identity(home)
    history = m['call'](token, 'GET', f"/channels/{entry['channel']}/messages?limit=20") or []
    truth = {message['id']: message['author']['id'] == bot['id'] for message in history}
    got = evaluate(session, ctx, page(f"""const truth={json.dumps(truth)},bot={json.dumps(bot)};const l=lis();
return JSON.stringify({{composer:!!composer(),messages:l.length,
account:!!document.querySelector('[aria-label="User area"],section[class*="panels"]'),
identity:Object.keys(truth).filter(id=>li(id)).map(id=>({{id,expected:truth[id],detected:isBot(li(id),bot),author:author(li(id)),author_id:authorId(li(id))}}))}});"""))
    wrong = [row for row in got['identity'] if row['expected'] != row['detected']]
    ok = bool(got['composer'] and got['messages'] and got['account'] and got['identity'] and not wrong)
    print(json.dumps({'state': 'ok' if ok else 'drift', 'composer': got['composer'], 'messages': got['messages'],
                      'account': got['account'], 'authorship_checked': len(got['identity']), 'wrong': wrong[:5]}, ensure_ascii=False))
    return 0 if ok else 2


def stop(home, profile, everything):
    sessions = load_sessions(home)
    names = list(sessions) if everything else [profile]
    for name in names:
        entry = sessions.pop(name, None)
        if not entry:
            continue
        try:
            bsk('session', 'stop', entry['session'])
        except Refused:
            pass  # already gone; closing the profile below is still correct
        if entry.get('opened_by_qa'):
            subprocess.run(['helio', 'browser', 'close', '--profile', name], capture_output=True, text=True, timeout=60)
    save_sessions(home, sessions)
    print(json.dumps({'state': 'stopped', 'profiles': names}))
    return 0


def main(args, home=Path.home()):
    try:
        test_channel = os.environ.get('HELIO_TEST_CHANNEL', '').strip()
        if args.action == 'start':
            return start(home, args.profile, args.channel or test_channel)
        if args.action == 'run':
            opts = dict(o.split('=', 1) for o in args.opt or [] if '=' in o)
            if len(opts) != len(args.opt or []):
                raise Refused('--opt takes name=value')
            return run(home, args.profile, args.target[0], opts, args.channel, args.timeout, args.screenshot)
        if args.action in ('select', 'click'):
            if not args.message or not (args.menu if args.action == 'select' else args.button) or (args.action == 'select' and not args.option):
                raise Refused('select needs --message, --menu and --option; click needs --message and --button')
            return interact(home, args.profile, args.message, 'select' if args.action == 'select' else 'button',
                            args.menu or args.button, args.option, args.timeout, args.screenshot)
        if args.action == 'form':
            fields = [tuple(f.split('=', 1)) for f in args.field or [] if '=' in f]
            if not fields or len(fields) != len(args.field):
                raise Refused('form needs --field "Label=value"')
            return form(home, args.profile, fields, args.submit, args.timeout, args.screenshot, args.message)
        if args.action == 'read':
            return read(home, args.profile, args.message, args.screenshot)
        if args.action == 'where':
            m, token = rest(home)
            print(json.dumps(where(m['call'], token, args.target, os.environ.get('HELIO_TEST_CATEGORY', '').strip())))
            return 0
        if args.action == 'doctor':
            return doctor(home, args.profile)
        if args.action == 'stop':
            return stop(home, args.profile, args.all)
        raise Refused(f'unknown action {args.action}')
    except (Refused, Uncertain, HumanHold) as error:
        print(json.dumps({'state': type(error).__name__.lower(), 'error': str(error)}))
        return error.code
    except Exception as error:  # may follow input, so it is uncertain: inspect with read, never resend
        frame = traceback.extract_tb(error.__traceback__)[-1]
        print(json.dumps({'state': 'error', 'error': f'{type(error).__name__}: {error}', 'at': f'{frame.name}:{frame.lineno}'}))
        return 3


def add_parser(sub):
    qa = sub.add_parser('qa', help='live Elo Beta QA through BrowserSkill')
    qa.add_argument('action', choices=('start', 'run', 'select', 'click', 'form', 'read', 'where', 'doctor', 'stop'))
    qa.add_argument('target', nargs='*', help='run: the command; where: channel IDs')
    qa.add_argument('--profile', default='qa-a', choices=QA)
    qa.add_argument('--channel')
    qa.add_argument('--opt', action='append', help='run: name=value (repeatable)')
    qa.add_argument('--message'); qa.add_argument('--menu'); qa.add_argument('--option'); qa.add_argument('--button')
    qa.add_argument('--field', action='append', help='form: "Label=value" (repeatable)')
    qa.add_argument('--submit', default='Submit')
    qa.add_argument('--timeout', type=int, default=30)
    qa.add_argument('--screenshot')
    qa.add_argument('--all', action='store_true')
    return qa
