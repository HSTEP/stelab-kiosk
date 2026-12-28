"""Opt-in local Jarvis API. No trusted proxy headers."""
import asyncio
import fcntl
import hashlib
import hmac
import ipaddress
import json
import logging
import resource
import os
import pwd
import re
import secrets
import socket
import sqlite3
import stat
import struct
import time
from aiohttp import web
from bridge_history import HOME, UUID, clean, guest, history
import bridge_ops as ops
import bridge_history
from bridge_approvals import Approvals

STATE = HOME/'.local/state'
HANDOFF = HOME/'AI_HANDOFF.md'
JARVIS = 'local-stelab-jarvis-mcp.local.hass.io'


def fail(code, message):
    return web.json_response({'error':message}, status=code)


def interface(sock):
    device = b'hassio'
    sock.setsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,device+b'\0')
    def address(op):
        return socket.inet_ntoa(fcntl.ioctl(sock, op, struct.pack('256s',device))[20:24])
    addr = ipaddress.IPv4Interface(address(0x8915)+'/'+address(0x891b))
    if (not addr.network.subnet_of(ipaddress.IPv4Network('172.16.0.0/12'))
            or addr.ip != addr.network.network_address+1):
        raise ValueError()
    return addr


def source(addr, peer):
    answers = set(socket.gethostbyname_ex(JARVIS)[2])
    return answers == {peer} and ipaddress.ip_address(peer) in addr.network and peer != str(addr.ip)


def audit(key, digest, outcome):
    path = STATE/'jarvis-bridge-audit.jsonl'
    if path.is_symlink():
        raise OSError()
    if path.exists() and path.lstat().st_size >= 1048576:
        os.replace(path, path.with_suffix('.jsonl.1'))
    fd = os.open(path, os.O_APPEND|os.O_CREAT|os.O_NOFOLLOW|os.O_WRONLY|os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_mode & 0o077:
            raise OSError()
        line = json.dumps(dict(ts=time.time(),id=key,sha256=digest,result=outcome)).encode()+b'\n'
        if os.write(fd,line)!=len(line):
            raise OSError()
        os.fsync(fd)
    finally:
        os.close(fd)


def handoff(message=None):
    flags = os.O_APPEND|os.O_WRONLY if message else os.O_RDONLY
    with os.fdopen(os.open(HANDOFF,flags|os.O_NOFOLLOW|os.O_NONBLOCK),'ab' if message else 'rb') as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise OSError()
        fcntl.flock(f, (fcntl.LOCK_EX if message else fcntl.LOCK_SH)|fcntl.LOCK_NB)
        if message:
            f.write(('\n- Jarvis · '+message+'\n').encode())
            f.flush()
            os.fsync(f)
        else:
            f.seek(max(0,os.fstat(f.fileno()).st_size-8192))
            return [s for s in (clean(l,240) for l in f.read(8192).decode('utf8','ignore').splitlines()[-12:]) if s][-5:]


def unique(pairs):
    if len(dict(pairs))!=len(pairs):
        raise ValueError()
    return dict(pairs)


def valid(path, data):
    if not isinstance(data,dict) or not all(isinstance(v,str) for v in data.values()):
        return False
    if path=='/handoff':
        m = data.get('message','')
        return set(data)=={'message'} and bool(m) and clean(m,500)==m and m.isprintable()
    if path=='/agents/send':
        m = data.get('message','')
        return (set(data)<= {'agent','message','thread_id'} and data.get('agent') in ('agy','codex')
                and 0<len(m)<=2000 and m.strip() and m.isprintable()
                and ('thread_id' not in data or UUID.fullmatch(data['thread_id'])))
    if path=='/kiosk/restart-agent':
        return set(data)=={'agent'} and data['agent'] in ('agy','codex')
    return bool(re.fullmatch('/agents/approvals/[a-zA-Z0-9_-]{1,100}/decide',path)
                and set(data)=={'decision'} and data['decision'] in ('approve','deny'))


def agy_ready():
    folder=bridge_history.EXCHANGE
    try:
        if folder.is_symlink():
            return None
        status=json.loads(bridge_history.bounded(folder/'agy-ready-v3.json',512))
        if (status['idle'] is True and -2<=time.time()-status['ts']<=12 and
                re.fullmatch('[a-f0-9]{32}',status['boot'])):
            return status['boot']
    except (OSError,ValueError,TypeError,KeyError):
        pass
    return None


async def agy_send(data,update,boot):
    folder=bridge_history.EXCHANGE
    request=folder/'agy-in-v3.json'
    response=folder/'agy-out-v3.json'
    if not boot or boot!=agy_ready() or request.exists():
        return 'failed', ''
    nonce=secrets.token_hex(16)
    tid=data.get('thread_id')
    started=time.time()
    bridge_history.atomic(request,dict(nonce=nonce,boot=boot,ts=started,
                          message=data['message'],thread_id=tid))
    delivered=False
    try:
        for i in range(500):
            await asyncio.sleep(.5)
            if i>=20:
                request.unlink(missing_ok=True)
            try:
                reply=json.loads(bridge_history.bounded(response,8192))
            except FileNotFoundError:
                continue
            if reply['nonce']!=nonce or reply['boot']!=boot:
                continue
            request.unlink(missing_ok=True)
            if not started-2<=reply['ts']<=time.time()+2:
                return 'unknown',''
            state=reply['state']
            if state in ('failed','unknown'):
                return state,''
            current=reply['thread_id']
            if not UUID.fullmatch(current) or (tid and tid!=current):
                return 'unknown',''
            tid=current
            if not delivered:
                update('delivered',tid)
                delivered=True
            if state=='completed':
                return 'completed',clean(reply['summary'],450)
            if state!='delivered':
                return 'unknown',''
        return 'unknown',''
    finally:
        request.unlink(missing_ok=True)
        response.unlink(missing_ok=True)


class Bridge:
    def __init__(self, token, addr):
        self.auth = b'Bearer '+token.encode('ascii')
        self.addr = addr
        self.approvals = Approvals()
        self.detail_lock = asyncio.Lock()
        self.calls = []
        self.pending = {}
        self.agy_answers = {}
        self.tasks = set()
        STATE.mkdir(mode=0o700,parents=True,exist_ok=True)
        dbfile=STATE/'jarvis-jobs.sqlite'
        if STATE.is_symlink() or dbfile.is_symlink():
            raise OSError()
        self.db = sqlite3.connect(dbfile,isolation_level=None,timeout=.25)
        self.db.execute('CREATE TABLE IF NOT EXISTS jobs(id PRIMARY KEY,digest,state,tid)')
        self.db.execute('CREATE TABLE IF NOT EXISTS agy_jobs(id TEXT PRIMARY KEY)')
        self.db.execute("UPDATE jobs SET state='unknown' WHERE state IN ('queued','delivered')")

    def job(self, key):
        return self.db.execute('SELECT digest,state,tid FROM jobs WHERE id=?',(key,)).fetchone()

    async def work(self, key, digest, path, data, boot=None):
        def update(state,tid=None):
            audit(key,digest,state)
            self.db.execute('UPDATE jobs SET state=?,tid=coalesce(?,tid) WHERE id=?',(state,tid,key))
        try:
            if path=='/handoff':
                handoff(data['message'])
                result='completed'
            elif data.get('agent')=='agy':
                result,summary=await agy_send(data,update,boot)
                if result=='completed':
                    self.agy_answers[key]=(time.monotonic()+1800,summary)
            else:
                result=await asyncio.wait_for(ops.send(data,update,self.approvals),300)
        except (asyncio.TimeoutError,asyncio.CancelledError):
            result='unknown'
        except Exception:
            result='failed'
        try:
            update(result)
        except Exception:
            self.db.execute("UPDATE jobs SET state='unknown' WHERE id=?",(key,))

    async def mutate(self, req, path):
        if req.content_type!='application/json' or req.content_length is None or req.content_length>8192:
            return fail(413,'body')
        data=json.loads(await req.read(),object_pairs_hook=unique)
        key=req.headers.get('Idempotency-Key','')
        if not UUID.fullmatch(key) or not valid(path,data):
            return fail(400,'schema')
        digest=hashlib.sha256((path+'\n'+json.dumps(data,sort_keys=True,separators=(',',':'))).encode()).hexdigest()
        previous=self.job(key)
        if previous:
            if previous[0]!=digest:
                return fail(409,'conflict')
            return web.json_response(dict(id=key,state=previous[1]))
        decision=path.startswith('/agents/approvals/')
        boot=None
        if decision:
            approval_id=path.split('/')[3]
            if not any(a['id']==approval_id for a in self.approvals.listing()):
                return fail(409,'expired_or_unknown')
        elif path not in ('/handoff','/agents/send'):
            return fail(501,'native_required')
        elif data.get('agent')=='agy':
            boot=agy_ready()
            if not boot:
                return fail(503,'agy_busy_or_offline')
            if data['message'].lstrip().startswith('/'):
                return fail(400,'slash_command')
        now=time.monotonic()
        self.pending={k:v for k,v in self.pending.items() if v[2]>now}
        challenge=req.headers.get('X-Confirmation')
        if not challenge:
            nonce=secrets.token_urlsafe(32)
            self.pending[key]=(digest,nonce,now+45)
            return web.json_response(dict(confirm=nonce,sha256=digest,ttl=45),status=428)
        saved=self.pending.pop(key,None)
        if not saved or saved[0]!=digest or not hmac.compare_digest(saved[1],challenge):
            return fail(409,'expired_or_changed')
        if self.tasks and not decision:
            return fail(409,'busy')
        if data.get('thread_id') and not (any(r['thread_id']==data['thread_id'] for r in guest()[0])
                                           if boot else history('codex',data['thread_id'])):
            return fail(404,'unknown_thread')
        audit(key,digest,'before')
        self.db.execute("INSERT INTO jobs VALUES(?,?,'queued',NULL)",(key,digest))
        if decision:
            try:
                ack=self.approvals.decide(approval_id,data['decision'])
                result='delivered' if await asyncio.wait_for(asyncio.shield(ack),2) else 'failed'
            except (ValueError,asyncio.TimeoutError):
                result='unknown'
            audit(key,digest,result)
            self.db.execute('UPDATE jobs SET state=? WHERE id=?',(result,key))
            return web.json_response(dict(id=key,state=result),status=200 if result=='delivered' else 409)
        if boot:
            self.db.execute('INSERT INTO agy_jobs VALUES(?)',(key,))
        task=asyncio.create_task(self.work(key,digest,path,data,boot))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return web.json_response(dict(id=key,state='queued'),status=202)

    async def route(self,req):
        now=time.monotonic()
        self.calls=[t for t in self.calls if t>now-60]
        if len(self.calls)>=60:
            return fail(429,'rate')
        self.calls.append(now)
        if not await asyncio.to_thread(source,self.addr,req.remote):
            return fail(403,'source')
        if len(req.headers.getall('Authorization',[]))!=1 or not hmac.compare_digest(
                req.headers['Authorization'].encode(),self.auth):
            return fail(401,'auth')
        if req.raw_path.split('?')[0] != req.path:
            return fail(400,'schema')
        path=req.path[3:]
        q=req.query
        if (any(len(req.headers.getall(k,[]))>1 for k in ('Content-Type','Idempotency-Key','X-Confirmation'))
                or req.headers.get('Content-Encoding') or len(q)!=len(set(q)) or len(req.raw_path)>512):
            return fail(400,'schema')
        if req.method=='POST' and not q:
            return await self.mutate(req,path)
        if req.method!='GET' or req.can_read_body:
            return fail(400,'schema')
        detail=re.fullmatch(r'/agents/conversations/([0-9a-f-]+)',path)
        if path=='/agents/conversations' or detail:
            agent=q.get('agent','all')
            limit=int(q.get('limit','5'))
            query=q.get('query','').casefold()
            if (agent not in ('codex','agy','all') or not 1<=limit<=10 or len(query)>100
                or set(q)-{'agent','limit','query'} or (detail and (agent=='all' or set(q)!={'agent'}
                or not UUID.fullmatch(detail[1])))):
                return fail(400,'schema')
            rows=history('codex',detail[1] if detail else None) if agent!='agy' else []
            if agent!='codex':
                if detail:
                    if self.detail_lock.locked():
                        return fail(409,'busy')
                    async with self.detail_lock:
                        rows=await bridge_history.detail(detail[1])
                else:
                    rows+=guest()[0]
            if detail:
                return next((web.json_response(v) for v in rows if v['thread_id']==detail[1]),fail(404,'missing'))
            rows.sort(key=lambda v:v['completed_at'] or '',reverse=True)
            return web.json_response([v for v in rows if any(query in m['text'].casefold()
                for m in v['messages']) or not query][:limit])
        if q:
            return fail(400,'schema')
        if path=='/health':
            return web.json_response(dict(version=1))
        if path=='/capabilities':
            return web.json_response({a:dict(read=(HOME/'.codex/sessions').is_dir() if a=='codex' else guest()[2] is not None,
                send=ops.SOCK.exists() if a=='codex' else bool(agy_ready()),
                new=ops.SOCK.exists() if a=='codex' else bool(agy_ready()),
                approvals=False,owned_approvals=a=="codex",restart=False) for a in ('agy','codex')})
        if path=='/agents/approvals':
            return web.json_response(self.approvals.listing())
        if path=='/handoff':
            return web.json_response(handoff())
        if path=='/kiosk/status':
            return web.json_response(await asyncio.to_thread(ops.status,*guest()[1:]))
        if path=='/mac/status':
            return web.json_response(await asyncio.to_thread(ops.mac))
        if path.startswith('/jobs/') and UUID.fullmatch(path[6:]):
            job=self.job(path[6:])
            if job:
                info=dict(id=path[6:],state=job[1],thread_id=job[2])
                if self.db.execute('SELECT 1 FROM agy_jobs WHERE id=?',(path[6:],)).fetchone():
                    info['agent']='agy'
                    cached=self.agy_answers.get(path[6:])
                    if cached and cached[0]>time.monotonic() and job[1]=='completed':
                        info['summary']=cached[1]
                return web.json_response(info)
        return fail(404,'missing')

    async def handle(self,req):
        try:
            self.agy_answers={k:v for k,v in self.agy_answers.items() if v[0]>time.monotonic()}
            response=await asyncio.wait_for(self.route(req),5)
        except (ValueError,TypeError,RecursionError):
            response=fail(400,'invalid')
        except Exception:
            response=fail(503,'unavailable')
        response.headers['Cache-Control']='no-store'
        return response


def main():
    options=json.loads(open('/data/options.json').read())
    token=options.get('kiosk_bridge_token','')
    if options.get('kiosk_bridge') is not True or not isinstance(token,str) or not re.fullmatch('[A-Za-z0-9_-]{43,128}',token):
        return
    del options
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    os.umask(0o077)
    account=pwd.getpwnam('stelab-ai')
    os.environ.clear()
    os.environ.update(HOME=str(HOME),PATH='/usr/bin:/bin',USER=account.pw_name)
    os.setgroups([])
    os.setgid(account.pw_gid)
    os.setuid(account.pw_uid)
    os.chdir(HOME)
    if os.getuid()==0:
        raise RuntimeError()
    sock=socket.socket()
    addr=interface(sock)
    sock.bind((str(addr.ip),8770))
    logging.disable(logging.CRITICAL)
    app=web.Application(client_max_size=8193,handler_args={'auto_decompress':False})
    app.router.add_route('*','/v1/{rest:.*}',Bridge(token,addr).handle)
    web.run_app(app,sock=sock,access_log=None,print=None,keepalive_timeout=5)


if __name__=='__main__':
    main()
