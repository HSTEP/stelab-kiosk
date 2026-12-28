import asyncio
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from aiohttp.test_utils import AioHTTPTestCase
from aiohttp import web

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'stelab-kiosk'))
import jarvis_bridge as b
import bridge_history as h
import ai_agents_monitor as monitor

ID='00000000-0000-4000-8000-000000000001'


class API(AioHTTPTestCase):
    async def get_application(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        for obj,key,value in [(b,'STATE',self.root),(b,'HANDOFF',self.root/'note'),(b,'source',lambda *a:True),
                              (h,'EXCHANGE',self.root),(h,'HOME',self.root)]:
            p=patch.object(obj,key,value)
            p.start()
            self.addCleanup(p.stop)
        self.auth={'Authorization':'Bearer '+'x'*48,'Idempotency-Key':ID}
        self.s=b.Bridge('x'*48,None)
        self.addCleanup(self.s.db.close)
        app=web.Application()
        app.router.add_route('*','/v1/{rest:.*}',self.s.handle)
        b.HANDOFF.write_text('note')
        return app

    async def post(self,message='hello'):
        return await self.client.post('/v1/handoff',headers=self.auth,json=dict(message=message))

    async def confirm(self):
        self.auth.pop('X-Confirmation',None)
        r=await self.post()
        self.assertEqual(r.status,428)
        self.auth['X-Confirmation']=(await r.json())['confirm']

    async def test_rotation(self):
        old=self.root/'jarvis-bridge-audit.jsonl'
        old.write_bytes(b'0'*1048576)
        old.chmod(0o600)
        b.audit(ID,'hash','before')
        self.assertEqual(old.with_suffix('.jsonl.1').stat().st_size,1048576)
        self.assertEqual(json.loads(old.read_text())['result'],'before')

    async def test_request_schema(self):
        for body in ('{"message":"a","message":"b"}','{"message":"a","other":1}'):
            r=await self.client.post('/v1/handoff',data=body,headers=self.auth|{'Content-Type':'application/json'})
            self.assertEqual(r.status,400)
        for q in ('?agent=other','?agent=agy&agent=codex','?limit=999'):
            r=await self.client.get('/v1/agents/conversations'+q,headers=self.auth)
            self.assertEqual(r.status,400)

    async def test_source_auth_rate(self):
        self.assertEqual((await self.client.get('/v1/health')).status,401)
        with patch.object(b,'source',return_value=False):
            self.assertEqual((await self.client.get('/v1/health',headers=self.auth)).status,403)
        self.s.calls=[time.monotonic()]*60
        self.assertEqual((await self.post()).status,429)

    async def test_duplicate(self):
        inode=b.HANDOFF.stat().st_ino
        await self.confirm()
        responses=await asyncio.gather(self.post(),self.post())
        self.assertEqual(sorted(r.status for r in responses),[200,202])
        self.assertEqual(b.HANDOFF.read_text().count('hello'),1)
        self.assertEqual(b.HANDOFF.stat().st_ino,inode)
        self.assertEqual((await self.post('changed')).status,409)
        audit=self.root/'jarvis-bridge-audit.jsonl'
        self.assertEqual(audit.stat().st_mode&0o777,0o600)
        self.assertNotIn('hello',audit.read_text())
        self.assertEqual(len(audit.read_text().splitlines()),2)
        again=b.Bridge('y'*48,None)
        self.assertEqual(again.job(ID)[1],'completed')
        again.db.close()

    async def test_tamper_expiry(self):
        await self.confirm()
        self.assertEqual((await self.post('other')).status,409)
        await self.confirm()
        self.s.pending[ID]=(*self.s.pending[ID][:2],0)
        self.assertEqual((await self.post()).status,409)
        self.assertEqual((await self.post('bad\nline')).status,400)
        self.assertEqual((await self.post('a'*9000)).status,413)
        self.assertEqual(b.HANDOFF.read_text(),'note')

    async def test_no_audit(self):
        await self.confirm()
        (self.root/'jarvis-bridge-audit.jsonl').symlink_to(b.HANDOFF)
        self.assertEqual((await self.post()).status,503)
        self.assertIsNone(self.s.job(ID))
        self.assertEqual(b.HANDOFF.read_text(),'note')

    async def test_unsupported(self):
        for path,data in [('agents/approvals/fake/decide',dict(decision='approve')),
                          ('kiosk/restart-agent',dict(agent='codex')),
                          ('agents/send',dict(agent='agy',message='hello'))]:
            r=await self.client.post('/v1/'+path,json=data,headers=self.auth)
            self.assertEqual(r.status,409 if 'decide' in path else 503 if path=='agents/send' else 501)

    async def test_agy_send(self):
        async def submit(message='Test'):
            return await self.client.post('/v1/agents/send',headers=self.auth,
                         json=dict(agent='agy',message=message))
        marker=self.root/'agy-ready-v3.json'
        boot='b'*32
        h.atomic(marker,dict(idle=True,boot=boot,ts=time.time()-60))
        self.assertEqual((await submit()).status,503)
        h.atomic(marker,dict(idle=True,boot=boot,ts=time.time()))
        self.assertEqual((await submit('/exit')).status,400)
        r=await submit()
        self.assertEqual(r.status,428)
        self.auth['X-Confirmation']=(await r.json())['confirm']
        self.assertEqual((await submit()).status,202)
        await asyncio.sleep(.05)
        req=json.loads((self.root/'agy-in-v3.json').read_text())
        response=dict(boot=boot,nonce=req['nonce'],state='completed',thread_id=ID,summary='Test OK',ts=time.time())
        h.atomic(self.root/'agy-out-v3.json',{**response,'nonce':'a'*32})
        await asyncio.sleep(.54)
        self.assertEqual(self.s.job(ID)[1],'queued')
        h.atomic(self.root/'agy-out-v3.json',response)
        await asyncio.sleep(.55)
        self.assertEqual(self.s.job(ID)[1:],('completed',ID))
        job=await (await self.client.get('/v1/jobs/'+ID,headers=self.auth)).json()
        self.assertEqual((job['agent'],job['summary']),('agy','Test OK'))
        self.assertEqual((await submit()).status,200)
        self.assertFalse((self.root/'agy-in-v3.json').exists())

    async def test_send(self):
        async def send(data,update,approvals):
            update('delivered',ID)
            return 'completed'
        with patch.object(b.ops,'send',send):
            async def submit():
                return await self.client.post('/v1/agents/send',headers=self.auth,
                                               json=dict(agent='codex',message='hello'))
            self.auth['X-Confirmation']=(await (await submit()).json())['confirm']
            self.assertEqual((await submit()).status,202)
            await asyncio.sleep(.02)
            self.assertEqual(self.s.job(ID)[1:],('completed',ID))

    async def test_guest_detail(self):
        path=self.root/'.gemini/antigravity-cli/brain'/ID/'.system_generated/logs/transcript.jsonl'
        path.parent.mkdir(parents=True)
        path.write_text('\n'.join(json.dumps(dict(type='USER_INPUT',source='USER_EXPLICIT',status='DONE',
                         content=str(i),thinking='private')) for i in range(13)))
        h.guest_export(self.root/'public-v2.json')
        self.assertEqual(len(h.guest()[0][0]['messages']),3)
        task=asyncio.create_task(h.detail(ID))
        await asyncio.sleep(.02)
        seen={}
        h.respond(self.root,seen)
        h.respond(self.root,seen)
        rows=await task
        self.assertEqual(len(rows[0]['messages']),10)
        self.assertNotIn('private',str(rows))
        self.assertEqual(len(seen),1)


class Safety(unittest.TestCase):
    def test_guest(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(h,'EXCHANGE',Path(tmp)),patch.object(h,'_watermark',0):
            p=h.EXCHANGE/'public-v2.json'
            for ts,ok in [(time.time()-80,False),(time.time(),True),(time.time()-10,False),(float('nan'),False)]:
                p.write_text(json.dumps(dict(ts=ts,rows=[],remote=None,version=2)))
                self.assertEqual(h.guest()[2] is not None,ok)
            p.unlink()
            p.symlink_to('/dev/null')
            self.assertIsNone(h.guest()[2])

    def test_summary(self):
        self.assertFalse(h.clean('Authorization: Bearer abc'))
        self.assertEqual(h.clean('**done**'),'done')
        with patch.object(monitor,'_boot',0),patch.object(monitor,'_seen',set()),patch.object(monitor,'_last',{}),patch.object(monitor,'_pending',{}):
            rows=[h.row('codex',str(i),[],f'2026-01-01T00:00:0{i}+00:00',str(i)) for i in (1,2)]
            for i in ('1','2','2'):
                result=monitor.completions('codex',rows)
                self.assertEqual(result['last_codex_thread_id'],i)
                self.assertEqual(result['last_codex_summary'],i)

    def test_mac_timeout(self):
        with patch.object(b.ops.subprocess,'run',side_effect=b.ops.subprocess.TimeoutExpired('ssh',3)):
            self.assertIsNone(b.ops.mac()['reachable'])

    def test_source(self):
        from ipaddress import IPv4Interface
        addr=IPv4Interface('172.30.32.1/23')
        with patch.object(socket,'gethostbyname_ex',return_value=('',[],['172.30.33.9'])):
            self.assertTrue(b.source(addr,'172.30.33.9'))
            self.assertFalse(b.source(addr,'172.30.33.8'))
            self.assertFalse(b.source(addr,'192.168.0.2'))


class Decisions(unittest.IsolatedAsyncioTestCase):
    async def test_bound(self):
        from unittest.mock import AsyncMock
        for mode in ('approve','deny','changed','expired','risky'):
            ws=AsyncMock()
            ws.closed=False
            ws.receive_json.side_effect=asyncio.Queue().get
            p=dict(kind='command',command='/bin/bash -lc pwd',cwd='/tmp',reason='Check path',
                   threadId=ID,turnId='turn',itemId='item')
            event=dict(id=14,params=p)
            manager=b.Approvals()
            if mode=='risky':
                p['command']='unexpected'
                with self.assertRaises(RuntimeError):
                    await manager.handle(ws,event,ID,'turn')
            else:
                task=asyncio.create_task(manager.handle(ws,event,ID,'turn'))
                await asyncio.sleep(.01)
                key=manager.listing()[0]['id']
                if mode=='changed':
                    p['cwd']='/etc'
                if mode=='expired':
                    manager.live[key]['until']=0
                    with self.assertRaises(ValueError):
                        manager.decide(key,'approve')
                    task.cancel()
                    await asyncio.gather(task,return_exceptions=True)
                    continue
                manager.decide(key,'deny' if mode=='deny' else 'approve')
                with self.assertRaises(ValueError):
                    manager.decide(key,'approve')
                await task
            self.assertFalse(manager.listing())
            ws.send_json.assert_awaited_once_with(dict(id=14,result=dict(decision='accept' if mode=='approve' else 'decline')))
