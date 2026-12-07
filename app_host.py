#!/usr/bin/env python3
"""
Lightweight Web App Host & Control Server for Companion OS.
Runs on 127.0.0.1:8080:
- Serves AI.html and static files from the project directory.
- Controls and monitors the local STT/TTS FastAPI server (stt_server.py on port 8000)
  via /api/server/status, /api/server/start, and /api/server/stop.
- Controls and monitors local llama-server (router mode, port 8001) auto-loading any
  .gguf placed in models/  via /api/llm/status, /api/llm/start, /api/llm/stop.
- Exposes /api/local-models  (GET) — returns sorted list of .gguf files in models/.
- Exposes /api/search  (POST {query,mode}) — zero-API-key DDGS web/news search,
  returns {results, context_block, triggered, search_type}.
"""

import os
import sys
import json
import time
import re
import random
import uuid
import socket
import signal
import atexit
import shutil
import subprocess
import threading
from datetime import datetime, timedelta
import urllib.request
import urllib.error
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

try:
    import psutil
except ImportError:
    psutil = None

DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(DIR)

# ==================== WEB SEARCH ENGINE (Parallel Direct + TTL Cache) ====================
from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FuturesTimeoutError
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import html as _html

_SEARCH_UA = "CompanionOS/1.0 (Linux; lightweight-local-assistant)"
_SEARCH_CACHE = {}
_SEARCH_CACHE_LOCK = threading.Lock()
_SEARCH_CACHE_TTL = 720.0  # 12 minutes

# Patterns that signal the user wants live/current info
_NEWS_RE = re.compile(
    r"\b(news|headline|headlines|today|tonight|this week|just happened|breaking|latest|trending|"
    r"recently|current|live|score|scores|match|game result|election|update|updates|"
    r"what happened|happened today|happened recently|2025|2026|2027)\b",
    re.IGNORECASE
)
_FACT_RE = re.compile(
    r"\b(price|cost|how much|stock|weather|forecast|temperature|when does|when is|when did|when will|when are|"
    r"who is|who was|who are|where is|what is|release date|release|released|launched|announced|"
    r"cinema|theater|theaters|theatre|movie|premiere|schedule|season \d|episode \d|trailer|review|vs\b)\b",
    re.IGNORECASE
)
_FOLLOWUP_RE = re.compile(r"\b(again|double check|verify|make sure|are you sure)\b", re.IGNORECASE)
_ENTITY_RE = re.compile(r"\b[A-Z][a-zA-Z0-9]{2,}\s+[A-Z][a-zA-Z0-9]{2,}\b")
_MATH_RE = re.compile(r"^\s*[\d\s+\-*/().=%]+\s*$")
_SEARCH_PREFIX = re.compile(r"^/search\s+", re.IGNORECASE)

# Phrases that are definitely casual/roleplay — skip search
_SKIP_RE = re.compile(
    r"\b(how are you|how do you|tell me about yourself|what do you think|do you like|"
    r"what['']?s your|your opinion|okay|lol|lmao|haha|bruh|hm+|wow|nice|cool|sure|"
    r"thanks|thank you|goodnight|good morning|good night|bye|hello|hi|hey)\b",
    re.IGNORECASE
)

SEARCH_SNIPPET_MAX = 220  # characters per result snippet
_CONTEXT_CHAR_BUDGET = 950  # ~180-250 tokens for 3B 4k context


def should_search_with_reason(query: str):
    """
    Classify whether a query needs live web search.
    Returns (search_type, cleaned_query, trigger_reason).
    """
    q = query.strip()
    if _SEARCH_PREFIX.match(q):
        return ("text", _SEARCH_PREFIX.sub("", q).strip(), "explicit_prefix")
    if len(q) < 8 or _MATH_RE.match(q):
        return (None, q, "skip_short_or_math")
    if _NEWS_RE.search(q):
        return ("news", q, "news_or_temporal")
    if _FACT_RE.search(q):
        return ("text", q, "fact_query")
    if _FOLLOWUP_RE.search(q):
        return ("text", q, "uncertainty_followup")
    if _ENTITY_RE.search(q):
        return ("text", q, "named_entity")
    if _SKIP_RE.search(q):
        return (None, q, "skip_casual")
    return (None, q, "skip_default")


def should_search(query: str):
    """Backward-compatible wrapper returning (search_type, cleaned_query)."""
    st, cq, _ = should_search_with_reason(query)
    return (st, cq)


_FILLER_RE = re.compile(
    r"^\s*(?:hey|hi|hello|yo|luna|plum|please|pls|can you|could you|would you|"
    r"tell me|check|look up|search for|find|what's|whats|what is|what are|about)\b[\s,:-]*",
    re.IGNORECASE,
)
_TRAILING_FILLER_RE = re.compile(r"\b(?:again|please|pls)\s*[?!.]*$", re.IGNORECASE)
_YEAR_RECENCY_RE = re.compile(r"\b(2025|2026|2027|today|tonight|latest|recent|recently|current|news)\b", re.IGNORECASE)


_TYPO_MAP = {
    "pakstan": "pakistan",
    "comercial": "commercial",
    "dosnt": "does not",
    "neiches": "niches",
    "theatres": "theaters",
    "wether": "weather",
    "teh": "the",
    "recieve": "receive",
    "whos": "who is",
    "relase": "release",
    "upcomming": "upcoming",
}
_TYPO_RE = re.compile(r"\b(" + "|".join(re.escape(k) for k in _TYPO_MAP) + r")\b", re.IGNORECASE)
_DOOMSDAY_RE = re.compile(r"(?<!avengers\s)\bdoomsday\b", re.IGNORECASE)


def _normalize_typos(text: str) -> str:
    """Normalize common user typos and expand standalone 'doomsday' without duplicating 'Avengers'."""
    out = _TYPO_RE.sub(lambda m: _TYPO_MAP[m.group(0).lower()], text)
    out = _DOOMSDAY_RE.sub("Avengers Doomsday", out)
    return out


def _clean_search_query(query: str) -> str:
    """Strip conversational filler and normalize typos to extract concise search keywords."""
    q = _normalize_typos(query.strip())
    for _ in range(6):
        nq = _FILLER_RE.sub("", q).strip()
        if nq == q:
            break
        q = nq
    q = _TRAILING_FILLER_RE.sub("", q).strip()
    return q.rstrip("?!. ").strip() or query.strip()


def _split_queries(clean_q: str):
    """Return (news_q, entity_q) from a cleaned query."""
    news_q = clean_q
    entity_q = re.sub(r"\s+", " ", _YEAR_RECENCY_RE.sub("", clean_q)).strip() or clean_q
    return news_q, entity_q


def _fetch_google_news_rss(news_q: str, timeout: float = 1.8):
    url = f"https://news.google.com/rss/search?q={urllib.parse.quote_plus(news_q)}&hl=en-US&gl=US&ceid=US:en"
    req = urllib.request.Request(url, headers={"User-Agent": _SEARCH_UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        xml_bytes = resp.read()
    root = ET.fromstring(xml_bytes)
    items = []
    for item in root.findall("./channel/item")[:3]:
        title = (item.findtext("title") or "").strip()[:120]
        pub = (item.findtext("pubDate") or "").strip()[:25]
        link = (item.findtext("link") or "").strip()
        if title:
            items.append({"source": "google_news", "title": title, "url": link, "snippet": pub})
    return items


def _fetch_wikipedia_summary(entity_q: str, timeout: float = 1.8):
    os_url = f"https://en.wikipedia.org/w/api.php?action=opensearch&search={urllib.parse.quote_plus(entity_q)}&limit=1&format=json"
    req = urllib.request.Request(os_url, headers={"User-Agent": _SEARCH_UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore"))
    if not isinstance(data, list) or len(data) < 2 or not data[1]:
        return []
    title = data[1][0]
    sum_url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{urllib.parse.quote(title.replace(' ', '_'))}"
    req2 = urllib.request.Request(sum_url, headers={"User-Agent": _SEARCH_UA})
    with urllib.request.urlopen(req2, timeout=timeout) as resp2:
        sdata = json.loads(resp2.read().decode("utf-8", errors="ignore"))
    extract = (sdata.get("extract") or "").strip()[:260]
    page_url = sdata.get("content_urls", {}).get("desktop", {}).get("page", "")
    if not extract:
        return []
    return [{"source": "wikipedia", "title": title[:120], "url": page_url, "snippet": extract}]


def _fetch_ddg_instant(entity_q: str, timeout: float = 1.8):
    url = f"https://api.duckduckgo.com/?q={urllib.parse.quote_plus(entity_q)}&format=json&no_html=1&skip_disambig=1"
    req = urllib.request.Request(url, headers={"User-Agent": _SEARCH_UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore"))
    text = (data.get("AbstractText") or data.get("Answer") or "").strip()
    if not text and isinstance(data.get("RelatedTopics"), list) and data["RelatedTopics"]:
        first = data["RelatedTopics"][0]
        if isinstance(first, dict):
            text = (first.get("Text") or "").strip()
    if not text:
        return []
    return [{
        "source": "ddg_instant",
        "title": (data.get("Heading") or entity_q)[:120],
        "url": data.get("AbstractURL") or "",
        "snippet": text[:SEARCH_SNIPPET_MAX],
    }]


def run_search(query: str, search_type: str, max_results: int = 3, trigger_reason: str = "auto"):
    """
    Fast parallel web search (Google News RSS, Wikipedia, DDG Instant) with 2.2s deadline
    and short-TTL cache. Returns (results, error_msg).
    """
    t0 = time.time()
    clean_q = _clean_search_query(query)
    news_q, entity_q = _split_queries(clean_q)
    cache_key = (search_type, clean_q.lower())

    with _SEARCH_CACHE_LOCK:
        cached = _SEARCH_CACHE.get(cache_key)
        if cached and (time.time() - cached[0]) < _SEARCH_CACHE_TTL:
            wall_ms = int((time.time() - t0) * 1000)
            print(f'[Search] trigger={trigger_reason} wall_ms={wall_ms} sources=cache query="{clean_q[:60]}"')
            return cached[1], None

    results = []
    sources_hit = []
    source_errors = {}
    error_msg = None

    ex = ThreadPoolExecutor(max_workers=3)
    try:
        futures = {
            ex.submit(_fetch_google_news_rss, news_q, 1.8): "google_news",
            ex.submit(_fetch_wikipedia_summary, entity_q, 1.8): "wikipedia",
            ex.submit(_fetch_ddg_instant, entity_q, 1.8): "ddg_instant",
        }
        try:
            for fut in as_completed(futures, timeout=2.2):
                src = futures[fut]
                try:
                    items = fut.result()
                    if items:
                        results.extend(items)
                        sources_hit.append(src)
                except Exception as exc:
                    source_errors[src] = str(exc)
        except FuturesTimeoutError:
            source_errors["deadline"] = "as_completed_timeout"
    finally:
        ex.shutdown(wait=False, cancel_futures=True)

    if results:
        with _SEARCH_CACHE_LOCK:
            _SEARCH_CACHE[cache_key] = (time.time(), results)
    elif source_errors:
        error_msg = "; ".join(f"{k}: {v}" for k, v in source_errors.items())

    wall_ms = int((time.time() - t0) * 1000)
    src_str = ",".join(sources_hit) if sources_hit else "none"
    print(f'[Search] trigger={trigger_reason} wall_ms={wall_ms} sources={src_str} query="{clean_q[:60]}"' + (f" errors={source_errors}" if not results and source_errors else ""))
    return results, error_msg


_DATE_FACT_RE = re.compile(
    r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
    r"\s+\d{1,2}(?:st|nd|rd|th)?(?:,\s*\d{4})?|\b202[5-9]\b",
    re.IGNORECASE,
)


def format_search_context(results, search_type: str) -> str:
    """
    Extract key dates/status facts and pack top results into a compact
    [Live Web Context] block (~180-250 tokens max) for 3B grounding.
    """
    if not results:
        return ""

    # Extract explicit dates/years from titles and snippets for Key Facts
    facts = []
    seen_facts = set()
    for r in results:
        blob = f"{r.get('title', '')} {r.get('snippet', '')}"
        for m in _DATE_FACT_RE.findall(blob):
            norm = m.strip()
            if norm.lower() not in seen_facts:
                seen_facts.add(norm.lower())
                facts.append(norm)
            if len(facts) >= 4:
                break
        if len(facts) >= 4:
            break

    lines = ["[Live Web Context — rely directly on these dates/facts; do not hedge or guess]"]
    if facts:
        lines.append("Key Facts: " + ", ".join(facts))

    wiki = [r for r in results if r.get("source") == "wikipedia"][:1]
    news = [r for r in results if r.get("source") == "google_news"][:3]
    other = [r for r in results if r.get("source") not in ("wikipedia", "google_news")][:2]

    for r in wiki:
        lines.append(f"Wiki: {r['title']} — {r['snippet'][:180]}")
    for r in news:
        date_part = f" ({r['snippet'][:16]})" if r.get("snippet") else ""
        lines.append(f"News: {r['title']}{date_part}")
    for r in other:
        lines.append(f"Web: {r['title']} — {r['snippet'][:160]}")
    lines.append("[End Live Web Context]")

    block = "\n".join(lines)
    if len(block) > _CONTEXT_CHAR_BUDGET:
        block = block[:_CONTEXT_CHAR_BUDGET - 25].rstrip() + "\n[End Live Web Context]"
    return block


# ==================== DESKTOP PRESENCE WATCHER ====================
ACTIVITY_MONITOR_SCRIPT = os.path.join(DIR, "activity_monitor.sh")
_presence_lock = threading.Lock()
_presence_snapshot = {
    "focused": "none",
    "open_apps": "none",
    "recent_shell": "none",
    "system": "",
    "media": "none",
    "updated_at": 0.0,
}
_presence_pending_event = None
_presence_last_event_at = 0.0
_presence_last_high_ram_at = 0.0

# Dwell-time tracking for app_focus (~12s)
_presence_settled_focus = None
_presence_candidate_focus = None
_presence_candidate_focus_since = 0.0

# Previous values for shell_command and media_change
_presence_last_shell = None
_presence_last_media = None

# Randomized idle check-in (60-1200s)
_presence_last_activity_at = time.time()
_presence_idle_target = random.randint(60, 1200)


def _is_self_media(media_str: str) -> bool:
    """Ignore media titles/sources/players matching Plum Core, Companion OS, Kokoro, or TTS."""
    low = (media_str or "").lower()
    if not low or low == "none":
        return True
    return any(tok in low for tok in ("plum core", "companion os", "kokoro", "tts"))


def _is_tts_suppressed(now: float) -> bool:
    with _tts_lock:
        return _tts_playing or (now < _tts_cooldown_until)


def set_tts_state(playing: bool):
    global _tts_playing, _tts_cooldown_until
    with _tts_lock:
        _tts_playing = bool(playing)
        if not playing:
            _tts_cooldown_until = time.time() + 5.0


# ==================== ALARMS, SCHEDULE & TIME GROUNDING ====================
ALARMS_FILE = os.path.join(DIR, "alarms_events.json")
_alarms_lock = threading.Lock()
_alarm_pending_alerts = []
_tts_lock = threading.Lock()
_tts_playing = False
_tts_cooldown_until = 0.0


def _load_alarms():
    if not os.path.isfile(ALARMS_FILE):
        return []
    try:
        with open(ALARMS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_alarms(alarms):
    try:
        with open(ALARMS_FILE, "w", encoding="utf-8") as f:
            json.dump(alarms, f, indent=2)
    except Exception as exc:
        print(f"[ALARMS] Save error: {exc}")


def _parse_iso_local(ts_str: str, now_dt: datetime):
    s = (ts_str or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.strptime(s[:19], fmt)
            return dt.replace(tzinfo=now_dt.tzinfo)
        except ValueError:
            pass
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=now_dt.tzinfo)
        return dt
    except Exception:
        return None


def get_time_and_schedule_context() -> dict:
    now_dt = datetime.now().astimezone()
    tz_name = now_dt.tzname() or "Local"
    time_12 = now_dt.strftime("%I:%M %p").lstrip("0")
    time_24 = now_dt.strftime("%H:%M")
    date_str = now_dt.strftime("%Y-%m-%d")
    day_str = now_dt.strftime("%A")

    with _alarms_lock:
        alarms = _load_alarms()
    active = [a for a in alarms if a.get("status") == "active"]
    active.sort(key=lambda a: a.get("trigger_at", ""))

    if active:
        items = [f"{a.get('label', 'Reminder')} @ {a.get('trigger_at', '')[:16]} ({a.get('repeat', 'once')})" for a in active[:5]]
        sched_line = "Active Alarms/Events: " + "; ".join(items)
    else:
        sched_line = "Active Alarms/Events: none"

    time_line = f"[Live Time & Schedule: {day_str}, {date_str} | {time_12} ({time_24}) {tz_name} | {sched_line}]"
    action_guide = (
        "SCHEDULING ACTIONS: If the user asks to set, list, or cancel an alarm, reminder, timer, or event, "
        "include the matching tag in your reply text and confirm naturally in character:\n"
        "- Set: [ACTION:SET_ALARM time=\"YYYY-MM-DD HH:MM\" repeat=\"once|daily|weekdays\" label=\"short label\"]\n"
        "- List: [ACTION:LIST_ALARMS]\n"
        "- Cancel: [ACTION:CANCEL_ALARM id_or_label=\"matching label or id\"]\n"
        "Never guess the current time; always use [Live Time & Schedule] above."
    )
    return {
        "time_line": time_line,
        "schedule_line": sched_line,
        "action_guide": action_guide,
        "active_alarms": active,
    }


_ACTION_TAG_RE = re.compile(r"\[ACTION:(SET_ALARM|LIST_ALARMS|CANCEL_ALARM)(?:\s+([^\]]*))?\]", re.IGNORECASE)
_ATTR_RE = re.compile(r'(\w+)="([^"]*)"')


def process_reply_actions(text: str) -> dict:
    """Parse [ACTION:...] tags from model output, execute them on alarms_events.json, and strip tags."""
    if not text or "[ACTION:" not in text.upper():
        return {"clean_text": text, "actions": []}

    now_dt = datetime.now().astimezone()
    executed = []

    def _handle(match):
        kind = match.group(1).upper()
        attrs = dict(_ATTR_RE.findall(match.group(2) or ""))
        with _alarms_lock:
            alarms = _load_alarms()
            if kind == "SET_ALARM":
                dt = _parse_iso_local(attrs.get("time", ""), now_dt)
                if dt is None:
                    dt = now_dt + timedelta(minutes=5)
                repeat = attrs.get("repeat", "once").lower()
                if repeat not in ("once", "daily", "weekdays"):
                    repeat = "once"
                label = (attrs.get("label") or "Reminder").strip()
                entry = {
                    "id": uuid.uuid4().hex[:8],
                    "label": label,
                    "trigger_at": dt.isoformat(timespec="seconds"),
                    "repeat": repeat,
                    "status": "active",
                }
                alarms.append(entry)
                _save_alarms(alarms)
                executed.append({"type": "SET_ALARM", "entry": entry})
            elif kind == "LIST_ALARMS":
                active = [a for a in alarms if a.get("status") == "active"]
                executed.append({"type": "LIST_ALARMS", "count": len(active)})
            elif kind == "CANCEL_ALARM":
                target = (attrs.get("id_or_label") or "").strip().lower()
                cancelled = 0
                for a in alarms:
                    if a.get("status") == "active" and (
                        a.get("id", "").lower() == target or target in a.get("label", "").lower()
                    ):
                        a["status"] = "cancelled"
                        cancelled += 1
                if cancelled:
                    _save_alarms(alarms)
                executed.append({"type": "CANCEL_ALARM", "cancelled": cancelled, "target": target})
        return ""

    clean = _ACTION_TAG_RE.sub(_handle, text)
    clean = re.sub(r"\s{2,}", " ", clean).strip()
    return {"clean_text": clean, "actions": executed}


def _alarm_watcher_loop():
    while True:
        try:
            now_dt = datetime.now().astimezone()
            due_alerts = []
            with _alarms_lock:
                alarms = _load_alarms()
                changed = False
                for a in alarms:
                    if a.get("status") != "active":
                        continue
                    trig = _parse_iso_local(a.get("trigger_at", ""), now_dt)
                    if trig is None or trig > now_dt:
                        continue
                    due_alerts.append(dict(a))
                    rep = a.get("repeat", "once")
                    if rep == "daily":
                        nxt = trig + timedelta(days=1)
                        while nxt <= now_dt:
                            nxt += timedelta(days=1)
                        a["trigger_at"] = nxt.isoformat(timespec="seconds")
                    elif rep == "weekdays":
                        nxt = trig + timedelta(days=1)
                        while nxt <= now_dt or nxt.weekday() >= 5:
                            nxt += timedelta(days=1)
                        a["trigger_at"] = nxt.isoformat(timespec="seconds")
                    else:
                        a["status"] = "fired"
                    changed = True
                if changed:
                    _save_alarms(alarms)

            for a in due_alerts:
                label = a.get("label", "Reminder")
                try:
                    if shutil.which("notify-send"):
                        subprocess.Popen(["notify-send", "Plum Core // Alarm", label])
                except Exception:
                    pass
                with _alarms_lock:
                    _alarm_pending_alerts.append({
                        "id": a.get("id"),
                        "label": label,
                        "trigger_at": a.get("trigger_at"),
                        "timestamp": time.time(),
                    })
        except Exception:
            pass
        time.sleep(5.0)


def start_alarm_watcher():
    t = threading.Thread(target=_alarm_watcher_loop, daemon=True)
    t.start()


def _is_self_focus(focused: str) -> bool:
    """Ignore focus switches to Plum Core / AI.html itself."""
    low = (focused or "").lower()
    if not low or low == "none":
        return True
    return ("plum core" in low) or ("ai.html" in low) or ("companion os" in low)


def _parse_ram_percent(system_str: str):
    """Extract RAM usage % from 'RAM 5.2Gi/7.1Gi | ...' or 'XX%'."""
    m = re.search(r"RAM\s+([\d.]+)([KMG]i?)/([\d.]+)([KMG]i?)", system_str or "", re.IGNORECASE)
    if m:
        mult = {"k": 1, "ki": 1, "m": 1024, "mi": 1024, "g": 1048576, "gi": 1048576}
        used = float(m.group(1)) * mult.get(m.group(2).lower(), 1)
        total = float(m.group(3)) * mult.get(m.group(4).lower(), 1)
        if total > 0:
            return (used / total) * 100.0
    m2 = re.search(r"RAM\s+(\d+(?:\.\d+)?)%", system_str or "", re.IGNORECASE)
    if m2:
        return float(m2.group(1))
    return None


def _parse_activity_output(raw: str) -> dict:
    parsed = {
        "focused": "none",
        "open_apps": "none",
        "recent_shell": "none",
        "system": "",
        "media": "none",
    }
    key_map = {
        "Focused": "focused",
        "Open Apps": "open_apps",
        "Recent Shell": "recent_shell",
        "System": "system",
        "Media": "media",
    }
    for line in raw.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        mapped = key_map.get(k.strip())
        if mapped:
            parsed[mapped] = v.strip()
    return parsed


def _make_presence_event(ev_type: str, reason: str, parsed: dict, now: float) -> dict:
    return {
        "type": ev_type,
        "reason": reason,
        "focused": parsed["focused"],
        "open_apps": parsed["open_apps"],
        "recent_shell": parsed["recent_shell"],
        "system": parsed["system"],
        "media": parsed["media"],
        "timestamp": now,
    }


def _presence_watcher_loop():
    global _presence_snapshot, _presence_pending_event
    global _presence_last_event_at, _presence_last_high_ram_at
    global _presence_settled_focus, _presence_candidate_focus, _presence_candidate_focus_since
    global _presence_last_shell, _presence_last_media
    global _presence_last_activity_at, _presence_idle_target

    while True:
        try:
            if os.path.isfile(ACTIVITY_MONITOR_SCRIPT):
                res = subprocess.run(
                    ["bash", ACTIVITY_MONITOR_SCRIPT],
                    capture_output=True,
                    text=True,
                    timeout=2.0,
                )
                if res.returncode == 0 and res.stdout:
                    parsed = _parse_activity_output(res.stdout)
                    now = time.time()
                    focused = parsed["focused"]
                    shell = parsed["recent_shell"]
                    media = parsed["media"]

                    with _presence_lock:
                        parsed["updated_at"] = now
                        _presence_snapshot = parsed

                        # Initialize baselines on first poll
                        if _presence_settled_focus is None:
                            _presence_settled_focus = focused
                            _presence_candidate_focus = focused
                            _presence_candidate_focus_since = now
                            _presence_last_shell = shell
                            _presence_last_media = media
                            _presence_last_activity_at = now
                        else:
                            activity_seen = False
                            emitted = None

                            # 1. Track focus dwell time (~12s) and ignore self-focus
                            if focused != _presence_candidate_focus:
                                _presence_candidate_focus = focused
                                _presence_candidate_focus_since = now
                                if not _is_self_focus(focused):
                                    activity_seen = True

                            # 2. Check shell_command change
                            if shell != _presence_last_shell:
                                _presence_last_shell = shell
                                if shell and shell.lower() != "none":
                                    activity_seen = True
                                    if (now - _presence_last_event_at) >= 30.0:
                                        emitted = _make_presence_event(
                                            "shell_command",
                                            f"Ran shell command: {shell}",
                                            parsed,
                                            now,
                                        )

                            # 3. Check media_change (ignore self-media & suppress during TTS + 5s cooldown)
                            if emitted is None and media != _presence_last_media:
                                _presence_last_media = media
                                if (
                                    not _is_self_media(media)
                                    and not _is_tts_suppressed(now)
                                ):
                                    activity_seen = True
                                    if (now - _presence_last_event_at) >= 30.0:
                                        emitted = _make_presence_event(
                                            "media_change",
                                            f"Media playing: {media}",
                                            parsed,
                                            now,
                                        )

                            # 4. Check settled app_focus (>= 12s dwell, not Plum Core / AI.html)
                            if (
                                emitted is None
                                and focused != _presence_settled_focus
                                and (now - _presence_candidate_focus_since) >= 12.0
                            ):
                                _presence_settled_focus = focused
                                if not _is_self_focus(focused):
                                    activity_seen = True
                                    if (now - _presence_last_event_at) >= 30.0:
                                        emitted = _make_presence_event(
                                            "app_focus",
                                            f"Focused on {focused}",
                                            parsed,
                                            now,
                                        )

                            # 5. Check high_ram (>= 85%, 10-minute per-alert cooldown)
                            if emitted is None:
                                ram_pct = _parse_ram_percent(parsed["system"])
                                if ram_pct is not None and ram_pct >= 85.0:
                                    if (now - _presence_last_high_ram_at) >= 600.0:
                                        _presence_last_high_ram_at = now
                                        emitted = _make_presence_event(
                                            "high_ram",
                                            f"High RAM usage ({ram_pct:.0f}%)",
                                            parsed,
                                            now,
                                        )

                            # 6. Update quiet timer or fire randomized idle_checkin (60-1200s)
                            if activity_seen or emitted is not None:
                                _presence_last_activity_at = now
                                if emitted is not None:
                                    _presence_idle_target = random.randint(60, 1200)
                            else:
                                quiet_secs = now - _presence_last_activity_at
                                if quiet_secs >= _presence_idle_target:
                                    mins = max(1, int(round(quiet_secs / 60.0)))
                                    emitted = _make_presence_event(
                                        "idle_checkin",
                                        f"Quiet desktop for {mins} minute{'s' if mins != 1 else ''}",
                                        parsed,
                                        now,
                                    )
                                    _presence_last_activity_at = now
                                    _presence_idle_target = random.randint(60, 1200)

                            if emitted is not None:
                                _presence_last_event_at = now
                                _presence_pending_event = emitted
        except Exception:
            pass
        time.sleep(5.0)


def start_presence_watcher():
    t = threading.Thread(target=_presence_watcher_loop, daemon=True)
    t.start()


def get_presence_payload():
    global _presence_pending_event
    with _presence_lock:
        snapshot = dict(_presence_snapshot)
        event = _presence_pending_event
        _presence_pending_event = None
    with _alarms_lock:
        alerts = list(_alarm_pending_alerts)
        _alarm_pending_alerts.clear()
    return {
        "snapshot": snapshot,
        "change_event": event,
        "alarm_alerts": alerts,
    }

HOST = "127.0.0.1"
PORT = 8080

# STT / TTS Server (port 8000)
STT_PORT = 8000
STT_HEALTH_URL = f"http://127.0.0.1:{STT_PORT}/health"
stt_process = None

# llama-server router (port 8001) — dynamically serves any .gguf in models/
LLM_PORT = 8001
LLM_HEALTH_URL = f"http://127.0.0.1:{LLM_PORT}/health"
MODELS_DIR = os.path.join(DIR, "models")
llm_process = None


def list_local_models():
    """Return sorted list of .gguf filenames found directly in models/."""
    if not os.path.isdir(MODELS_DIR):
        return []
    return sorted(
        f for f in os.listdir(MODELS_DIR)
        if f.lower().endswith(".gguf") and os.path.isfile(os.path.join(MODELS_DIR, f))
    )


def is_port_listening(port, timeout=0.3):
    """Check if port is listening."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        res = s.connect_ex(("127.0.0.1", port))
        return res == 0
    finally:
        s.close()


# ==================== STT / TTS PROCESS MANAGEMENT ====================

def is_stt_healthy(timeout=1.0):
    """Check if stt_server /health endpoint responds."""
    try:
        req = urllib.request.Request(STT_HEALTH_URL, headers={"User-Agent": "AppHost"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def get_stt_status():
    global stt_process
    pid = None
    if stt_process and stt_process.poll() is None:
        pid = stt_process.pid
        running = True
    else:
        running = is_port_listening(STT_PORT)
    return {"running": running, "pid": pid, "port": STT_PORT}


def start_stt_server():
    global stt_process
    status = get_stt_status()
    if status["running"]:
        return {"running": True, "pid": status["pid"], "message": "Already running"}

    # Locate uvicorn binary
    venv_uvicorn = os.path.join(DIR, ".venv", "bin", "uvicorn")
    venv_python = os.path.join(DIR, ".venv", "bin", "python")

    if os.path.isfile(venv_uvicorn):
        cmd = [venv_uvicorn, "stt_server:app", "--host", "127.0.0.1", "--port", str(STT_PORT)]
    elif os.path.isfile(venv_python):
        cmd = [venv_python, "-m", "uvicorn", "stt_server:app", "--host", "127.0.0.1", "--port", str(STT_PORT)]
    else:
        cmd = [sys.executable, "-m", "uvicorn", "stt_server:app", "--host", "127.0.0.1", "--port", str(STT_PORT)]

    log_path = "/tmp/companion_stt.log"
    log_file = open(log_path, "a")

    try:
        stt_process = subprocess.Popen(
            cmd,
            cwd=DIR,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            preexec_fn=os.setsid if hasattr(os, "setsid") else None
        )
    except Exception as e:
        return {"running": False, "error": f"Failed to spawn server process: {str(e)}"}

    # Wait up to 12 seconds for /health to respond
    start_time = time.time()
    while time.time() - start_time < 12.0:
        if stt_process.poll() is not None:
            return {
                "running": False,
                "error": f"STT server exited with code {stt_process.returncode}. See {log_path}"
            }
        if is_stt_healthy(timeout=0.6):
            return {"running": True, "pid": stt_process.pid, "message": "Started successfully"}
        time.sleep(0.3)

    is_running = stt_process.poll() is None
    return {"running": is_running, "pid": stt_process.pid if is_running else None}


def stop_stt_server():
    global stt_process

    # 1. Stop managed child process if tracked
    if stt_process and stt_process.poll() is None:
        try:
            if hasattr(os, "killpg") and hasattr(os, "getpgid"):
                os.killpg(os.getpgid(stt_process.pid), signal.SIGTERM)
            else:
                stt_process.terminate()
            stt_process.wait(timeout=3.0)
        except (subprocess.TimeoutExpired, ProcessLookupError, PermissionError):
            try:
                if hasattr(os, "killpg") and hasattr(os, "getpgid"):
                    os.killpg(os.getpgid(stt_process.pid), signal.SIGKILL)
                else:
                    stt_process.kill()
            except Exception:
                pass
        stt_process = None

    # 2. Check if port is still listening by any leftover process
    if is_port_listening(STT_PORT):
        try:
            subprocess.run(["pkill", "-f", "stt_server:app"], check=False)
            subprocess.run(["fuser", "-k", f"{STT_PORT}/tcp"], check=False)
            time.sleep(0.5)
        except Exception:
            pass

    time.sleep(0.2)
    running = is_port_listening(STT_PORT)
    return {"running": running, "message": "Stopped" if not running else "Failed to stop"}


# ==================== LLAMA-SERVER ROUTER PROCESS MANAGEMENT ====================

def is_llm_healthy(timeout=0.8):
    """Check if llama-server /health endpoint responds with 200 OK (ready)."""
    try:
        req = urllib.request.Request(LLM_HEALTH_URL, headers={"User-Agent": "AppHost"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                body = resp.read().decode("utf-8")
                # llama-server returns {"status": "ok"} when ready, or {"status": "loading model"} when loading
                if '"ok"' in body or '"ready"' in body:
                    return True
                # If valid JSON without explicit ok, status 200 is treated as ready
                return True
            return False
    except urllib.error.HTTPError as e:
        # e.g. 503 while loading model
        return False
    except Exception:
        return False


def get_llm_status():
    global llm_process
    pid = None
    if llm_process and llm_process.poll() is None:
        pid = llm_process.pid
        running = True
    else:
        running = is_port_listening(LLM_PORT)

    ready = False
    if running:
        ready = is_llm_healthy(timeout=0.6)

    return {
        "running": running,
        "ready": ready,
        "pid": pid,
        "models_dir": MODELS_DIR,
        "models": list_local_models(),
        "port": LLM_PORT
    }


def start_llm_server():
    global llm_process
    status = get_llm_status()
    if status["running"] and status["ready"]:
        return {
            "running": True,
            "ready": True,
            "pid": status["pid"],
            "models": status["models"],
            "message": "Already running and ready"
        }

    # Locate llama-server binary: prioritize ./bin/llama-server, fallback to PATH
    bin_server = os.path.join(DIR, "bin", "llama-server")
    if os.path.isfile(bin_server) and os.access(bin_server, os.X_OK):
        server_bin = bin_server
    else:
        server_bin = shutil.which("llama-server")

    if not server_bin:
        return {
            "running": False,
            "ready": False,
            "error": "llama-server executable not found in ./bin/ or system PATH. Run ./install.sh."
        }

    models = list_local_models()
    if not models:
        return {
            "running": False,
            "ready": False,
            "error": f"No .gguf files found in {MODELS_DIR}. Add a model and retry."
        }

    # Router mode: --models-dir discovers all .gguf files; --models-max 1 keeps only
    # one model loaded in RAM at a time (swapped on demand when model= changes).
    physical_cores = (psutil.cpu_count(logical=False) if psutil else None) or max(1, (os.cpu_count() or 2) // 2)
    print(f"[*] Starting llama-server with --threads {physical_cores}")
    cmd = [
        server_bin,
        "--models-dir", MODELS_DIR,
        "--models-max", "1",
        "--host", "127.0.0.1",
        "--port", str(LLM_PORT),
        "-c", "2048",
        "-ngl", "0",
        "--threads", str(physical_cores),
        "--jinja"
    ]

    # Ensure LD_LIBRARY_PATH includes ./bin only if system libraries are not present
    env = os.environ.copy()
    bin_dir = os.path.join(DIR, "bin")
    if os.path.isdir(bin_dir) and not os.path.exists("/usr/lib/libllama.so.1"):
        current_ld = env.get("LD_LIBRARY_PATH", "")
        env["LD_LIBRARY_PATH"] = f"{bin_dir}:{current_ld}" if current_ld else bin_dir

    log_path = "/tmp/companion_llm.log"
    log_file = open(log_path, "a")

    try:
        llm_process = subprocess.Popen(
            cmd,
            cwd=DIR,
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            preexec_fn=os.setsid if hasattr(os, "setsid") else None
        )
    except Exception as e:
        return {"running": False, "ready": False, "error": f"Failed to spawn llama-server: {str(e)}"}

    # Wait up to 30 seconds to see if it becomes ready or exits
    start_time = time.time()
    ready = False
    while time.time() - start_time < 30.0:
        if llm_process.poll() is not None:
            return {
                "running": False,
                "ready": False,
                "error": f"llama-server exited with code {llm_process.returncode}. See {log_path}"
            }
        if is_llm_healthy(timeout=0.6):
            ready = True
            break
        time.sleep(0.4)

    is_running = llm_process.poll() is None
    return {
        "running": is_running,
        "ready": ready,
        "pid": llm_process.pid if is_running else None,
        "models": list_local_models(),
        "message": "Ready" if ready else "Loading model..."
    }


def stop_llm_server():
    global llm_process

    # 1. Stop managed child process if tracked
    if llm_process and llm_process.poll() is None:
        try:
            if hasattr(os, "killpg") and hasattr(os, "getpgid"):
                os.killpg(os.getpgid(llm_process.pid), signal.SIGTERM)
            else:
                llm_process.terminate()
            llm_process.wait(timeout=3.0)
        except (subprocess.TimeoutExpired, ProcessLookupError, PermissionError):
            try:
                if hasattr(os, "killpg") and hasattr(os, "getpgid"):
                    os.killpg(os.getpgid(llm_process.pid), signal.SIGKILL)
                else:
                    llm_process.kill()
            except Exception:
                pass
        llm_process = None

    # 2. Kill any leftover process on port 8001
    if is_port_listening(LLM_PORT):
        try:
            subprocess.run(["pkill", "-f", f"llama-server.*{LLM_PORT}"], check=False)
            subprocess.run(["fuser", "-k", f"{LLM_PORT}/tcp"], check=False)
            time.sleep(0.5)
        except Exception:
            pass

    time.sleep(0.2)
    running = is_port_listening(LLM_PORT)
    return {"running": running, "message": "Stopped" if not running else "Failed to stop"}


# ==================== SHUTDOWN HANDLERS ====================

def cleanup_on_exit():
    """Ensure background STT and LLM processes are cleanly stopped."""
    stop_stt_server()
    stop_llm_server()

atexit.register(cleanup_on_exit)

def signal_handler(sig, frame):
    cleanup_on_exit()
    sys.exit(0)

signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)


# ==================== HTTP REQUEST HANDLER ====================

qwen_proxy_process = None
_qwen_proxy_lock = threading.Lock()
_qwen_tab_hidden = False


def _is_qwen_port_open(bridge_url: str = "") -> bool:
    import socket
    host, port = "127.0.0.1", 1338
    try:
        parsed = urllib.parse.urlparse(bridge_url or "http://127.0.0.1:1338/v1/chat/completions")
        if parsed.hostname:
            host = parsed.hostname
        if parsed.port:
            port = parsed.port
    except Exception:
        pass
    try:
        with socket.create_connection((host, port), timeout=0.4):
            return True
    except Exception:
        return False


def _detect_qwen_proxy():
    """Locate qwen-web-proxy/qwen-proxy.py and its isolated .venv."""
    candidates = [
        os.path.join(DIR, "qwen-web-proxy"),
        os.path.abspath(os.path.join(DIR, "..", "qwen-web-proxy")),
        os.path.expanduser("~/qwen-web-proxy"),
        os.path.expanduser("~/Documents/qwen-web-proxy"),
    ]
    for base in candidates:
        script = os.path.join(base, "qwen-proxy.py")
        if os.path.isfile(script):
            venv_py = os.path.join(base, ".venv", "bin", "python")
            py_bin = venv_py if os.path.isfile(venv_py) else sys.executable
            return [py_bin, script], base
    return None, None


def get_qwen_proxy_status(bridge_url: str = ""):
    global qwen_proxy_process
    with _qwen_proxy_lock:
        running = qwen_proxy_process is not None and qwen_proxy_process.poll() is None
        pid = qwen_proxy_process.pid if running else None
    if not running and _is_qwen_port_open(bridge_url):
        running = True
    return {"running": running, "pid": pid, "tab_hidden": _qwen_tab_hidden}


def start_qwen_proxy(bridge_url: str = ""):
    global qwen_proxy_process
    if _is_qwen_port_open(bridge_url):
        return {"running": True, "pid": None, "message": "Qwen proxy already listening"}
    st = get_qwen_proxy_status(bridge_url)
    if st["running"]:
        return {"running": True, "pid": st["pid"], "message": "Already running"}
    cmd_list, bridge_cwd = _detect_qwen_proxy()
    if not cmd_list:
        msg = "qwen-web-proxy not installed locally yet — run ./install.sh or use fallback"
        print(f"[Qwen] {msg}")
        return {"running": False, "not_installed": True, "error": msg}
    log_file = open("/tmp/companion_qwen_proxy.log", "a")
    try:
        with _qwen_proxy_lock:
            qwen_proxy_process = subprocess.Popen(
                cmd_list,
                cwd=bridge_cwd,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                preexec_fn=os.setsid if hasattr(os, "setsid") else None,
            )
        time.sleep(0.6)
        if qwen_proxy_process.poll() is not None:
            return {"running": False, "error": f"Qwen proxy exited with code {qwen_proxy_process.returncode}. See /tmp/companion_qwen_proxy.log"}
        return {"running": True, "pid": qwen_proxy_process.pid}
    except Exception as exc:
        print(f"[Qwen] Proxy start failed: {exc}")
        return {"running": False, "error": str(exc)}


def stop_qwen_proxy():
    global qwen_proxy_process
    with _qwen_proxy_lock:
        proc = qwen_proxy_process
        qwen_proxy_process = None
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    return {"running": False}


def _forward_qwen_chat(body: dict):
    """Forward chat messages to Qwen Web Proxy (127.0.0.1:1338)."""
    bridge_url = (body.get("qwen_bridge_url") or "http://127.0.0.1:1338/v1/chat/completions").strip()
    payload = json.dumps({
        "model": body.get("model", "qwen-max"),
        "messages": body.get("messages", []),
        "temperature": body.get("temperature", 0.7),
        "max_tokens": body.get("max_tokens", 250),
    }).encode("utf-8")
    req = urllib.request.Request(bridge_url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            return json.loads(resp.read().decode("utf-8", errors="ignore")), 200
    except Exception as exc:
        print(f"[Qwen] Proxy request failed ({bridge_url}): {exc}")
        return {"error": f"Qwen proxy unavailable: {exc}"}, 502


def toggle_qwen_tab():
    """Hide or show the dedicated Brave window for https://chat.qwen.ai across Hyprland, i3, and KDE Plasma."""
    global _qwen_tab_hidden
    import shutil
    # 1. Hyprland
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
        try:
            clients = json.loads(subprocess.check_output(["hyprctl", "clients", "-j"], text=True, timeout=2))
            qwen_win = next((c for c in clients if "qwen" in (c.get("title") or "").lower()), None)
            if not qwen_win:
                brave = shutil.which("brave") or shutil.which("brave-browser") or "brave"
                subprocess.Popen([brave, "--new-window", "https://chat.qwen.ai"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                _qwen_tab_hidden = False
                return {"ok": True, "hidden": False, "compositor": "hyprland", "message": "Opened Qwen tab in Brave"}
            addr = qwen_win["address"]
            if not _qwen_tab_hidden:
                subprocess.run(["hyprctl", "dispatch", "movetoworkspacesilent", f"special:qwen,address:{addr}"], check=False)
                _qwen_tab_hidden = True
                return {"ok": True, "hidden": True, "compositor": "hyprland", "message": "Qwen tab hidden (special:qwen)"}
            else:
                subprocess.run(["hyprctl", "dispatch", "togglespecialworkspace", "qwen"], check=False)
                _qwen_tab_hidden = False
                return {"ok": True, "hidden": False, "compositor": "hyprland", "message": "Qwen tab shown"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # 2. i3
    if os.environ.get("I3SOCK") and shutil.which("i3-msg"):
        try:
            if not _qwen_tab_hidden:
                subprocess.run(["i3-msg", '[title="(?i)qwen"] move scratchpad'], check=False)
                _qwen_tab_hidden = True
                return {"ok": True, "hidden": True, "compositor": "i3", "message": "Qwen tab hidden (scratchpad)"}
            else:
                subprocess.run(["i3-msg", '[title="(?i)qwen"] scratchpad show'], check=False)
                _qwen_tab_hidden = False
                return {"ok": True, "hidden": False, "compositor": "i3", "message": "Qwen tab shown"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # 3. KDE Plasma / generic X11/Wayland
    if shutil.which("kdotool"):
        try:
            wids = subprocess.check_output(["kdotool", "search", "--name", "Qwen"], text=True, timeout=2).strip().splitlines()
            if not wids:
                brave = shutil.which("brave") or shutil.which("brave-browser") or "brave"
                subprocess.Popen([brave, "--new-window", "https://chat.qwen.ai"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                _qwen_tab_hidden = False
                return {"ok": True, "hidden": False, "compositor": "kde", "message": "Opened Qwen tab in Brave"}
            if not _qwen_tab_hidden:
                subprocess.run(["kdotool", "windowminimize", wids[0]], check=False)
                _qwen_tab_hidden = True
                return {"ok": True, "hidden": True, "compositor": "kde", "message": "Qwen tab minimized"}
            else:
                subprocess.run(["kdotool", "windowactivate", wids[0]], check=False)
                _qwen_tab_hidden = False
                return {"ok": True, "hidden": False, "compositor": "kde", "message": "Qwen tab shown"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # Fallback: open Qwen tab if nothing matched
    brave = shutil.which("brave") or shutil.which("brave-browser")
    if brave:
        subprocess.Popen([brave, "--new-window", "https://chat.qwen.ai"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"ok": True, "hidden": False, "compositor": "fallback", "message": "Opened Qwen tab in Brave"}
    return {"ok": False, "error": "No supported compositor tool (hyprctl/i3-msg/kdotool) or Brave found"}


# ==================== DEEPSEEK TAMPERMONKEY BRIDGE ====================
import random
import uuid

_ds_lock = threading.Lock()
_ds_queue = []          # list of {"id": str, "prompt": str}
_ds_results = {}        # id -> {"reply": str, "error": str|None}
_ds_events = {}         # id -> threading.Event
_ds_last_seen = 0.0
_ds_reset_pending = False
_ds_cooldown_until = 0.0


def ds_bridge_status():
    now = time.time()
    with _ds_lock:
        connected = (now - _ds_last_seen) < 15.0 if _ds_last_seen > 0 else False
        cd = max(0.0, round(_ds_cooldown_until - now, 1))
        return {
            "connected": connected,
            "queue_size": len(_ds_queue),
            "cooldown_remaining": cd,
            "last_seen": _ds_last_seen,
        }


def ds_bridge_ping():
    global _ds_last_seen
    with _ds_lock:
        _ds_last_seen = time.time()
    return {"ok": True, **ds_bridge_status()}


def ds_bridge_reset():
    global _ds_reset_pending
    with _ds_lock:
        _ds_reset_pending = True
    return {"ok": True, "reset_queued": True}


def ds_bridge_poll():
    global _ds_last_seen, _ds_reset_pending, _ds_cooldown_until
    now = time.time()
    with _ds_lock:
        _ds_last_seen = now
        if _ds_reset_pending:
            _ds_reset_pending = False
            return {"reset": True, "task": None}
        if _ds_queue and now >= _ds_cooldown_until:
            task = _ds_queue.pop(0)
            _ds_cooldown_until = now + random.uniform(4.0, 8.0)
            return {"reset": False, "task": task}
    return {"reset": False, "task": None}


def ds_bridge_result(body: dict):
    tid = body.get("id")
    if not tid:
        return {"ok": False, "error": "missing id"}
    with _ds_lock:
        _ds_results[tid] = {"reply": body.get("reply", ""), "error": body.get("error")}
        ev = _ds_events.get(tid)
    if ev:
        ev.set()
    return {"ok": True}


def ds_bridge_chat(body: dict):
    st = ds_bridge_status()
    if not st["connected"]:
        print("[DeepSeek Bridge] Disconnected — falling back to Qwen proxy.")
        return _forward_qwen_chat(body)
    msgs = body.get("messages") or []
    prompt = "\n".join(f"{m.get('role', 'user')}: {m.get('content', '')}" for m in msgs[-4:])
    tid = str(uuid.uuid4())
    ev = threading.Event()
    with _ds_lock:
        _ds_events[tid] = ev
        _ds_queue.append({"id": tid, "prompt": prompt})
    if not ev.wait(timeout=45.0):
        with _ds_lock:
            _ds_events.pop(tid, None)
        return {"error": "DeepSeek bridge timed out"}, 504
    with _ds_lock:
        res = _ds_results.pop(tid, {"reply": "", "error": "missing result"})
        _ds_events.pop(tid, None)
    if res.get("error"):
        return {"error": res["error"]}, 502
    return {"choices": [{"message": {"content": res.get("reply", "")}}]}, 200


class AppHostHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=DIR, **kwargs)

    def end_headers(self):
        # Enable CORS for local app calls and prevent stale cached AI.html
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(200)
        self.end_headers()

    def do_GET(self):
        path = self.path.split("?")[0]

        # STT Server status
        if path == "/api/server/status":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            data = get_stt_status()
            self.wfile.write(json.dumps(data).encode("utf-8"))
            return

        # LLM Server status
        if path == "/api/llm/status":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            data = get_llm_status()
            self.wfile.write(json.dumps(data).encode("utf-8"))
            return

        # List available .gguf models in models/
        if path == "/api/local-models":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            llm_st = get_llm_status()
            data = {
                "models": list_local_models(),
                "models_dir": MODELS_DIR,
                "server_running": llm_st["running"],
                "server_ready": llm_st["ready"],
            }
            self.wfile.write(json.dumps(data).encode("utf-8"))
            return

        # Desktop presence snapshot + consume queued change event
        if path == "/api/presence":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            data = get_presence_payload()
            self.wfile.write(json.dumps(data).encode("utf-8"))
            return

        # Live local date/time & schedule context
        if path == "/api/time_context":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            data = get_time_and_schedule_context()
            self.wfile.write(json.dumps(data).encode("utf-8"))
            return

        if path == "/api/qwen/status":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(get_qwen_proxy_status()).encode("utf-8"))
            return

        if path == "/api/bridge/deepseek/status":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(ds_bridge_status()).encode("utf-8"))
            return

        # Redirect root to /AI.html
        if path == "/" or path == "":
            self.send_response(302)
            self.send_header("Location", "/AI.html")
            self.end_headers()
            return

        super().do_GET()

    def do_POST(self):
        path = self.path.split("?")[0]

        # STT Server controls
        if path == "/api/server/start":
            data = start_stt_server()
            self.send_response(200 if data.get("running") else 500)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode("utf-8"))
            return

        if path == "/api/server/stop":
            data = stop_stt_server()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode("utf-8"))
            return

        # LLM Server controls
        if path == "/api/llm/start":
            data = start_llm_server()
            self.send_response(200 if data.get("running") else 500)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode("utf-8"))
            return

        if path == "/api/llm/stop":
            data = stop_llm_server()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode("utf-8"))
            return

        # Web search endpoint (POST {query, mode?})
        if path == "/api/search":
            length = int(self.headers.get("Content-Length", 0))
            body = {}
            if length:
                try:
                    body = json.loads(self.rfile.read(length).decode("utf-8"))
                except Exception:
                    pass
            query = (body.get("query") or "").strip()
            forced_mode = body.get("mode")  # "news", "text", "auto", or None
            deepseek_enabled = body.get("deepseek_enabled", True)
            chat_mode = (body.get("chat_mode") or "local").lower()
            watch_mode = (body.get("watch_mode") or "local").lower()
            vision_mode = (body.get("vision_mode") or "api").lower()

            if not deepseek_enabled:
                result = {"triggered": False, "search_type": None,
                          "results": [], "context_block": "", "source": "disabled"}
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(result).encode("utf-8"))
                return

            if not query:
                result = {"triggered": False, "search_type": None,
                          "results": [], "context_block": "", "error": "empty query"}
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(result).encode("utf-8"))
                return

            if forced_mode in ("news", "text"):
                search_type, clean_query, trigger_reason = forced_mode, query, "forced"
            elif forced_mode == "off":
                result = {"triggered": False, "search_type": None,
                          "results": [], "context_block": ""}
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(result).encode("utf-8"))
                return
            else:
                search_type, clean_query, trigger_reason = should_search_with_reason(query)

            if not search_type:
                result = {"triggered": False, "search_type": None,
                          "results": [], "context_block": ""}
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(result).encode("utf-8"))
                return

            results, error_msg = run_search(clean_query, search_type, trigger_reason=trigger_reason)
            context_block = format_search_context(results, search_type)
            sources_used = sorted({r.get("source", "web") for r in results}) if results else []
            result = {
                "triggered": True,
                "search_type": search_type,
                "chat_mode": chat_mode,
                "watch_mode": watch_mode,
                "vision_mode": vision_mode,
                "query": clean_query,
                "results": results,
                "context_block": context_block,
                "source": ",".join(sources_used) if sources_used else "none",
                "error": error_msg,
            }
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(result).encode("utf-8"))
            return

        # Parse & strip [ACTION:...] tags from Luna's reply
        if path == "/api/actions/process":
            length = int(self.headers.get("Content-Length", 0))
            body = {}
            if length:
                try:
                    body = json.loads(self.rfile.read(length).decode("utf-8"))
                except Exception:
                    pass
            res = process_reply_actions(body.get("text", ""))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(res).encode("utf-8"))
            return

        # Track TTS playback state to suppress media_change feedback loop
        if path == "/api/tts/state":
            length = int(self.headers.get("Content-Length", 0))
            body = {}
            if length:
                try:
                    body = json.loads(self.rfile.read(length).decode("utf-8"))
                except Exception:
                    pass
            set_tts_state(bool(body.get("playing", False)))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": True}).encode("utf-8"))
            return

        if path == "/api/chat/qwen":
            length = int(self.headers.get("Content-Length", 0))
            body = {}
            if length:
                try:
                    body = json.loads(self.rfile.read(length).decode("utf-8"))
                except Exception:
                    pass
            res, code = _forward_qwen_chat(body)
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(res).encode("utf-8"))
            return

        if path == "/api/qwen/start":
            length = int(self.headers.get("Content-Length", 0))
            body = {}
            if length:
                try:
                    body = json.loads(self.rfile.read(length).decode("utf-8"))
                except Exception:
                    pass
            res = start_qwen_proxy(body.get("bridge_url", ""))
            self.send_response(200 if res.get("running") else 500)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(res).encode("utf-8"))
            return

        if path == "/api/qwen/stop":
            res = stop_qwen_proxy()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(res).encode("utf-8"))
            return

        if path == "/api/qwen/tab/toggle":
            res = toggle_qwen_tab()
            self.send_response(200 if res.get("ok") else 500)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(res).encode("utf-8"))
            return

        if path.startswith("/api/bridge/deepseek/"):
            length = int(self.headers.get("Content-Length", 0))
            body = {}
            if length:
                try:
                    body = json.loads(self.rfile.read(length).decode("utf-8"))
                except Exception:
                    pass
            action = path.rsplit("/", 1)[-1]
            code = 200
            if action == "poll":
                res = ds_bridge_poll()
            elif action == "result":
                res = ds_bridge_result(body)
            elif action == "reset":
                res = ds_bridge_reset()
            elif action == "ping":
                res = ds_bridge_ping()
            elif action == "chat":
                res, code = ds_bridge_chat(body)
            else:
                res, code = {"error": "unknown bridge action"}, 404
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(res).encode("utf-8"))
            return

        self.send_response(404)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"error": "Endpoint not found"}).encode("utf-8"))


def run():
    start_presence_watcher()
    start_alarm_watcher()
    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer((HOST, PORT), AppHostHandler)
    print(f"[*] Companion App Host running at http://{HOST}:{PORT}/")
    print(f"[*] Serving AI.html from: {DIR}")
    print(f"[*] Voice server controls: /api/server/{{start,stop,status}}")
    print(f"[*] LLM router controls: /api/llm/{{start,stop,status}}")
    print(f"[*] Model list: /api/local-models  (models/ dir: {MODELS_DIR})")
    print("[*] Web search: /api/search  (Google News RSS + Wikipedia + DDG Instant)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        cleanup_on_exit()
        server.server_close()


if __name__ == "__main__":
    run()
