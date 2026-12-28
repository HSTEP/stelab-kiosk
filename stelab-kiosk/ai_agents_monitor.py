#!/usr/bin/env python3
"""Publish live Antigravity + ChatGPT (Codex) + AI_HANDOFF.md status to Home Assistant."""

import glob
import json
import os
import re
import sqlite3
import subprocess
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

AGY_DB = Path("/config/chatgpt/home/.gemini/antigravity-cli/conversation_summaries.db")
CODEX_DB = Path("/config/chatgpt/home/.codex/state_5.sqlite")
HANDOFF_MD = Path("/config/chatgpt/home/AI_HANDOFF.md")
TOKEN_FILE = Path("/run/s6/container_environment/SUPERVISOR_TOKEN")
ENTITY_URL = "http://supervisor/core/api/states/sensor.stelab_ai_agents"


def iso_age_sec(iso_str: str) -> float:
    try:
        s = iso_str.replace("Z", "+00:00").replace(" ", "T")
        # Truncate sub-microsecond precision if present (e.g. 9 digits)
        s = re.sub(r"(\.\d{6})\d+", r"\1", s)
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - dt).total_seconds())
    except Exception:
        return 1e9


def read_antigravity() -> list[dict]:
    items = []
    if not AGY_DB.exists():
        return items
    try:
        con = sqlite3.connect(f"file:{AGY_DB}?mode=ro", uri=True, timeout=2)
        rows = con.execute(
            """
            SELECT conversation_id, title, status, step_count, last_modified_time, not_fully_idle
            FROM conversation_summaries
            WHERE killed = 0 AND step_count > 0
            ORDER BY last_modified_time DESC
            LIMIT 8
            """
        ).fetchall()
        con.close()
        for cid, title, status, steps, lmt, not_idle in rows:
            age = iso_age_sec(str(lmt))
            st_upper = (status or "").upper()
            if "WAITING" in st_upper or "APPROVAL" in st_upper or "USER" in st_upper:
                norm = "waiting"
                detail = f"Čeká na potvrzení · {steps} kroků"
            elif ("RUNNING" in st_upper or not_idle) and age < 180:
                norm = "running"
                detail = f"Pracuje · {steps} kroků"
            else:
                norm = "idle"
                detail = f"Klid · {steps} kroků"
            items.append({
                "agent": "Antigravity",
                "id": cid[:8],
                "title": title or f"Konverzace {cid[:8]}",
                "status": norm,
                "raw_status": status,
                "age_sec": int(age),
                "updated_at": str(lmt)[:19],
                "detail": detail,
            })
    except Exception as e:
        items.append({
            "agent": "Antigravity",
            "id": "err",
            "title": "Chyba čtení DB",
            "status": "idle",
            "age_sec": 0,
            "updated_at": "",
            "detail": str(e)[:100],
        })
    return items


def check_codex_rollout_waiting(path_str: str) -> tuple[bool, str]:
    """Inspect tail of Codex rollout jsonl to detect unanswered user input / approval request."""
    try:
        p = Path(path_str)
        if not p.exists():
            return False, ""
        size = p.stat().st_size
        with p.open("rb") as f:
            f.seek(max(0, size - 32768))
            tail = f.read().decode("utf-8", "ignore")
        lines = [ln for ln in tail.splitlines() if ln.strip()]
        pending_q = ""
        for ln in lines[-40:]:
            if "request_user_input_async" in ln and "send_user_message_question_reply" not in ln:
                try:
                    d = json.loads(ln)
                    payload = d.get("payload", {})
                    if payload.get("type") in ("function_call", "custom_tool_call") or "question" in ln:
                        m = re.search(r'"question"\s*:\s*"([^"]{5,120})"', ln)
                        pending_q = m.group(1) if m else "Čeká na odpověď / potvrzení"
                except Exception:
                    pass
            elif "send_user_message_question_reply" in ln or '"role":"user"' in ln:
                pending_q = ""
        return bool(pending_q), pending_q
    except Exception:
        return False, ""


def read_codex() -> list[dict]:
    items = []
    if not CODEX_DB.exists():
        return items
    try:
        con = sqlite3.connect(f"file:{CODEX_DB}?mode=ro", uri=True, timeout=2)
        rows = con.execute(
            """
            SELECT id, COALESCE(NULLIF(name,''), NULLIF(title,''), 'Codex') AS label,
                   rollout_path, updated_at, model, reasoning_effort
            FROM threads
            WHERE archived = 0 AND COALESCE(thread_source, '') != 'guardian_review'
            ORDER BY updated_at DESC
            LIMIT 8
            """
        ).fetchall()
        con.close()
        now_ts = time.time()
        for tid, label, rpath, upd_ts, model, effort in rows:
            age = max(0, int(now_ts - float(upd_ts or 0)))
            waiting, q_text = (False, "")
            if age < 86400 and rpath:
                waiting, q_text = check_codex_rollout_waiting(rpath)
            if waiting:
                norm = "waiting"
                detail = f"Čeká na potvrzení: {q_text}"
            elif age < 45:
                norm = "running"
                detail = f"Pracuje ({model or 'Codex'})"
            else:
                norm = "idle"
                mins = age // 60
                ago = f"{mins} min" if mins < 120 else f"{mins // 60} h"
                detail = f"Klid · naposledy před {ago}"
            dt_str = datetime.fromtimestamp(float(upd_ts or 0), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
            items.append({
                "agent": "ChatGPT (Codex)",
                "id": tid[:8],
                "title": label,
                "status": norm,
                "age_sec": age,
                "updated_at": dt_str,
                "detail": detail,
            })
    except Exception as e:
        items.append({
            "agent": "ChatGPT (Codex)",
            "id": "err",
            "title": "Chyba čtení DB",
            "status": "idle",
            "age_sec": 0,
            "updated_at": "",
            "detail": str(e)[:100],
        })
    return items


def read_handoff() -> dict:
    res = {"tasks": [], "locks": [], "questions": []}
    if not HANDOFF_MD.exists():
        return res
    section = None
    for line in HANDOFF_MD.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = line.strip()
        if s.startswith("## "):
            h = s[3:].lower()
            if "aktivn" in h:
                section = "tasks"
            elif "zámk" in h or "upravovan" in h:
                section = "locks"
            elif "porada" in h or "second opinion" in h:
                section = "questions"
            else:
                section = None
        elif section and s.startswith("- ") and not s.startswith("- _("):
            clean = re.sub(r"\*\*|`", "", s[2:]).strip()
            res[section].append(clean[:140])
    return res


def read_codex_limits() -> dict:
    """Read latest Codex 5h (primary) and weekly (secondary) rate limits from newest rollout jsonl."""
    res = {}
    try:
        files = sorted(
            glob.glob("/config/chatgpt/home/.codex/sessions/*/*/*/*.jsonl"),
            key=os.path.getmtime,
            reverse=True,
        )
        if not files:
            return res
        p = Path(files[0])
        size = p.stat().st_size
        with p.open("rb") as f:
            f.seek(max(0, size - 262144))
            tail = f.read().decode("utf-8", "ignore")
        last_rl = None
        for ln in tail.splitlines():
            if "rate_limits" in ln:
                try:
                    obj = json.loads(ln)
                    rl = obj.get("payload", {}).get("rate_limits") or obj.get("rate_limits")
                    if rl and (rl.get("primary") or rl.get("secondary")):
                        last_rl = rl
                except Exception:
                    pass
        if not last_rl:
            return res
        for key, out_key in (("primary", "five_hour"), ("secondary", "weekly")):
            blk = last_rl.get(key)
            if isinstance(blk, dict) and blk.get("used_percent") is not None:
                used = float(blk["used_percent"])
                rem = max(0.0, min(100.0, round(100.0 - used, 1)))
                r_ts = blk.get("resets_at")
                r_str = ""
                if r_ts:
                    r_dt = datetime.fromtimestamp(float(r_ts)).astimezone()
                    r_str = r_dt.strftime("%d.%m. %H:%M") if key == "secondary" else r_dt.strftime("%H:%M")
                res[out_key] = {
                    "remaining_percent": rem,
                    "used_percent": round(used, 1),
                    "resets_at": r_str,
                }
        res["plan"] = last_rl.get("plan_type") or ""
    except Exception:
        pass
    return res


_AGY_LIMITS_CACHE: dict = {"ts": 0.0, "data": {}}


def read_agy_limits() -> dict:
    """Read Antigravity 5h & weekly remaining quotas via `agy usage --json` (cached 5 min)."""
    now = time.time()
    if now - _AGY_LIMITS_CACHE["ts"] < 300 and _AGY_LIMITS_CACHE["data"]:
        return _AGY_LIMITS_CACHE["data"]
    agy_bin = "/config/chatgpt/home/.local/bin/agy"
    if not Path(agy_bin).exists():
        return _AGY_LIMITS_CACHE["data"]
    try:
        env = dict(os.environ)
        env["HOME"] = "/config/chatgpt/home"
        cmd = ["su", "-s", "/bin/sh", "stelab-ai", "-c", f"{agy_bin} usage --json"] if os.geteuid() == 0 else [agy_bin, "usage", "--json"]
        out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=40 if os.getenv("STELAB_AGY_GUEST") else 15, env=env).decode("utf-8", "ignore")
        idx = out.find("{")
        if idx < 0:
            return _AGY_LIMITS_CACHE["data"]
        data = json.loads(out[idx:])
        groups = data.get("command", {}).get("data", {}).get("groups", [])
        res = {}
        id_map = {
            "gemini-5h": ("gemini_5h", False),
            "gemini-weekly": ("gemini_weekly", True),
            "3p-5h": ("claude_5h", False),
            "3p-weekly": ("claude_weekly", True),
        }
        for g in groups:
            for b in g.get("buckets", []):
                bid = b.get("id")
                if bid not in id_map:
                    continue
                out_key, is_weekly = id_map[bid]
                frac = b.get("remaining_fraction")
                if frac is None:
                    continue
                rem = max(0.0, min(100.0, round(float(frac) * 100.0, 1)))
                rt = b.get("reset_time") or ""
                r_str = ""
                if rt and not rt.startswith("1970-"):
                    try:
                        dt = datetime.fromisoformat(rt.replace("Z", "+00:00")).astimezone()
                        r_str = dt.strftime("%d.%m. %H:%M") if is_weekly else dt.strftime("%H:%M")
                    except Exception:
                        pass
                res[out_key] = {"remaining_percent": rem, "resets_at": r_str}
        if res:
            _AGY_LIMITS_CACHE["ts"] = now
            _AGY_LIMITS_CACHE["data"] = res
    except Exception:
        pass
    return _AGY_LIMITS_CACHE["data"]


def trim_active(items: list[dict], keep_idle: int = 2) -> list[dict]:
    active = [a for a in items if a["status"] in ("waiting", "running")]
    idle = [a for a in items if a["status"] not in ("waiting", "running")]
    return active + idle[:keep_idle]


_boot = time.time()
_last = {}
_pending = {}
_seen = set()


def completions(agent, rows):
    queue = _pending.setdefault(agent, [])
    for r in sorted(rows, key=lambda x:x['completed_at'] or ''):
        ts = r['completed_at']
        key = (agent,r['thread_id'],ts)
        if not ts or key in _seen:
            continue
        epoch = datetime.fromisoformat(ts).timestamp()
        if epoch > time.time()+1:
            continue
        _seen.add(key)
        if epoch > _boot:
            queue.append(r)
        elif agent not in _last or ts > _last[agent]['completed_at']:
            _last[agent] = r
    if queue:
        _last[agent] = queue.pop(0)
    value = _last.get(agent,{})
    return {'last_'+agent+'_'+k:value.get(k) for k in ('summary','thread_id','completed_at')}


def completion_attributes():
    from bridge_history import guest, history
    result = {}
    for agent in ('codex','agy'):
        try:
            rows = history('codex') if agent=='codex' else guest()[0]
            result.update(completions(agent, rows))
        except (OSError,ValueError,TypeError,OverflowError):
            result.update(completions(agent, []))
    return result


def publish_once() -> dict:
    snapshot = os.getenv("STELAB_AGY_STATUS")
    available = True
    if snapshot:
        from agy_status import read_status
        rows, agy_limits, available = read_status(snapshot)
        agy_items = trim_active(rows, 2)
    else:
        agy_items = trim_active(read_antigravity(), 2)
        agy_limits = read_agy_limits()
    codex_items = trim_active(read_codex(), 2)
    agents = agy_items + codex_items
    handoff = read_handoff()
    codex_limits = read_codex_limits()
    waiting = [a for a in agents if a["status"] == "waiting"]
    running = [a for a in agents if a["status"] == "running"]

    def agent_state(items: list[dict]) -> str:
        if any(a["status"] == "waiting" for a in items):
            return "waiting"
        if any(a["status"] == "running" for a in items):
            return "running"
        return "idle"

    agy_state = agent_state(agy_items) if available else "unavailable"
    codex_state = agent_state(codex_items)
    waiting_keys = [f"{a['agent']}:{a['id']}" for a in waiting]

    if waiting:
        state = f"Čeká na potvrzení ({len(waiting)})"
    elif running:
        state = f"Pracuje ({len(running)})"
    else:
        state = "Klid" if available else "Agy nedostupná"

    payload = {
        "state": state,
        "attributes": {
            **(completion_attributes() if os.environ.get('STELAB_COMPLETIONS')=='1' else {}),
            "friendly_name": "STELAB AI Agenti",
            "icon": "mdi:robot-outline",
            "antigravity_state": agy_state,
            "codex_state": codex_state,
            "running_count": len(running),
            "waiting_count": len(waiting),
            "waiting_keys": waiting_keys,
            "waiting_summary": "; ".join(f"{a['agent']}: {a['title']}" for a in waiting)[:250],
            "agents": agents[:8],
            "codex_limits": codex_limits,
            "agy_limits": agy_limits,
            "handoff_latest": handoff["tasks"][0] if handoff["tasks"] else "",
            "handoff_tasks": handoff["tasks"][:8],
            "handoff_locks": handoff["locks"][:5],
            "handoff_questions": handoff["questions"][:5],
            "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
    }
    tok = TOKEN_FILE.read_text().strip()
    req = urllib.request.Request(
        ENTITY_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        resp.read()
    return payload


if __name__ == "__main__":
    import sys
    if len(sys.argv) == 3 and sys.argv[1] == "--export-agy":
        from agy_status import write_status
        while True:
            if AGY_DB.is_file():
                limits = read_agy_limits()
                if time.time() - _AGY_LIMITS_CACHE["ts"] > 600:
                    limits = {}
                write_status(sys.argv[2], read_antigravity(), limits)
            time.sleep(15)
    elif "--once" in sys.argv:
        p = publish_once()
        print(json.dumps(p, ensure_ascii=False, indent=2))
    else:
        while True:
            try:
                publish_once()
            except Exception as exc:
                print(f"[ai_agents_monitor] error: {exc}", flush=True)
            time.sleep(15)
