"""Private, atomic guest-to-kiosk status snapshots. Never share live SQLite files."""
import json
import os
from pathlib import Path
import stat
import tempfile
import time


def write_status(path, items, limits):
    target = Path(path)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as out:
        try:
            out.write(json.dumps(dict(version=1, ts=time.time(), items=items, limits=limits),
                                 allow_nan=False).encode())
            out.flush()
            os.replace(out.name, target)
        finally:
            Path(out.name).unlink(missing_ok=True)


def read_status(path):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return [], {}, False
            raw = f.read(65537)
            if len(raw)>65536:
                return [], {}, False
            data = json.loads(raw)
        elapsed = time.time() - data['ts']
        if data['version'] != 1 or not -5 <= elapsed <= 60 or len(data['items']) > 8:
            return [], {}, False
        rows = []
        for row in data['items']:
            if row['status'] not in ('running', 'waiting', 'idle') or row['id'] == 'err':
                return [], {}, False
            item = {key: str(row[key])[:200] for key in
                    ('id', 'status', 'raw_status', 'updated_at', 'detail', 'title')}
            item.update(agent='Antigravity', age_sec=max(0, int(row['age_sec'] + elapsed)))
            rows.append(item)
        limits = {}
        for key in ('gemini_5h', 'gemini_weekly', 'claude_5h', 'claude_weekly'):
            if key in data['limits']:
                v = data['limits'][key]
                pct = float(v['remaining_percent'])
                if 0 <= pct <= 100:
                    reset = str(v['resets_at'])[:20]
                    if any(c not in '0123456789 :.-TZ+' for c in reset):
                        return [], {}, False
                    limits[key] = dict(remaining_percent=pct, resets_at=reset)
        return rows, limits, True
    except (OSError, KeyError, TypeError, ValueError, OverflowError, RecursionError):
        return [], {}, False
