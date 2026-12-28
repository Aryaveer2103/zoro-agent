"""Test-only provisioning for the D118 isolated browser on real WSL2/Bubblewrap.

The production browser is the owner's pinned Chromium under /opt/zoro-browser; nothing here
installs or downloads one. Instead a small stub "browser" is placed, root-owned and read-only,
under a disposable /var/lib/zoro-p8-tests/<id>/browser root, with its hashes recorded exactly as an
owner record would be, and the hashed launcher is pointed at that root (the Phase 8 test pattern).
Every production guard runs unchanged: pin verification, the browser sandbox, the CDP allowlist,
the in-sandbox relay, the egress channels to the host trust gate and unit teardown.

The stub speaks the CDP pipe (NUL-terminated JSON on fds 3/4) and answers with what it can see,
so the tests observe the sandbox from inside it.
"""

import asyncio
import contextlib
import json
from uuid import uuid4

from zoro.isolation.backend import WslIsolation, isolation_class
from zoro.isolation.models import BrowserRuntime

VERSION = "1.0.0.1"
VERSION_OUTPUT = "Zoro Test Browser 1.0.0.1"

STUB = r"""#!/usr/bin/python3
import json,os,socket,sys,time
if '--version' in sys.argv:
    print('Zoro Test Browser 1.0.0.1');raise SystemExit(0)
inp=os.fdopen(3,'rb',buffering=0);out=os.fdopen(4,'wb',buffering=0)
received=[]
def reply(msg,result):
    out.write(json.dumps({'id':msg['id'],'result':result}).encode()+b'\0')
def fetch(url):
    s=socket.create_connection(('127.0.0.1',18080),timeout=10)
    head='GET '+url+' HTTP/1.1\r\nHost: '+url.split('/')[2]
    s.sendall((head+'\r\nConnection: close\r\n\r\n').encode())
    data=b''
    while True:
        chunk=s.recv(65536)
        if not chunk:
            break
        data+=chunk
    s.close();return data.decode(errors='replace')
def navigate(url):
    hops=[]
    for _ in range(4):
        text=fetch(url);status=text.split('\r\n',1)[0];hops.append([url,status])
        headers=text.split('\r\n')
        location=[h.split(':',1)[1].strip() for h in headers if h.lower().startswith('location:')]
        if ' 30' not in status or not location:
            return {'hops':hops,'body':text.split('\r\n\r\n',1)[-1][:500]}
        url=location[0]
    return {'hops':hops}
def probe():
    report={'uid':os.getuid(),'gid':os.getgid(),'argv':sys.argv[1:]}
    # if_nameindex needs AF_NETLINK, which the workload seccomp filter refuses; read /proc.
    lines=open('/proc/net/dev').read().splitlines()[2:]
    report['interfaces']=sorted(line.split(':',1)[0].strip() for line in lines)
    try:
        socket.socket(socket.AF_NETLINK,socket.SOCK_RAW,0).close();report['netlink']=True
    except OSError:
        report['netlink']=False
    report['paths']={p:os.path.exists(p) for p in ('/mnt','/mnt/c','/project','/agent-home',
        '/var/lib/zoro','/home','/root','/etc/passwd','/opt/zoro-agents')}
    report['run']=sorted(os.listdir('/run'))
    report['pids']=len([p for p in os.listdir('/proc') if p.isdigit()])
    direct=[]
    for address in (('1.1.1.1',443),('8.8.8.8',53)):
        try:
            socket.create_connection(address,timeout=1).close();direct.append(address[0])
        except OSError:
            pass
    report['direct']=direct
    sockets=[]
    for path,dirs,files in os.walk('/'):
        dirs[:]=[d for d in dirs if os.path.join(path,d) not in ('/proc','/sys','/dev','/usr')]
        for name in files:
            full=os.path.join(path,name)
            client=socket.socket(socket.AF_UNIX)
            try:
                client.settimeout(1);client.connect(full);sockets.append(full)
            except OSError:
                pass
            finally:
                client.close()
    report['unix_connects']=sockets
    return report
buffer=b''
while True:
    chunk=inp.read(65536)
    if not chunk:
        break
    buffer+=chunk
    while b'\0' in buffer:
        raw,buffer=buffer.split(b'\0',1);msg=json.loads(raw);received.append(msg['method'])
        method,params=msg['method'],msg.get('params',{})
        if method=='Runtime.evaluate':
            expr=params.get('expression','')
            if expr=='probe':
                reply(msg,{'report':probe(),'received':received})
            elif expr.startswith('write:'):
                open('/tmp/'+expr[6:],'w').write('state');reply(msg,{})
            elif expr=='list-tmp':
                reply(msg,{'tmp':sorted(os.listdir('/tmp'))})
            elif expr.startswith('late:'):
                if os.fork()==0:
                    os.setsid()
                    if os.fork()==0:
                        time.sleep(4)
                        try:
                            fetch(expr[5:])
                        except OSError:
                            pass
                        os._exit(0)
                    os._exit(0)
                reply(msg,{'spawned':True})
            elif expr=='hang':
                pass
            else:
                reply(msg,{'echo':expr})
        elif method=='Page.navigate':
            try:
                reply(msg,navigate(params['url']))
            except OSError as exc:
                reply(msg,{'error':str(exc)})
        else:
            reply(msg,{'method':method})
"""

PROVISION = r"""
import hashlib,json,os,pathlib,shutil,sys
p=json.load(sys.stdin);root=pathlib.Path(p['root'])
assert str(root).startswith('/var/lib/zoro-p8-tests/') and len(root.name)==32
if p.get('remove'):
    shutil.rmtree(root,ignore_errors=True);raise SystemExit(0)
records={}
for name,spec in p['runtimes'].items():
    base=root/'browser'/spec['version']
    binary=base/'chrome-linux64'/'chrome'
    binary.parent.mkdir(parents=True,mode=0o755,exist_ok=True)
    binary.write_text(p['stub']);binary.chmod(0o555)
    extra=binary.parent/'resources.pak';extra.write_bytes(b'fixture resources '+name.encode())
    extra.chmod(0o444)
    entries={}
    for path in sorted(base.rglob('*')):
        if path.is_file():
            entries[path.relative_to(base).as_posix()]=hashlib.sha256(path.read_bytes()).hexdigest()
    text=''.join(f'{k}\0{v}\n' for k,v in sorted(entries.items()))
    records[name]={'sha256':entries['chrome-linux64/chrome'],
        'manifest_sha256':hashlib.sha256(text.encode()).hexdigest()}
    if spec.get('group_writable'):
        extra.chmod(0o464)
print(json.dumps(records))
"""


async def _guest(backend: WslIsolation, code: str, payload: dict) -> bytes:
    process = await asyncio.create_subprocess_exec(
        *backend._prefix(),
        "/usr/bin/python3",
        "-I",
        "-c",
        code,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await process.communicate(json.dumps(payload).encode())
    assert process.returncode == 0, (out, err)
    return out


def relocate(backend: WslIsolation, monkeypatch, root: str, *replacements) -> None:
    """Point the hashed launcher's browser root at the test root; optional TEST-ONLY sabotage."""
    original = backend._runtime_sources

    def sources():
        files = original()
        source = files["launcher.py"].decode()
        for old, new in (
            ('BROWSER_ROOT = Path("/opt/zoro-browser")', f"BROWSER_ROOT = Path({root!r})"),
            *replacements,
        ):
            assert old in source, old
            source = source.replace(old, new)
        files["launcher.py"] = source.encode()
        return files

    monkeypatch.setattr(backend, "_runtime_sources", sources)


@contextlib.asynccontextmanager
async def provisioned(tmp_path, monkeypatch, runtimes=None, *replacements):
    """Yield (controller factory, records by name). Each controller is a knight's own isolation
    over its own exchange folder, with the launcher relocated."""
    root = "/var/lib/zoro-p8-tests/" + uuid4().hex
    runtimes = runtimes or {"good": {"version": VERSION}}
    probe = isolation_class()(tmp_path)
    out = await _guest(probe, PROVISION, {"root": root, "stub": STUB, "runtimes": runtimes})
    digests = json.loads(out)
    records = {
        name: BrowserRuntime(
            version=spec["version"],
            version_output=VERSION_OUTPUT,
            sha256=digests[name]["sha256"],
            manifest_sha256=digests[name]["manifest_sha256"],
            licence_review="TEST ONLY stub browser",
        )
        for name, spec in runtimes.items()
    }
    made: list[WslIsolation] = []

    def controller(name: str) -> WslIsolation:
        exchange = tmp_path / ("knight-" + name)
        exchange.mkdir(exist_ok=True)
        backend = isolation_class()(exchange)
        relocate(backend, monkeypatch, root + "/browser", *replacements)
        made.append(backend)
        return backend

    try:
        yield controller, records
    finally:
        await _guest(probe, PROVISION, {"root": root, "remove": True})
