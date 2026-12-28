"""One-shot decisions only for live, bridge-owned read-only commands."""
import asyncio
import hashlib
import json
import secrets
import time
from bridge_history import clean


class Approvals:
    def __init__(self):
        self.live = {}

    def listing(self):
        return [v['view'] for v in self.live.values() if v['until']>time.monotonic() and not v['choice'].done()]

    def decide(self,key,decision):
        v=self.live.get(key)
        if not v or v['until']<=time.monotonic() or v['choice'].done():
            raise ValueError()
        v['choice'].set_result('accept' if decision=='approve' else 'decline')
        return v['ack']

    async def handle(self,ws,event,tid,turn):
        p=event['params']
        command=p.get('command')
        reason=p.get('reason') or ''
        cwd=p.get('cwd')
        if (p.get('kind')!='command' or p.get('threadId')!=tid or p.get('turnId')!=turn
            or not p.get('itemId') or p.get('networkApprovalContext') or p.get('additionalPermissions')
            or command not in ('/bin/bash -lc pwd','/bin/bash -lc whoami')
            or not isinstance(cwd,str) or not cwd.startswith('/') or not cwd.isprintable()
            or not isinstance(reason,str) or (reason and clean(reason)!=reason)
            or len(cwd)>250 or not clean(cwd)):
            await ws.send_json(dict(id=event['id'],result=dict(decision='decline')))
            raise RuntimeError('native_required')
        loop=asyncio.get_running_loop()
        choice,ack=loop.create_future(),loop.create_future()
        key=secrets.token_urlsafe(24)
        def fingerprint():
            return hashlib.sha256(json.dumps(event,sort_keys=True).encode()).hexdigest()
        digest=fingerprint()
        deadline=time.monotonic()+40
        view=dict(id=key,agent='codex',thread_id=tid,turn_id=turn,command=command,
                  cwd=cwd,reason=reason,sha256=digest,expires_at=time.time()+40)
        self.live[key]=dict(view=view,until=deadline,choice=choice,ack=ack)
        reader=None
        try:
            while True:
                reader=asyncio.create_task(ws.receive_json())
                ready,_=await asyncio.wait([reader,choice],timeout=max(0,deadline-time.monotonic()),
                                           return_when=asyncio.FIRST_COMPLETED)
                if reader in ready:
                    d=reader.result()
                    if ('id' in d or d.get('method') in ('turn/completed','serverRequest/resolved','thread/closed')):
                        raise ValueError()
                    if time.monotonic()<deadline:
                        continue
                reader.cancel()
                await asyncio.gather(reader,return_exceptions=True)
                decision='decline'
                if choice.done() and time.monotonic()<deadline and digest==fingerprint() and not ws.closed:
                    decision=choice.result()
                await ws.send_json(dict(id=event['id'],result=dict(decision=decision)))
                ack.set_result(choice.done() and decision==choice.result() and time.monotonic()<deadline)
                return
        finally:
            self.live.pop(key,None)
            if reader and not reader.done():
                reader.cancel()
            if not ack.done():
                ack.set_result(False)
