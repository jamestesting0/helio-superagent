#!/usr/bin/env python3
"""Root-owned launcher for Helio's isolated WSL runtime.

Only invoke from the root-owned helio-isolated systemd scope. Firewall rules
are installed before any unprivileged process is started and remain restrictive
if this supervisor is killed abruptly.
"""
import fcntl, grp, json, os, pty, pwd, re, runpy, select, signal, socket, stat, struct, subprocess, sys, tempfile, termios, tty
from pathlib import Path

SCOPE='/system.slice/helio-isolated.scope'
CHAIN='HELIO_AGENT_EGRESS'
HOME='/var/lib/helio-agent/home'
def protected_mounts(home):
    # Helio's code, installed files and config are read-only inside the sandbox; only state/ and backups/ are written there.
    # Directories are bound so files replaced by a host-side deploy stay visible.
    return ['--bind',home,'/home/james',
            '--ro-bind',home+'/helio-agent','/home/james/helio-agent',
            '--ro-bind',home+'/.dori/elobot','/home/james/.dori/elobot',
            '--ro-bind',home+'/.dori/discord-inbound','/home/james/.dori/discord-inbound',
            '--bind',home+'/.dori/elobot/state','/home/james/.dori/elobot/state',
            '--bind',home+'/.dori/elobot/backups','/home/james/.dori/elobot/backups']
if os.geteuid()!=0:raise SystemExit('Helio isolation launcher requires root')
if not any(line.split(':',2)==['0','',SCOPE] for line in Path('/proc/self/cgroup').read_text().splitlines()):
    raise SystemExit('Helio isolation launcher requires the dedicated systemd scope')
account=pwd.getpwnam('helio-agent');uid=str(account.pw_uid);gid=str(account.pw_gid)
def fw(binary,*args,check=True):
    return subprocess.run([binary,'-w',*args],check=check,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
if fw('iptables','-S',CHAIN,check=False).returncode==0:raise SystemExit('Existing Helio firewall chain needs inspection before startup')
if subprocess.run(['pgrep','-u',uid],stdout=subprocess.DEVNULL).returncode==0:raise SystemExit('The dedicated Helio account already has processes')
if not Path(HOME).is_dir() or Path(HOME).stat().st_uid!=account.pw_uid:raise SystemExit('Isolated home is not provisioned')

def prod_read_mount():
    """Bind the production read service's socket directory. It is created here, before the service may run, so
    the same directory (kept by RuntimeDirectoryPreserve) stays visible when the service starts or restarts later."""
    try:
        reader=pwd.getpwnam('helio-reader')
    except KeyError:
        return []  # production reads are not installed on this machine
    directory=Path('/run/helio-prod-read')
    if not directory.exists():
        directory.mkdir(mode=0o750)
    os.chown(directory,reader.pw_uid,account.pw_gid);os.chmod(directory,0o750)
    return ['--ro-bind',str(directory),str(directory)]
def refresh_owner_policy():
    """Copy owner-controlled authorization files into root-protected mounts."""
    return runpy.run_path(str(Path(__file__).resolve().parent/'helio_owner_policy.py'))['refresh'](HOME,account)

NS_GET_USERNS=0xb701  # ioctl from linux/nsfs.h: fd of the user namespace that owns a namespace

def netns_owner(pid):
    # bwrap nests the sandboxed process in a second user namespace that has no
    # rights over the network namespace; slirp4netns must join the owning one.
    fd=os.open(f'/proc/{pid}/ns/net',os.O_RDONLY)
    try:return fcntl.ioctl(fd,NS_GET_USERNS)
    finally:os.close(fd)

def wait_byte(fd,proc,seconds=20):
    ready,_,_=select.select([fd],[],[],seconds)
    if not ready:raise RuntimeError('Sandbox setup timed out')
    if not os.read(fd,1):raise RuntimeError('Sandbox network failed to start')

def info_json(fd,seconds=20):
    result=b''
    while len(result)<65536:
        ready,_,_=select.select([fd],[],[],seconds)
        if not ready:raise RuntimeError('Sandbox setup timed out')
        part=os.read(fd,4096)
        if not part:raise RuntimeError('Sandbox failed to report its PID')
        result+=part
        try:return json.loads(result)
        except json.JSONDecodeError:pass
    raise RuntimeError('Invalid sandbox setup response')

def dimensions(master):
    try:
        size=fcntl.ioctl(sys.stdin.fileno(),termios.TIOCGWINSZ,b'\0'*8)
        fcntl.ioctl(master,termios.TIOCSWINSZ,size)
    except (OSError,ValueError):pass

def relay(master,proc):
    stdin=sys.stdin.fileno();stdout=sys.stdout.fileno();saved=None
    if os.isatty(stdin):saved=termios.tcgetattr(stdin);tty.setraw(stdin)
    dimensions(master)
    old_winch=signal.getsignal(signal.SIGWINCH)
    signal.signal(signal.SIGWINCH,lambda *_:dimensions(master))
    try:
        while proc.poll() is None:
            inputs=[master]
            if stdin is not None:inputs.append(stdin)
            ready,_,_=select.select(inputs,[],[],.2)
            if master in ready:
                try:data=os.read(master,65536)
                except OSError:break
                if not data:break
                os.write(stdout,data)
            if stdin is not None and stdin in ready:
                data=os.read(stdin,65536)
                if data:os.write(master,data)
                else:stdin=None
        while select.select([master],[],[],0)[0]:
            try:data=os.read(master,65536)
            except OSError:break
            if not data:break
            os.write(stdout,data)
    finally:
        signal.signal(signal.SIGWINCH,old_winch)
        if saved is not None:
            # A stopped TUI cannot disable its mouse reporting or leave its alternate screen.
            try:os.write(stdout,b'\x1b[?9l\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1005l\x1b[?1006l\x1b[?1015l\x1b[?1004l\x1b[?2004l\x1b[?1049l\x1b[?25h\x1b[0m')
            finally:termios.tcsetattr(sys.stdin.fileno(),termios.TCSAFLUSH,saved)

def child_tty():
    os.setsid()
    fcntl.ioctl(0,termios.TIOCSCTTY,0)

workspace_module = runpy.run_path(str(Path(__file__).resolve().with_name("helio_workspace.py")))
workspace = workspace_module["Workspace"](workspace_module["STATE"])
desktop_ticket = sys.argv[2] if len(sys.argv) == 3 and sys.argv[1] == "--desktop-start" else ""
if "--desktop-start" in sys.argv and not re.fullmatch(r"[0-9a-f]{32}", desktop_ticket):
    raise SystemExit("Invalid desktop launch ticket")
mode = ("start" if "--start" in sys.argv or desktop_ticket else "resume" if "--resume" in sys.argv
        else "shell" if len(sys.argv) == 1 else "maintenance")
admitted = False
made=hooked=v6=False
sandbox=network=None; master=slave=None
old_term=signal.getsignal(signal.SIGTERM)
old_hup=signal.getsignal(signal.SIGHUP)
def interrupted(signum, _frame):
    # Windows Terminal keeps gracefully configured tabs open on a nonzero exit.
    if signum == signal.SIGTERM:
        raise SystemExit(0)
    raise KeyboardInterrupt
signal.signal(signal.SIGTERM,interrupted)
signal.signal(signal.SIGHUP,interrupted)
try:
    workspace.begin_launcher(mode, desktop_ticket)
    admitted = True
    policy=refresh_owner_policy()
    for writable in ('.dori/elobot/state','.dori/elobot/backups'):
        directory=Path(HOME,writable)
        if not directory.is_dir():
            directory.mkdir(mode=0o700);os.chown(directory,account.pw_uid,account.pw_gid)
    if mode in ('start', 'resume') and not desktop_ticket:
        runpy.run_path(str(Path(__file__).resolve().parent/'helio_admin_lifecycle.py'))['report'](True)
    fw('iptables','-N',CHAIN);made=True
    fw('iptables','-A',CHAIN,'-m','addrtype','--dst-type','LOCAL','-j','REJECT')
    for net in ('0.0.0.0/8','10.0.0.0/8','100.64.0.0/10','127.0.0.0/8','169.254.0.0/16','172.16.0.0/12','192.168.0.0/16','198.18.0.0/15','224.0.0.0/4','240.0.0.0/4'):
        fw('iptables','-A',CHAIN,'-d',net,'-j','REJECT')
    fw('iptables','-A',CHAIN,'-j','RETURN')
    fw('iptables','-I','OUTPUT','1','-m','owner','--uid-owner',uid,'-j',CHAIN);hooked=True
    fw('ip6tables','-I','OUTPUT','1','-m','owner','--uid-owner',uid,'-j','REJECT');v6=True
    with tempfile.TemporaryDirectory(prefix='helio-sandbox-',dir='/run') as control:
        os.chown(control,account.pw_uid,account.pw_gid);os.chmod(control,0o700)
        dns=Path(control,'resolv.conf');dns.write_text('nameserver 1.1.1.1\noptions timeout:2 attempts:1\n');os.chown(dns,account.pw_uid,account.pw_gid)
        check=Path(control,'check.py');check.write_text('''import os,socket,subprocess\nfrom pathlib import Path\nassert os.getuid()==999\nassert not Path("/home/james/PythonProjects/elo-bot/.env").exists()\nassert not Path("/home/james/.ssh").exists()\nassert not Path("/mnt/c/Windows/System32/wsl.exe").exists()\ns=socket.socket(socket.AF_UNIX);s.connect("/run/helio-beta-service/maintenance.sock");s.close()\nassert subprocess.run(["/home/james/PythonProjects/elo-bot/.venv/bin/python","--version"],stdout=subprocess.DEVNULL).returncode==0\nassert subprocess.run(["/home/james/.bun/bin/omo","--version"],stdout=subprocess.DEVNULL).returncode==0\nsocket.getaddrinfo("github.com",443)\nprint("Isolated runtime basic checks passed.")\n''');os.chown(check,account.pw_uid,account.pw_gid)
        info_r,info_w=os.pipe()
        if '--connectivity-check' in sys.argv[1:]:
            command=['/home/james/PythonProjects/elo-bot/.venv/bin/python','/home/james/.cache/test_isolated_connectivity.py']
        elif '--suite-check' in sys.argv[1:]:
            command=['/home/james/.bun/bin/bun','test','/home/james/helio-agent/vendor/dori-mode/scripts/test/helio-lifecycle.test.ts','/home/james/helio-agent/vendor/dori-mode/scripts/test/helio-model.test.ts']
        elif '--sync-check' in sys.argv[1:]:
            # In the isolated home ~/.local/bin/helio is the inner helio-wsl command, never the host wrapper.
            command=['/usr/bin/python3','/home/james/helio-agent/scripts/sync-install.py','--apply','--update-launcher']
        elif '--worker-check' in sys.argv[1:]:
            command=['/home/james/PythonProjects/elo-bot/.venv/bin/python','/home/james/.cache/test_isolated_worker.py']
        elif '--model-check' in sys.argv[1:]:
            command=['/home/james/PythonProjects/elo-bot/.venv/bin/python','/home/james/.cache/test_isolated_model.py']
        elif '--integration-check' in sys.argv[1:]:
            command=['/home/james/PythonProjects/elo-bot/.venv/bin/python','/home/james/.cache/test_sandbox_client.py']
        elif '--check' in sys.argv[1:]:
            command=['/usr/bin/python3','/control/check.py']
        else:
            command=['/usr/bin/python3','/home/james/helio-agent/scripts/helio_isolated_start.py',mode]
        cmd=['setpriv','--reuid',uid,'--regid',gid,'--clear-groups','--no-new-privs','bwrap',
             '--unshare-user','--unshare-pid','--unshare-ipc','--unshare-uts','--unshare-net','--unshare-cgroup-try','--die-with-parent','--info-fd',str(info_w),
             '--clearenv','--setenv','HOME','/home/james','--setenv','USER','helio-agent','--setenv','LOGNAME','helio-agent','--setenv','SHELL','/bin/bash',
             '--setenv','TERM',os.environ.get('TERM','xterm-256color'),'--setenv','PATH','/home/james/.bun/bin:/home/james/.local/bin:/usr/bin:/bin',
             '--setenv','XDG_RUNTIME_DIR','/run/user/'+uid,'--setenv','WAYLAND_DISPLAY','wayland-0',
             '--ro-bind','/usr','/usr','--symlink','usr/bin','/bin','--symlink','usr/lib','/lib','--symlink','usr/lib64','/lib64',
             '--dir','/etc','--ro-bind','/etc/alternatives','/etc/alternatives','--ro-bind','/etc/ssl','/etc/ssl','--ro-bind','/etc/fonts','/etc/fonts','--ro-bind','/etc/machine-id','/etc/machine-id','--ro-bind','/etc/hosts','/etc/hosts','--ro-bind','/etc/nsswitch.conf','/etc/nsswitch.conf','--ro-bind','/etc/passwd','/etc/passwd','--ro-bind','/etc/group','/etc/group','--ro-bind',str(dns),'/etc/resolv.conf',
             '--dir','/home',*protected_mounts(HOME),'--dir','/mnt','--dir','/run','--dir','/run/user','--dir','/run/user/'+uid,'--chmod','0700','/run/user/'+uid,
             '--ro-bind','/mnt/wslg/runtime-dir/wayland-0','/run/user/'+uid+'/wayland-0',
             # Bind stable directories so broker socket replacements remain visible.
             '--ro-bind','/run/helio-beta-service','/run/helio-beta-service',
             '--ro-bind','/run/helio-release-service','/run/helio-release-service',*prod_read_mount(),
              '--ro-bind',str(policy),'/home/james/.dori/elobot/policy',
             '--tmpfs','/tmp','--proc','/proc','--dev','/dev','--bind',control,'/control','--chdir','/home/james/PythonProjects/elo-bot',
             '--','/bin/sh','-c','while [ ! -f /control/ready ]; do sleep 0.1; done; exec "$@"','helio',*command]
        interactive=not any(x in sys.argv[1:] for x in ('--check','--integration-check','--model-check','--worker-check','--sync-check','--suite-check','--connectivity-check'))
        if interactive:
            if not os.isatty(sys.stdin.fileno()):raise RuntimeError('Interactive Helio needs a terminal')
            master,slave=pty.openpty()
            sandbox=subprocess.Popen(cmd,pass_fds=(info_w,),stdin=slave,stdout=slave,stderr=slave,preexec_fn=child_tty)
            os.close(slave);slave=None
        else:
            sandbox=subprocess.Popen(cmd,pass_fds=(info_w,),stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        os.close(info_w)
        try:info=info_json(info_r)
        finally:os.close(info_r)
        owner=netns_owner(info['child-pid'])
        slirp_log=tempfile.TemporaryFile()
        ready_r,ready_w=os.pipe()
        try:
            network=subprocess.Popen(['setpriv','--reuid',uid,'--regid',gid,'--clear-groups','--no-new-privs','slirp4netns','--configure','--disable-host-loopback','--userns-path',f'/proc/self/fd/{owner}','--ready-fd',str(ready_w),str(info['child-pid']),'tap0'],pass_fds=(ready_w,owner),stdout=subprocess.DEVNULL,stderr=slirp_log)
        finally:os.close(owner)
        os.close(ready_w)
        try:wait_byte(ready_r,network)
        except RuntimeError as error:
            slirp_log.seek(0);detail=slirp_log.read()[-500:].decode(errors='replace').strip()
            raise RuntimeError(f'{error}: {detail}' if detail else str(error)) from None
        finally:os.close(ready_r)
        Path(control,'ready').touch()
        if interactive:relay(master,sandbox);code=sandbox.wait(timeout=15)
        else:
            out,err=sandbox.communicate(timeout=120)
            if out:print(out,end='')
            if sandbox.returncode and err:print(err,file=sys.stderr,end='')
            code=sandbox.returncode
        sys.exit(code or 0)
except (OSError,RuntimeError,subprocess.SubprocessError) as error:
    print('HELIO_ISOLATION_ERROR:',str(error),file=sys.stderr);sys.exit(1)
except KeyboardInterrupt:
    print('\nHelio isolation stopped.',file=sys.stderr);sys.exit(130)
finally:
    signal.signal(signal.SIGTERM,old_term)
    signal.signal(signal.SIGHUP,old_hup)
    if sandbox is not None and sandbox.poll() is None:
        sandbox.terminate()
        try:sandbox.wait(timeout=5)
        except subprocess.TimeoutExpired:sandbox.kill();sandbox.wait()
    if network is not None and network.poll() is None:
        network.terminate()
        try:network.wait(timeout=5)
        except subprocess.TimeoutExpired:network.kill();network.wait()
    if master is not None:os.close(master)
    if slave is not None:os.close(slave)
    if v6:fw('ip6tables','-D','OUTPUT','-m','owner','--uid-owner',uid,'-j','REJECT',check=False)
    if hooked:fw('iptables','-D','OUTPUT','-m','owner','--uid-owner',uid,'-j',CHAIN,check=False)
    if made:
        fw('iptables','-F',CHAIN,check=False);fw('iptables','-X',CHAIN,check=False)
    if admitted and mode != 'maintenance':
        workspace.finish_launcher()
