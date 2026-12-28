"""One-shot guest worker. Embedded into the private guest, never opens a listener."""
import sys
import subprocess
import signal
import threading
import secrets

folder = Path('/bridge')
request = folder/'agy-in-v3.json'
response = folder/'agy-out-v3.json'
ready = folder/'agy-ready-v3.json'
boot = secrets.token_hex(16)


def answer(nonce, state, tid=None, text='', code=''):
    atomic(response, dict(nonce=nonce, boot=boot, state=state, thread_id=tid,
                          summary=clean(text, 450), code=code, ts=time.time()))


def idle():
    data = json.loads(bounded(folder/'status.json', 131072))
    return (-2 <= time.time()-data['ts'] < 75 and
            all(x['status']=='idle' for x in data['items']))


def process(nonce, msg, tid):
    args = ['agy','--sandbox','--disable-slash-commands','--input-format','stream-json',
            '--output-format','stream-json','--print-timeout','210s']
    if tid:
        args.extend(['--conversation',tid])
    body = json.dumps({'event':'user','message':{'content':msg}},ensure_ascii=False).encode()+b'\n'
    proc = subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                            close_fds=True,start_new_session=True)
    def stop():
        if proc.poll() is None:
            try: os.killpg(proc.pid,signal.SIGKILL)
            except ProcessLookupError: pass
    timer=threading.Timer(230,stop)
    timer.start()
    try:
        proc.stdin.write(body)
        proc.stdin.close()
        count=0
        while True:
            raw=proc.stdout.readline(1024*1024)
            if not raw:
                return answer(nonce,'failed',code='no_result')
            if not raw.endswith(b'\n'):
                return answer(nonce,'unknown',code='overflow')
            count+=1
            event=json.loads(raw)
            if event.get('event')=='init':
                current=event.get('conversation_id','')
                if not UUID.fullmatch(current) or (tid and tid!=current):
                    return answer(nonce,'unknown',code='thread_mismatch')
                tid=current
                answer(nonce,'delivered',tid)
            if event.get('event')=='result':
                result=event['result']
                current=result.get('conversation_id','')
                if result.get('status')!='SUCCESS':
                    return answer(nonce,'failed',tid,code='cli_error')
                if not UUID.fullmatch(current) or (tid and tid!=current):
                    return answer(nonce,'unknown',code='thread_mismatch')
                return answer(nonce,'completed',current,result.get('response',''))
    finally:
        try: proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            stop()
            proc.wait()
        timer.cancel()


def serve():
    while not (folder/'remote').exists():
        time.sleep(1)
    seen={}
    last=0
    while True:
        try:
            now=time.time()
            if now-last>=4:
                atomic(ready,dict(boot=boot,ts=now,idle=idle()))
                last=now
            if response.exists() and now-response.lstat().st_mtime>45:
                response.unlink()
            if request.exists():
                obj=json.loads(bounded(request,12288))
                nonce=obj['nonce']
                seen={k:t for k,t in seen.items() if now-t<60}
                if (set(obj)=={'boot','nonce','ts','message','thread_id'} and obj['boot']==boot and
                    re.fullmatch('[a-f0-9]{32}',nonce) and nonce not in seen and -2<=now-obj['ts']<10):
                    seen[nonce]=now
                    msg,tid=obj['message'],obj['thread_id']
                    if (not isinstance(msg,str) or not 1<=len(msg)<=2000 or not msg.isprintable()
                        or not msg.strip() or msg.lstrip().startswith('/') or
                        (tid is not None and (not UUID.fullmatch(tid) or not history('agy',tid)))):
                        answer(nonce,'failed',code='invalid')
                    elif not idle():
                        answer(nonce,'failed',code='busy')
                    else:
                        atomic(ready,dict(boot=boot,ts=now,idle=False))
                        try: process(nonce,msg,tid)
                        except Exception as exc: answer(nonce,'unknown',code=type(exc).__name__)
                        last=0
        except Exception:
            pass
        time.sleep(.5)

if __name__=='__main__':
    serve()

