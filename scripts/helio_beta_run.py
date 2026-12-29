#!/usr/bin/env python3
"""Start beta with the scoped environment; never source a production .env.

The boundary is what beta is given, not what its code says: the beta bot token without the production one, and a
database login that MongoDB reports can reach elo_beta only. Elo Bot's source and layout are never inspected."""
import fcntl,json,os,pwd,runpy,shutil,stat,subprocess,time,urllib.request
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

class RunError(Exception):pass

KEEP_MERGED_S=2*86400  # merged checkouts older than this are removed on the next launch

def in_scope(home: Path, cwd: Path) -> Path:
    project=(home/'PythonProjects/elo-bot').resolve()
    worktrees=(home/'.dori/elobot/state/worktrees').resolve()
    cwd=cwd.resolve()
    if not (cwd==project or cwd.is_relative_to(worktrees)):
        raise RunError('start beta only from the isolated checkout or a Helio worktree')
    return cwd

def discord_bot_id(token: str) -> str:
    request=urllib.request.Request('https://discord.com/api/v10/users/@me',
                                   headers={'Authorization':'Bot '+token,'User-Agent':'DiscordBot (https://discord.com, 1.0)'})
    with urllib.request.urlopen(request,timeout=15) as response:return str(json.load(response).get('id',''))

# Runs in Elo Bot's interpreter, which has the MongoDB driver; the URI arrives on stdin. Only an exception's type is
# reported: a driver message about a malformed URI can quote part of the password.
PROBE=r'''
import json, sys
try:
    import certifi
    from pymongo import MongoClient
    client = MongoClient(sys.stdin.read(), tls=True, tlsCAFile=certifi.where(), serverSelectionTimeoutMS=7000,
                         connectTimeoutMS=7000)
    try:
        info = client["elo_beta"].command({"connectionStatus": 1, "showPrivileges": True})
    finally:
        client.close()
    print(json.dumps({"auth": info.get("authInfo")}, default=str))
except Exception as error:
    print(json.dumps({"error": type(error).__name__}))
'''

def database_probe(python: str, uri: str):
    """Whether this exact login is limited to elo_beta, as MongoDB itself reports its privileges."""
    result=subprocess.run([python,'-I','-c',PROBE],input=uri,capture_output=True,text=True,timeout=60)
    try:data=json.loads(result.stdout.strip().splitlines()[-1])
    except (IndexError,ValueError):raise RunError(f'the beta database check could not run (exit {result.returncode})') from None
    if 'error' in data:raise RunError(f"could not check the beta database login ({data['error']})")
    return runpy.run_path(str(Path(__file__).with_name('helio-beta.py')))['evaluate_privileges'](data['auth'])

def environment(home: Path, uid: int, probe=database_probe, identify=discord_bot_id):
    """The interpreter and beta-only environment, once the beta files, the bot token and the database login check out."""
    beta=home/'.dori/elobot/beta.env';mongo=home/'.dori/elobot/beta-mongo.env'
    for path in (beta,mongo):
        info=path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=uid or info.st_mode&0o077:raise RunError('beta environment permissions are unsafe')
    # Helio renders both files; its own parser reads them, so the runtime's system Python needs no python-dotenv.
    parse=runpy.run_path(str(Path(__file__).with_name('helio_config.py')))['parse']
    try:settings=parse(beta.read_text());restricted=parse(mongo.read_text()).get('MONGO_DB_URL')
    except ValueError as error:raise RunError(f'beta settings are malformed ({error}); run helio update') from None
    if not restricted or settings.get('MONGO_DB_URL')!=restricted or not settings.get('BOT_BETA_TOKEN') or settings.get('BOT_MAIN_TOKEN'):
        raise RunError('beta environment does not match the restricted credential or beta identity')
    # A production token pasted as the beta one would put beta's code on the live bot: ask Discord whose token it is.
    expected=os.environ.get('HELIO_BETA_BOT_ID','')
    python=(home/'PythonProjects/elo-bot').resolve()/'.venv/bin/python'
    if not expected:
        try:actual=identify(settings['BOT_BETA_TOKEN'])
        except Exception as error:raise RunError(f'could not confirm the beta bot token with Discord ({type(error).__name__})') from None
        raise RunError(f"BOT_BETA_TOKEN belongs to bot {actual or 'unknown'}, not Elo Beta (HELIO_BETA_BOT_ID=unset)")
    if not python.is_file() or not os.access(python,os.X_OK):
        try:actual=identify(settings['BOT_BETA_TOKEN'])
        except Exception as error:raise RunError(f'could not confirm the beta bot token with Discord ({type(error).__name__})') from None
        if actual!=expected:
            raise RunError(f"BOT_BETA_TOKEN belongs to bot {actual or 'unknown'}, not Elo Beta (HELIO_BETA_BOT_ID={expected})")
        raise RunError('isolated beta Python is unavailable')
    # Verify Discord bot identity and MongoDB beta-only privilege scope concurrently.
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as pool:
        id_fut=pool.submit(identify,settings['BOT_BETA_TOKEN'])
        db_fut=pool.submit(probe,str(python),restricted)
        try:actual=id_fut.result()
        except Exception as error:raise RunError(f'could not confirm the beta bot token with Discord ({type(error).__name__})') from None
        if actual!=expected:
            raise RunError(f"BOT_BETA_TOKEN belongs to bot {actual or 'unknown'}, not Elo Beta (HELIO_BETA_BOT_ID={expected})")
        try:safe,detail=db_fut.result()
        except RunError:raise
        except Exception as error:raise RunError(f'could not check the beta database login ({type(error).__name__})') from None
    if not safe:raise RunError('the beta database login is not limited to elo_beta: '+detail)
    env=dict(os.environ)
    for name in ('BOT_MAIN_TOKEN','MONGO_DB_URL','DORI_DISCORD_TOKEN','HELIO_PROD_READ_MONGO_URL','HELIO_RELEASE_GITHUB_TOKEN'):
        env.pop(name,None)
    env.update({k:v for k,v in settings.items() if v is not None and k not in ('BOT_MAIN_TOKEN','DORI_DISCORD_TOKEN')})
    env['PYTHONUNBUFFERED']='1'
    return str(python),env

def prepare(home: Path, cwd: Path, broker_ok: bool, uid: int, entry: str, probe=database_probe, identify=discord_bot_id):
    try:agent=pwd.getpwnam('helio-agent')
    except KeyError:raise RunError('isolated account unavailable') from None
    if uid!=agent.pw_uid or not broker_ok:raise RunError('beta launch requires the isolated runtime and protected service')
    cwd=in_scope(home,cwd)
    script=(cwd/entry).resolve()
    if not script.is_relative_to(cwd) or not script.is_file():
        raise RunError(f'the beta entry file {entry} (HELIO_BETA_ENTRY in helio.env) is missing in this checkout')
    python,env=environment(home,uid,probe,identify)
    return python,str(script),env

def git(cwd: Path, *args, check=True):
    result=subprocess.run(['git','-C',str(cwd),*args],capture_output=True,text=True,timeout=120)
    if check and result.returncode:raise RunError(f"git {args[0]} failed: {(result.stderr or result.stdout).strip()[-300:]}")
    return result

def in_use(path: Path) -> bool:
    """Whether a process (a beta still running) works inside this checkout."""
    for process in Path('/proc').iterdir():
        if not process.name.isdigit():continue
        try:
            if Path(os.readlink(process/'cwd')).is_relative_to(path):return True
        except OSError:continue
    return False

def remove_worktree(cwd: Path, path: Path):
    git(cwd,'worktree','remove','--force',str(path),check=False)
    shutil.rmtree(path,ignore_errors=True)
    git(cwd,'worktree','prune',check=False)

def fetch_main(cwd: Path) -> int:
    """git's exit code for updating origin/main from the remote. The refspec is explicit: one configured for other
    branches would fetch into FETCH_HEAD alone and leave origin/main as old as it was."""
    return git(cwd,'fetch','-q','origin','+refs/heads/main:refs/remotes/origin/main',check=False).returncode

def with_main(home: Path, cwd: Path, fetch=True, clock=time.time, busy=in_use) -> Path:
    """The checkout beta runs: this one when it already contains origin/main, otherwise a local merge of it with
    main (never pushed). Main carries the guards that keep beta off production, such as the inactive-thread cleanup
    only the main bot runs, so a branch behind main is not run as it is."""
    # An older fetched main can lack a guard current main has, so beta does not start without the current one.
    if fetch and fetch_main(cwd):
        raise RunError('could not fetch origin/main; beta starts only with current main merged, try again shortly')
    if git(cwd,'rev-parse','-q','--verify','origin/main',check=False).returncode:
        raise RunError('this checkout has no origin/main to compare against, and fetching it failed')
    if git(cwd,'merge-base','--is-ancestor','origin/main','HEAD',check=False).returncode==0:return cwd
    # The merge is made from the last commit, so changes not yet committed here would not be what beta runs.
    pending=git(cwd,'status','--porcelain').stdout.splitlines()
    if pending:
        raise RunError('this branch is behind main, so beta runs its last commit merged with main, which leaves out '
                       f"what is not committed here ({', '.join(line[3:] for line in pending[:5])}); commit it first")
    head=git(cwd,'rev-parse','HEAD').stdout.strip();main=git(cwd,'rev-parse','origin/main').stdout.strip()
    root=home/'.dori/elobot/state/worktrees/.beta';root.mkdir(parents=True,exist_ok=True)
    # Two launches at once would add and merge the same checkout concurrently.
    with (root/'.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        for old in root.iterdir():
            if old.is_dir() and clock()-old.stat().st_mtime>KEEP_MERGED_S and not busy(old):remove_worktree(cwd,old)
        target=root/f'{head[:12]}-{main[:12]}'
        # --no-ff below makes every checkout a merge whose second parent is main, even for a branch main contains.
        # Reused only as made: an edit left in it would run under the same reported revision.
        if target.is_dir() and git(target,'rev-parse','HEAD^2',check=False).stdout.strip()==main and \
                not git(target,'status','--porcelain').stdout.strip():
            os.utime(target)
            return target
        if busy(target):raise RunError(f'a beta is still running in {target}; stop it before starting another')
        remove_worktree(cwd,target)
        git(cwd,'worktree','add','-q','--detach',str(target),head)
        # The SHA read above, not origin/main: another fetch may have moved it since, and the name must stay true.
        merged=git(target,'-c','user.name=Helio','-c','user.email=helio@localhost','merge','-q','--no-ff','--no-edit',
                   main,check=False)
        if merged.returncode:
            conflicts=git(target,'diff','--name-only','--diff-filter=U',check=False).stdout.split()
            remove_worktree(cwd,target)
            raise RunError('this branch conflicts with current main'+(f" in {', '.join(conflicts[:8])}" if conflicts else '')
                           +'; merge origin/main into the branch, resolve it, then run beta again')
        return target

def sync_environment(home: Path):
    """Beta uses the shared interpreter: bring it to main's reviewed requirements first, as submit does. A beta
    branch's own requirement changes are never installed into the interpreter every lane shares."""
    verification=runpy.run_path(str(Path(__file__).with_name('helio_pr_verification.py')))
    try:verification['ensure_environment']((home/'PythonProjects/elo-bot').resolve())
    except verification['Refused'] as error:raise RunError(str(error)) from None

def start(home: Path,check=False):
    entry=os.environ.get('HELIO_BETA_ENTRY')
    if not entry:raise RunError('HELIO_BETA_ENTRY is not set; run helio update to render it from helio.env')
    client=runpy.run_path(str(Path(__file__).with_name('helio_beta_client.py')))
    source=in_scope(home,Path.cwd())
    with ThreadPoolExecutor(max_workers=1) as pool:
        healthy=pool.submit(client['healthy'])
        checkout=with_main(home,source)
        python,script,env=prepare(home,checkout,healthy.result(),os.getuid(),entry)
    if check:
        where='' if checkout==Path.cwd().resolve() else f' in {checkout} (this branch merged with current main, local only)'
        print(f'Beta launch configuration: isolated account, beta identity and a database login limited to elo_beta '
              f'verified; would run {entry}{where}; bot not started.')
        return 0
    sync_environment(home)
    os.chdir(checkout)
    os.execve(python,[python,'-u',script],env)
