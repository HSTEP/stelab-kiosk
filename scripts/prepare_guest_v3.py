from pathlib import Path
import sys,os
root=Path(sys.argv[1])
repo=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(repo/'scripts'))
from prepare_guest_v2 import patch
src=(repo/'stelab-kiosk/bridge_history.py').read_bytes()
raw=(root/'ram-network').read_bytes()
if patch(raw,src)!=(root/'ram-bridge-v2').read_bytes():
    raise ValueError('unexpected v2 image')
helper=src.split(b"if __name__ == '__main__':")[0]+(repo/'scripts/agy_worker.py').read_bytes()
compile(helper,'worker','exec')
marker=b"if __name__ == '__main__':"
src=src.replace(marker,marker+b"\n    if os.fork()==0:\n        exec("+repr(helper).encode()+b")\n        os._exit(0)")
out=patch(raw,src)
os.umask(0o077)
with Path(sys.argv[2]).open('xb') as f:
    f.write(out)
print(len(out))
