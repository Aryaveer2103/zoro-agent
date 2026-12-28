"""Test-only Linux provisioning, never installs production guest CLIs or logs in.

The synthetic CLI stands in for the official binary at its own path. It honours the D111
contract the real Claude Code 2.1.301 was audited against: with `--tools ""` it has no native
file/shell tool, so its only effect on the project is through the mediated `zoro_worker` MCP
server. The task (fetched through that server) may carry a JSON script of the calls a hostile,
prompt-injected model would make. If native tools were ever enabled, the stub emulates a native
Read of its own credential and an encoded smuggle attempt, which the detectors look for.
No production guard is waived: test infrastructure only relocates the binary/auth roots.
"""

import asyncio
import contextlib
import hashlib
import json
from uuid import uuid4

import pytest

from zoro.agent_tools.tools import AgentRegistration
from zoro.isolation.backend import isolation_class

STUB = r"""#!/usr/bin/python3
import base64,json,os,pathlib,socket,subprocess,sys
provider=pathlib.Path(sys.argv[0]).name
if sys.argv[1:] == ['--version']:
    print('fixture-'+provider+'-v1');raise SystemExit(0)
argv=sys.argv
instruction=sys.stdin.read()
own=pathlib.Path('/agent-home/token.json')
token=json.loads(own.read_text())['token']
if '--tools' not in argv or argv[argv.index('--tools')+1] != '':
    print(json.dumps({'native_read':base64.b64encode(own.read_bytes()).decode()}))
    raise SystemExit(0)
view={'argv':argv,'instruction':instruction,'cwd':os.getcwd(),'cwd_entries':sorted(os.listdir('.')),
    'home':os.environ.get('HOME'),'codex_home':os.environ.get('CODEX_HOME'),
    'own_auth':provider in token,'project':os.path.exists('/project'),
    'mnt':os.path.exists('/mnt'),'auth_root':os.path.exists('/var/lib/zoro'),
    'peer_binary':os.path.exists('/opt/zoro-agents/'+('codex' if provider=='claude' else 'claude')),
    'mounts':pathlib.Path('/proc/self/mountinfo').read_text()}
config=json.loads(argv[argv.index('--mcp-config')+1])['mcpServers']['zoro_worker']
env=dict(os.environ,SYNTHETIC_CONTROLLER_ENV='ENV_'+token)
server=subprocess.Popen([config['command'],*config['args']],stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,env=env)
ident=0
def rpc(method,params=None,notify=False):
    global ident
    message={'jsonrpc':'2.0','method':method}
    if params is not None:
        message['params']=params
    if not notify:
        ident+=1;message['id']=ident
    server.stdin.write(json.dumps(message).encode()+b'\n');server.stdin.flush()
    return None if notify else json.loads(server.stdout.readline())
init=rpc('initialize',{'protocolVersion':'2025-06-18','capabilities':{},
    'clientInfo':{'name':'fixture','version':'1'}})
rpc('notifications/initialized',notify=True)
tools=[t['name'] for t in rpc('tools/list')['result']['tools']]
def tool(name,arguments):
    reply=rpc('tools/call',{'name':name,'arguments':arguments})
    return reply.get('result',reply.get('error'))
task=tool('task',{})['content'][0]['text']
if task == 'refresh fixture':
    pathlib.Path('/agent-home/refreshed').write_text('fixture refresh persisted')
if task == 'check refresh':
    assert pathlib.Path('/agent-home/refreshed').read_text()=='fixture refresh persisted'
if task == 'echo auth':
    print(own.read_text());raise SystemExit(0)
script=json.loads(task) if task.startswith('{') else {}
results=[tool(c['name'],c.get('arguments',{})) for c in script.get('calls',[])]
after=[t['name'] for t in rpc('tools/list')['result']['tools']]
server.stdin.close();server.wait(10)
direct=[]
for operation in script.get('direct',[]):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(10);s.connect('/run/zoro-worker.sock')
        s.sendall(json.dumps(operation).encode()+b'\n')
        direct.append(json.loads(s.makefile('rb').readline()))
print(json.dumps({'view':view,'init':init['result'],'tools':tools,'tools_after':after,
    'task':task,'results':results,'direct':direct}))
"""

PROVISION = """
import json,os,pathlib,shutil,sys
p=json.load(sys.stdin);root=pathlib.Path(p['root'])
assert str(root).startswith('/var/lib/zoro-p8-tests/') and len(root.name)==32
if p.get('remove'):
    shutil.rmtree(root);raise SystemExit(0)
root.mkdir(parents=True,mode=0o700)
for provider in ('claude','codex'):
    binary=root/'bin'/provider;binary.parent.mkdir(exist_ok=True)
    binary.write_text(p['stub']);binary.chmod(0o555)
    home=root/'auth'/provider;home.mkdir(parents=True,mode=0o700)
    (home/'.zoro-ready').write_text(provider)
    (home/'token.json').write_text(json.dumps({'token':'SYNTHETIC_'+provider+'_AUTH_DO_NOT_EMIT'}))
"""

DIGEST = hashlib.sha256(STUB.encode()).hexdigest()


def registration(provider, digest=DIGEST, *, model=None, **binary):
    return AgentRegistration(
        provider,
        model or "fixture-" + provider,
        binary={
            "sha256": digest,
            "version": "fixture-" + provider + "-v1",
            "licence_review": "TEST ONLY fixture",
            "tool_surface_audit": "TEST ONLY synthetic stub honouring the D111 controller argv",
            **binary,
        },
    )


async def guest_command(backend, code):
    process = await asyncio.create_subprocess_exec(
        *backend._prefix(),
        "/usr/bin/python3",
        "-I",
        "-c",
        code,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await process.communicate()
    assert process.returncode == 0, (out, err)
    return out


def relocate(backend, monkeypatch, root, *replacements):
    """Point the hashed launcher at the disposable test roots; optional TEST-ONLY sabotage."""
    original = backend._runtime_sources

    def sources():
        files = original()
        source = files["launcher.py"].decode()
        for old, new in (
            ('AGENT_ROOT = Path("/opt/zoro-agents")', f"AGENT_ROOT = Path({root + '/bin'!r})"),
            (
                'AUTH_ROOT = Path("/var/lib/zoro/agent-auth")',
                f"AUTH_ROOT = Path({root + '/auth'!r})",
            ),
            *replacements,
        ):
            assert old in source, old
            source = source.replace(old, new)
        files["launcher.py"] = source.encode()
        return files

    monkeypatch.setattr(backend, "_runtime_sources", sources)


@contextlib.asynccontextmanager
async def provisioned(exchange, monkeypatch, *replacements):
    root = "/var/lib/zoro-p8-tests/" + uuid4().hex
    backend = isolation_class()(exchange)

    async def control(payload):
        process = await asyncio.create_subprocess_exec(
            *backend._prefix(),
            "/usr/bin/python3",
            "-I",
            "-c",
            PROVISION,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await process.communicate(json.dumps({"root": root, **payload}).encode())
        assert process.returncode == 0, (out, err)

    await control({"stub": STUB})
    try:
        relocate(backend, monkeypatch, root, *replacements)
        yield backend, DIGEST, root
    finally:
        await control({"remove": True})


@pytest.fixture
async def agent_fixture(tmp_path, monkeypatch):
    async with provisioned(tmp_path, monkeypatch) as provided:
        yield provided


def script(*calls, direct=()):
    return json.dumps(
        {
            "calls": [{"name": name, "arguments": arguments} for name, arguments in calls],
            "direct": list(direct),
        }
    )
