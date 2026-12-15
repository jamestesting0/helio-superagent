"""Copy owner-controlled environment and authorization files into the isolated runtime.

Shared by the root launcher (every start) and the root admin tool (deploy). Runs as root.
"""
import fcntl, grp, hashlib, json, os, pwd, re, secrets, stat, subprocess, sys, tempfile
from pathlib import Path

# Helio controls its home, so root must never follow a link there: every component is opened
# with O_NOFOLLOW and files are replaced by name inside that directory handle.


def agent_dir(HOME, rel):
    fd = os.open(HOME, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in Path(rel).parts:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd); fd = child
        return fd
    except BaseException:
        os.close(fd); raise


def write_agent_file(HOME, account, rel, data, mode=0o600, mtime=None):
    parent, name = os.path.split(rel)
    fd = agent_dir(HOME, parent); tmp = f'.{name}-{secrets.token_hex(6)}'
    try:
        out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        try:
            os.fchown(out, account.pw_uid, account.pw_gid); os.fchmod(out, mode)
            view = memoryview(data)
            while view:
                view = view[os.write(out, view):]
            if mtime is not None:
                os.utime(out, (mtime, mtime))
            os.fsync(out)
        finally:
            os.close(out)
        os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
    except BaseException:
        try: os.unlink(tmp, dir_fd=fd)
        except FileNotFoundError: pass
        raise
    finally:
        os.close(fd)


def read_agent_file(HOME, rel):
    """Regular file contents, or None when missing, a link, or not a regular file (a FIFO would block)."""
    parent, name = os.path.split(rel)
    try:
        fd = agent_dir(HOME, parent)
    except OSError:
        return None
    try:
        handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except OSError:
        return None
    finally:
        os.close(fd)
    with os.fdopen(handle, 'rb') as stream:
        return stream.read() if stat.S_ISREG(os.fstat(handle).st_mode) else None


def refresh(HOME, account):
    owner = pwd.getpwnam('james')
    lock = Path(owner.pw_dir) / '.config/helio/helio.lock'
    handle = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, 'a') as stream:
        if os.fstat(stream.fileno()).st_uid == 0:
            os.fchown(stream.fileno(), owner.pw_uid, owner.pw_gid)
        fcntl.flock(stream, fcntl.LOCK_EX)
        return refresh_locked(HOME, account)


def refresh_locked(HOME, account):
    sys.path.insert(0,'/opt/helio-beta-service/packages')
    from dotenv import dotenv_values
    owner=pwd.getpwnam('james');base=Path('/home/james/.dori/elobot')
    source=base/'env';info=source.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid!=owner.pw_uid or info.st_mode&0o077:raise RuntimeError('Owner environment permissions are unsafe')
    values=dotenv_values(source);token=values.get('DORI_DISCORD_TOKEN','');owner_id=values.get('DORI_DISCORD_OWNER_ID','')
    allowed=[x.strip() for x in values.get('DORI_DISCORD_ALLOWED','').split(',') if x.strip()]
    service_uri=dotenv_values('/etc/helio-beta-service/credential.env').get('MONGO_DB_URL')
    for name in ('env','beta.env','beta-mongo.env'):
        path=base/name;info=path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=owner.pw_uid or info.st_mode&0o077:raise RuntimeError('Owner environment file permissions are unsafe')
        if name!='env' and (not service_uri or dotenv_values(path).get('MONGO_DB_URL')!=service_uri):raise RuntimeError('Beta credential differs from the protected service; update the service before launch')
        write_agent_file(HOME,account,'.dori/elobot/'+name,path.read_bytes())
    policy=Path('/var/lib/helio-runtime-policy');policy.mkdir(mode=0o755,exist_ok=True)
    info=policy.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=0 or info.st_mode&0o022:raise RuntimeError('Policy directory permissions are unsafe')
    lists={}
    for name in ('trusted-users','release-approvers','report-channels'):
        path=base/name;info=path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=owner.pw_uid or info.st_mode&0o022:raise RuntimeError('Owner authorization file permissions are unsafe')
        content=path.read_text();items=[x.strip() for x in content.split(',') if x.strip()]
        if any(not re.fullmatch(r'\d{5,30}',x) for x in items):raise RuntimeError('Owner authorization file contains invalid IDs')
        lists[name]=items
        fd,tmp=tempfile.mkstemp(prefix='.'+name+'-',dir=policy)
        try:
            os.fchmod(fd,0o644)
            with os.fdopen(fd,'w') as stream:stream.write(','.join(items)+'\n');stream.flush();os.fsync(stream.fileno())
            os.replace(tmp,policy/name)
        finally:
            if os.path.exists(tmp):os.unlink(tmp)
    snapshot_path = base / 'policy/policy.json'
    snapshot = json.loads(snapshot_path.read_text())
    public = snapshot.get('values')
    forbidden = {'DORI_DISCORD_TOKEN', 'BOT_BETA_TOKEN', 'COC_API_PASSWORD', 'HELPER_API_KEY', 'HELIO_BETA_MONGO_URL',
                 'HELIO_PROD_READ_MONGO_URL', 'HELIO_RELEASE_GITHUB_TOKEN'}
    if (snapshot.get('version') != 1 or not isinstance(public, dict) or
        any(not isinstance(key, str) or not isinstance(value, str) for key, value in public.items()) or
        forbidden.intersection(public) or public.get('DORI_DISCORD_OWNER_ID') != owner_id or
        snapshot.get('revision') != hashlib.sha256(json.dumps(public, sort_keys=True, separators=(',', ':')).encode()).hexdigest() or
        any(public.get(key) != ','.join(lists[name]) for name, key in
            (('trusted-users', 'HELIO_TRUSTED_USERS'), ('report-channels', 'HELIO_REPORT_CHANNELS'),
             ('release-approvers', 'HELIO_RELEASE_APPROVERS')))):
        raise RuntimeError('Owner policy snapshot is invalid; run helio update')
    lane_settings = {'revision': snapshot['revision'], 'maxWorkers': int(public['HELIO_MAX_WORKERS']),
                     'hibernateAfterMin': int(public['HELIO_HIBERNATE_AFTER_MIN']),
                     'prCustody': public.get('HELIO_PR_CUSTODY', 'off') == 'on',
                     'laneProfile': public.get('HELIO_LANE_PROFILE', 'thorough')}
    for name, content in (('lane-settings.json', lane_settings), ('policy.json', snapshot)):
        fd, tmp = tempfile.mkstemp(prefix='.' + name + '-', dir=policy)
        try:
            os.fchmod(fd, 0o644)
            with os.fdopen(fd, 'w') as stream:
                json.dump(content, stream, sort_keys=True)
                stream.write('\n'); stream.flush(); os.fsync(stream.fileno())
            os.replace(tmp, policy / name)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
    bind_policy_links(HOME)
    if not token or not re.fullmatch(r'\d{5,30}',owner_id) or any(not re.fullmatch(r'\d{5,30}',x) for x in allowed):raise RuntimeError('Owner Discord configuration is invalid')
    release_auth={'token':token,'owner':owner_id,'trusted':lists['trusted-users'],'allowed':allowed}
    owner_config=Path(owner.pw_dir)/'.config/helio/helio.env'
    try:
        cfg_fd=os.open(owner_config,os.O_RDONLY|os.O_NOFOLLOW)
    except OSError:
        cfg_fd=-1
    if cfg_fd>=0:
        try:
            with os.fdopen(cfg_fd,'r') as cfg_stream:
                cfg_info=os.fstat(cfg_stream.fileno())
                if stat.S_ISREG(cfg_info.st_mode) and cfg_info.st_uid==owner.pw_uid and not (cfg_info.st_mode&0o077):
                    gh_token=(dotenv_values(stream=cfg_stream).get('HELIO_RELEASE_GITHUB_TOKEN') or '').strip()
                    if gh_token and not re.search(r'\s',gh_token):release_auth['github_token']=gh_token
        except OSError:pass
    directory=Path('/etc/helio-release-service');release_gid=grp.getgrnam('helio-release').gr_gid
    fd,tmp=tempfile.mkstemp(prefix='.auth-',dir=directory)
    try:
        os.fchown(fd,0,release_gid);os.fchmod(fd,0o640)
        with os.fdopen(fd,'w') as stream:
            json.dump(release_auth,stream)
            stream.write('\n');stream.flush();os.fsync(stream.fileno())
        os.replace(tmp,directory/'auth.json')
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
    try:
        reader=pwd.getpwnam('helio-reader')
    except KeyError:
        reader=None  # production reads are not installed on this machine
    if reader:
        install_prod_read(base,owner.pw_uid,{'token':token,'owner':owner_id,
                          'channels':[x.strip() for x in values.get('DORI_DISCORD_TRUSTED_CHANNELS','').split(',') if x.strip()]},
                          reader)
    return policy


def publish(directory, name, data, uid, gid, mode):
    fd, tmp = tempfile.mkstemp(prefix='.' + name + '-', dir=directory)
    try:
        os.fchown(fd, uid, gid); os.fchmod(fd, mode)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data); stream.flush(); os.fsync(stream.fileno())
        os.replace(tmp, directory / name)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)


def install_prod_read(base, owner_uid, config, reader, directory=Path('/etc/helio-prod-read'),
                      systemctl=lambda *a: subprocess.run(['systemctl', *a, 'helio-prod-read.service'],
                                                          capture_output=True, timeout=60)):
    """Give helio-prod-read.service the owner's read-only credential and who may ask. Nothing here reaches the agent
    home. An empty credential stops the service; a changed one restarts it."""
    from dotenv import dotenv_values
    source = base / 'prod-read.env'
    url = ''
    if source.exists():
        info = source.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != owner_uid or info.st_mode & 0o077:
            raise RuntimeError('Owner production read credential permissions are unsafe')
        url = dotenv_values(source).get('MONGO_DB_URL') or ''
    directory.mkdir(mode=0o750, exist_ok=True)
    # The administration service sees this directory read-only during ordinary policy refreshes.
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise RuntimeError('Unsafe production reader directory')
    if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (os.geteuid(), reader.pw_gid, 0o750):
        os.chown(directory, os.geteuid(), reader.pw_gid)
        os.chmod(directory, 0o750)
    credential = directory / 'credential.env'
    before = credential.read_bytes() if credential.exists() else None
    if not url:
        # Stopped first, so no request is answered between removing the files and the service exiting.
        if systemctl('stop').returncode != 0:
            raise RuntimeError('Could not stop helio-prod-read.service after the production read credential was removed')
        credential.unlink(missing_ok=True)
        (directory / 'auth.json').unlink(missing_ok=True)
        return
    auth = directory / 'auth.json'
    data = (json.dumps(config) + '\n').encode()
    existing = auth.lstat() if auth.exists() else None
    if (not existing or not stat.S_ISREG(existing.st_mode) or
            (existing.st_uid, existing.st_gid, stat.S_IMODE(existing.st_mode)) != (os.geteuid(), reader.pw_gid, 0o640)
            or auth.read_bytes() != data):
        publish(directory, 'auth.json', data, os.geteuid(), reader.pw_gid, 0o640)
    content = f'MONGO_DB_URL={url}\n'.encode()
    if content != before:
        publish(directory, 'credential.env', content, reader.pw_uid, reader.pw_gid, 0o600)
    result = systemctl('restart' if content != before else 'start')
    if result.returncode != 0:
        # Production reads are optional: Helio still starts, and `helio prod health` reports the service down.
        print('warning: helio-prod-read.service did not start: '
              + (result.stderr or b'').decode(errors='replace').strip()[:300], file=sys.stderr)


def bind_policy_links(HOME):
    """Old wrappers follow stable directory publication instead of pinned file inodes."""
    directory = agent_dir(HOME, '.dori/elobot')
    try:
        for name in ('trusted-users', 'release-approvers', 'report-channels'):
            temporary = f'.{name}-{secrets.token_hex(6)}'
            try:
                os.symlink('policy/' + name, temporary, dir_fd=directory)
                os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
            finally:
                try: os.unlink(temporary, dir_fd=directory)
                except FileNotFoundError: pass
    finally:
        os.close(directory)

