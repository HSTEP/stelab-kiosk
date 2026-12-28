"""Build a separate guest initramfs from the actual installed newc archive."""
from pathlib import Path
import os
import sys


def patch(archive, helper):
    i=0
    while archive[i:i+6]==b'070701':
        fields=[int(archive[j:j+8],16) for j in range(i+6,i+110,8)]
        start=(i+110+fields[11]+3)&~3
        end=(start+fields[6]+3)&~3
        if archive[i+110:i+109+fields[11]]==b'check':
            check=archive[start:start+fields[6]]
            marker=b' python3 /usr/monitor/ai_agents_monitor.py --export-agy /bridge/status.json &'
            if check.count(marker)!=1 or b'JARVIS_PUBLIC_V2' in check or b'JARVIS_PUBLIC_V2' in helper:
                raise ValueError('unsupported guest')
            new=check.replace(marker,b" python3 -I - <<'JARVIS_PUBLIC_V2' &\n"+helper+
                              b"\nJARVIS_PUBLIC_V2\n public_pid=$!\n"+marker)
            if new.count(b'kill "$reporter"')!=1:
                raise ValueError('unsupported cleanup')
            new=new.replace(b'kill "$reporter"',b'kill "$reporter" "$public_pid"')
            out=archive[:i+54]+('%08X'%len(new)).encode()+archive[i+62:start]+new+b'\0'*(-len(new)%4)+archive[end:]
            return out+b'\0'*(-len(out)%512)
        i=end
    raise ValueError('missing check')


if __name__=='__main__':
    os.umask(0o077)
    root=Path(sys.argv[1])
    target=Path(sys.argv[2])
    if not target.is_dir() or target.resolve()==root.resolve():
        raise ValueError('use a separate staging directory')
    source=Path(__file__).resolve().parents[1]/'stelab-kiosk/bridge_history.py'
    image=patch((root/'ram-network').read_bytes(),source.read_bytes())
    launcher=(root/'run.sh').read_text()
    if launcher.count('-initrd ram-network ')!=1:
        raise ValueError('unexpected launcher')
    with (target/'ram-bridge-v2').open('xb') as f:
        f.write(image)
    with (target/'run.sh').open('x') as f:
        f.write(launcher.replace('-initrd ram-network ','-initrd ram-bridge-v2 '))
