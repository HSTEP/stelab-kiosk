"""Public text only, shared by guest exporter and host reader."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

HOME = Path('/config/chatgpt/home')
EXCHANGE = HOME / '.local/share/stelab-agy/exchange'
UUID = re.compile(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}')
SECRET = re.compile(r'(?i)password|passwd|hesl[oa]|api.?key|secret|bearer|token|authorization|cookie|private.key|sk-|gh[pousr]_|https?://\S+[@?]|[A-Za-z0-9_+/=-]{30,}|<environment_context>|AGENTS\.md|system.prompt|\x60{3}|<tool|<internal|<developer')


def clean(value, size=600):
    if not isinstance(value, str) or SECRET.search(value) or any(not c.isprintable() and not c.isspace() for c in value):
        return ''
    return ' '.join(re.sub(r'[*_\x60#~]|\[([^]]+)\]\([^)]+\)', r'\1', value).split())[:size]


def bounded(path, limit, tail=False):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
        meta = os.fstat(f.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1:
            raise ValueError()
        if tail and meta.st_size > limit:
            f.seek(meta.st_size-limit)
            f.readline(limit)
        data = f.read(limit+1)
        if len(data) > limit:
            raise ValueError()
        return data


def timestamp(value):
    return datetime.fromisoformat(value.replace('Z','+00:00')).astimezone(timezone.utc).isoformat()


def row(agent, tid, messages, done=None, summary=''):
    return dict(agent=agent, thread_id=tid, messages=messages[-3:],
                completed_at=done, summary=clean(summary, 240))


def parse(path, agent, tid, detail=False):
    msgs, done, final = [], None, ''
    for line in bounded(path, 262144, True).splitlines():
        try:
            d = json.loads(line)
            if agent == 'codex':
                if d.get('type') != 'event_msg':
                    continue
                p = d['payload']
                if p.get('type') == 'task_complete' and p.get('last_agent_message'):
                    done, final = timestamp(d['timestamp']), p['last_agent_message']
                if p.get('type') != 'item_completed' or p.get('thread_id') != tid:
                    continue
                item = p['item']
                if item['type'] == 'UserMessage':
                    role = 'user'
                elif item['type'] == 'AgentMessage' and item.get('phase') == 'final_answer':
                    role = 'assistant'
                else:
                    continue
                msg = clean(' '.join(c['text'] for c in item['content'] if c['type'] in ('Text','text')))
            else:
                if d.get('status') != 'DONE':
                    continue
                if (d.get('type'), d.get('source')) == ('USER_INPUT','USER_EXPLICIT'):
                    role = 'user'
                elif (d.get('type'), d.get('source')) == ('PLANNER_RESPONSE','MODEL') and not d.get('tool_calls'):
                    role = 'assistant'
                    done, final = timestamp(d['created_at']), d.get('content')
                else:
                    continue
                msg = clean(d.get('content'))
            if msg:
                msgs.append(dict(role=role, text=msg))
        except (ValueError, KeyError, TypeError, RecursionError, AttributeError, OverflowError):
            continue
    result = row(agent, tid, msgs, done, final)
    if detail:
        result['messages'] = msgs[-10:]
    return result


def history(agent, detail_id=None):
    files = (HOME/'.codex/sessions').glob('*/*/*/rollout-*.jsonl') if agent == 'codex' else (
        HOME/'.gemini/antigravity-cli/brain').glob('*/.system_generated/logs/transcript.jsonl')
    rows = []
    for path in sorted(files, key=lambda p:p.lstat().st_mtime, reverse=True)[:32 if agent=='codex' else 8]:
        tid = path.stem[-36:] if agent == 'codex' else path.parents[2].name
        if not UUID.fullmatch(tid) or any(path.parents[i].is_symlink() for i in range(4)):
            continue
        try:
            if detail_id and tid != detail_id:
                continue
            v = parse(path, agent, tid, detail=bool(detail_id))
            if v['messages'] or v['completed_at']:
                rows.append(v)
        except OSError:
            continue
    return rows


START = time.time()
_watermark = 0


def guest_export(target):
    logs = (HOME/'.gemini/antigravity-cli/log').glob('cli-*.log')
    latest = max(logs, key=lambda p:p.stat().st_mtime, default=None)
    remote = None
    if latest and latest.stat().st_mtime >= START:
        states = re.findall(rb'Connection status: (Connected|Disconnected)', bounded(latest, 131072, True))
        if states:
            remote = states[-1].decode()
    data = dict(version=2, ts=time.time(), rows=history('agy'), remote=remote)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as out:
        out.write(json.dumps(data, ensure_ascii=False).encode())
    os.replace(out.name, target)


def guest():
    global _watermark
    try:
        if EXCHANGE.is_symlink():
            raise ValueError()
        d = json.loads(bounded(EXCHANGE/'public-v2.json', 65536))
        ts = d['ts']
        if d['version'] != 2 or not -2 <= time.time()-ts <= 45 or ts < _watermark:
            raise ValueError()
        if d['remote'] not in (None, 'Connected', 'Disconnected') or len(d['rows']) > 8:
            raise ValueError()
        rows = []
        for v in d['rows']:
            if not UUID.fullmatch(v['thread_id']) or len(v['messages']) > 3:
                raise ValueError()
            msgs = []
            for m in v['messages']:
                if m['role'] not in ('user','assistant'):
                    raise ValueError()
                if clean(m['text']):
                    msgs.append(dict(role=m['role'], text=clean(m['text'])))
            done = timestamp(v['completed_at']) if v['completed_at'] else None
            if done and datetime.fromisoformat(done).timestamp() > ts+2:
                raise ValueError()
            rows.append(row('agy', v['thread_id'], msgs, done, v['summary']))
        _watermark = ts
        return rows, d['remote'], ts
    except (OSError, KeyError, AttributeError, ValueError, TypeError, OverflowError, RecursionError):
        return [], None, None



def atomic(target, data):
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as out:
        out.write(json.dumps(data, ensure_ascii=False).encode())
    os.replace(out.name, target)


def respond(folder, seen):
    request = json.loads(bounded(folder/'detail-request-v2.json',512))
    nonce, tid = request['nonce'], request['thread_id']
    if (set(request) != {'nonce','thread_id','ts','version'} or request['version']!=2
            or not UUID.fullmatch(tid) or not re.fullmatch('[a-f0-9]{32}',nonce)
            or not 0 <= time.time()-request['ts'] <= 4 or nonce in seen):
        return
    seen[nonce] = time.time()
    rows = history('agy', tid)
    atomic(folder/'detail-response-v2.json',dict(version=2,nonce=nonce,ts=time.time(),rows=rows))


async def detail(tid):
    import asyncio
    import secrets
    if EXCHANGE.is_symlink() or not UUID.fullmatch(tid):
        raise ValueError()
    nonce = secrets.token_hex(16)
    start = time.time()
    request = EXCHANGE/'detail-request-v2.json'
    atomic(request,dict(version=2,nonce=nonce,ts=start,thread_id=tid))
    try:
        for _ in range(32):
            await asyncio.sleep(.1)
            try:
                reply=json.loads(bounded(EXCHANGE/'detail-response-v2.json',32768))
            except FileNotFoundError:
                continue
            if reply['nonce'] != nonce:
                continue
            if reply['version']!=2 or not start<=reply['ts']<=time.time()+1 or len(reply['rows'])>1:
                raise ValueError()
            rows=[]
            for v in reply['rows']:
                if v['thread_id']!=tid or len(v['messages'])>10:
                    raise ValueError()
                messages=[]
                for m in v['messages']:
                    if m['role'] not in ('user','assistant'):
                        raise ValueError()
                    if clean(m['text']):
                        messages.append(dict(role=m['role'],text=clean(m['text'])))
                result=row('agy',tid,[],timestamp(v['completed_at']) if v['completed_at'] else None,v['summary'])
                result['messages']=messages
                rows.append(result)
            return rows
        raise TimeoutError()
    finally:
        request.unlink(missing_ok=True)
        (EXCHANGE/'detail-response-v2.json').unlink(missing_ok=True)


if __name__ == '__main__':
    folder = Path('/bridge')
    seen = {}
    next_export = 0
    while True:
        try:
            if time.monotonic() >= next_export:
                next_export = time.monotonic()+15
                guest_export(folder/'public-v2.json')
            seen={k:t for k,t in seen.items() if time.time()-t < 10}
            respond(folder,seen)
            reply=folder/'detail-response-v2.json'
            if reply.exists() and time.time()-reply.lstat().st_mtime>5:
                reply.unlink(missing_ok=True)
        except Exception:
            pass
        time.sleep(.5)
