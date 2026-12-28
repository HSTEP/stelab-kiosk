"""Fixed local probes and structured Codex RPC. No shell inputs."""
import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import aiohttp
from bridge_history import HOME, EXCHANGE, UUID
from agy_status import read_status
from ai_agents_monitor import read_codex_limits

SOCK = HOME/'.codex/app-server-control/app-server-control.sock'


def status(remote, ts):
    mem = {k:int(v) for k,v in re.findall(r'^(\w+):\s+(\d+)', Path('/proc/meminfo').read_text(), re.M)}
    def usage(key):
        try:
            return int((Path('/sys/fs/cgroup')/key).read_text())
        except (OSError, ValueError):
            return None
    rss = None
    for p in Path('/proc').glob('[0-9]*/comm'):
        try:
            if p.read_text().strip() == 'qemu' and (p.parent/'cwd').resolve() == EXCHANGE.parent:
                rss = int(re.search(r'VmRSS:\s+(\d+)', (p.parent/'status').read_text())[1])*1024
        except (OSError, TypeError):
            pass
    _, limits, fresh = read_status(EXCHANGE/'status.json') if not EXCHANGE.is_symlink() else ([],{},False)
    try:
        version = json.loads(subprocess.check_output([HOME/'.codex/packages/app-server-daemon/current/bin/codex',
            'app-server','daemon','version'],timeout=2,stderr=subprocess.DEVNULL))
        cli = dict(version=version.get('appServerVersion'), running=version.get('status')=='running')
    except (OSError, ValueError, subprocess.SubprocessError):
        cli = None
    return dict(host_kib={k:mem.get(k) for k in ('MemTotal','MemAvailable','SwapTotal','SwapFree')},
                kiosk_bytes=dict(including_vm=usage('memory.current'),swap=usage('memory.swap.current')),
                kvm=dict(qemu_rss_bytes=rss,guest_free=None,guest_swap=None),
                codex=cli, codex_limits=read_codex_limits(), agy_limits=limits if fresh else None,
                agy_remote=remote, snapshot_ts=ts, agy_status_fresh=fresh)


def mac():
    try:
        result = subprocess.run(['ssh','-F',str(HOME/'.ssh/jarvis-mac.conf'),'-oBatchMode=yes','-oStrictHostKeyChecking=yes',
            '-oConnectTimeout=2','-oClearAllForwardings=yes','-oForwardAgent=no','mac',
            "pmset -g batt; df -Pk / | tail -1; pgrep -if '[l]edfx' | wc -l"],
            timeout=3, capture_output=True, text=True, check=True).stdout.splitlines()
        return dict(reachable=True, battery_percent=int(re.search(r'(\d+)%', result[1])[1]),
                    ac='AC Power' in result[0], disk_free_kib=int(result[-2].split()[3]),
                    ledfx_process=int(result[-1])>0)
    except (OSError, IndexError, ValueError, TypeError, subprocess.SubprocessError):
        return dict(reachable=None)


async def send(data, update, approvals):
    connector = aiohttp.UnixConnector(path=str(SOCK))
    async with aiohttp.ClientSession(connector=connector) as session, session.ws_connect('http://localhost/') as ws:
        active = None
        async def receive():
            d = await ws.receive_json()
            if 'id' in d and 'method' in d:
                if active and d['method']=='item/commandExecution/requestApproval':
                    await approvals.handle(ws,d,tid,active)
                    return {}
                # All other permission requests remain unavailable.
                if d['method'] in ('item/commandExecution/requestApproval','item/fileChange/requestApproval'):
                    await ws.send_json(dict(id=d['id'],result=dict(decision='decline')))
                raise RuntimeError('native_required')
            return d

        async def call(i, method, **params):
            await ws.send_json(dict(id=i,method=method,params=params))
            while True:
                d = await receive()
                if d.get('id') == i:
                    return d['result']

        await call(1,'initialize',clientInfo=dict(name='kiosk_bridge',version='1'))
        await ws.send_json(dict(method='initialized'))
        tid = data.get('thread_id')
        if tid:
            current = (await call(2,'thread/read',threadId=tid))['thread']
            if current['status']['type'] not in ('idle','notLoaded') or current.get('ephemeral'):
                raise RuntimeError('busy')
            thread = (await call(3,'thread/resume',threadId=tid,sandbox='read-only',approvalPolicy='untrusted',approvalsReviewer='user'))['thread']
            if thread['id'] != tid or thread['status']['type'] != 'idle':
                raise RuntimeError('busy')
        else:
            thread = (await call(3,'thread/start',cwd=str(HOME),sandbox='read-only',
                                 approvalPolicy='untrusted',approvalsReviewer='user'))['thread']
            tid = thread['id']
        if not UUID.fullmatch(tid):
            raise ValueError()
        turn = (await call(4,'turn/start',threadId=tid,input=[dict(type='text',text=data['message'])]))['turn']
        if turn['status'] != 'inProgress':
            raise RuntimeError()
        active = turn['id']
        update('delivered', tid)
        while True:
            d = await receive()
            if d.get('method') == 'turn/completed' and d['params']['threadId'] == tid:
                result = d['params']['turn']
                if result['id'] == turn['id']:
                    return 'completed' if result['status']=='completed' else 'failed'
