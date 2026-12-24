"""Report what the agents are really doing to the PNA live page.

Every signal is one fact that just happened: a source being read, a story
arriving, a check, a delivery or its failure. Reporting must never slow down or
stop the news: calls only append to memory, one background thread sends small
batches, and every error here is swallowed. Without the PNA address and token
all calls do nothing.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import os
import re
import threading
import time
from urllib.parse import urlparse
import uuid

import requests

INGEST_SUFFIX = "/agent/news"
SIGNAL_SUFFIX = "/agent/signals"
FLUSH_SECONDS = 2
BATCH = 200          # same limit as the PNA endpoint
MAX_BUFFER = 5000
MAX_BACKLOG = 300    # unsent signals kept for the next run
MAX_KNOWN = 3000
TIMEOUT = (3, 5)
FINISH_SECONDS = 8

_lock = threading.Lock()
_recorder = None
_agent = "unknown"


def signal_endpoint(url):
    """The signal address beside the news address, or None if it is not a safe PNA address."""
    try:
        parsed = urlparse((url or "").strip())
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.port not in (None, 443) or parsed.query or parsed.fragment):
            return None
    except ValueError:
        return None
    path = parsed.path.rstrip("/")
    if not path.endswith(INGEST_SUFFIX):
        return None
    return "https://" + parsed.netloc + path[:-len(INGEST_SUFFIX)] + SIGNAL_SUFFIX


def _token(value):
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "")).strip("_")[:100]


def _known_key(ident):
    return hashlib.sha256(str(ident).encode("utf-8")).hexdigest()[:10]


class Recorder:
    def __init__(self, lane, endpoint, token, state=None, post=requests.post):
        self.lane, self.endpoint, self.token, self.post = lane, endpoint, token, post
        self.run = uuid.uuid4().hex
        self.sequence = 0
        self.buffer = []
        self.stopped = threading.Event()
        self.disabled = False
        self.guard = threading.Lock()
        state = state if isinstance(state, dict) else {}
        backlog = state.pop("live_signal_backlog", None)
        if isinstance(backlog, list):
            self.buffer.extend(row for row in backlog if isinstance(row, dict))
        known = state.get("live_signal_known")
        # Insertion order is kept, so the oldest entries are forgotten first.
        self.known = dict.fromkeys(known if isinstance(known, list) else [])
        self.thread = threading.Thread(target=self._loop, name="live-signals", daemon=True)

    def add(self, kind, **fields):
        row = {"kind": kind, "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds")}
        row.update((key, value) for key, value in fields.items() if value not in (None, ""))
        with self.guard:
            self.sequence += 1
            row.update(uid=f"{self.run}:{self.sequence}", run=self.run, lane=self.lane)
            self.buffer.append(row)
            del self.buffer[:-MAX_BUFFER]

    def is_new(self, ident):
        """True once per story: rejected stories are read again in every round."""
        key = _known_key(ident)
        with self.guard:
            if key in self.known:
                return False
            self.known[key] = None
            return True

    def flush(self):
        """Send one batch. True when it was taken (or is unusable), False to try later."""
        with self.guard:
            rows = self.buffer[:BATCH]
        if not rows or self.disabled:
            return True
        try:
            response = self.post(self.endpoint, json={"signals": rows}, timeout=TIMEOUT, allow_redirects=False,
                                 headers={"Authorization": "Bearer " + self.token, "Accept": "application/json"})
            status = response.status_code
        except requests.RequestException:
            return False
        if status in (401, 403, 404, 405):
            self.disabled = True  # this address will not start working within the run
            print("LIVE_SIGNALS disabled http", status)
            return True
        if status == 429 or status >= 500:
            return False
        sent = {row.get("uid") for row in rows}
        with self.guard:
            self.buffer = [row for row in self.buffer if row.get("uid") not in sent]
        if not 200 <= status < 300:
            print("LIVE_SIGNALS batch refused http", status)
        return True

    def _loop(self):
        wait = FLUSH_SECONDS
        while not self.stopped.wait(wait):
            try:
                taken = self.flush()
            except Exception as exc:
                print("LIVE_SIGNALS error", type(exc).__name__)
                taken = False
            wait = FLUSH_SECONDS if taken else min(wait * 2, 30)

    def finish(self, state=None):
        self.stopped.set()
        if self.thread.is_alive():
            self.thread.join(sum(TIMEOUT) + 1)
        deadline = time.monotonic() + FINISH_SECONDS
        while self.buffer and not self.disabled and time.monotonic() < deadline:
            if not self.flush():
                break
        if isinstance(state, dict):
            state["live_signal_known"] = list(self.known)[-MAX_KNOWN:]
            if self.buffer and not self.disabled:
                state["live_signal_backlog"] = self.buffer[-MAX_BACKLOG:]


def _safe(function):
    def wrapped(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except Exception as exc:
            print("LIVE_SIGNALS error", type(exc).__name__)
            return None
    return wrapped


@_safe
def start(lane, state=None, agents=None):
    """Begin one round. `agents` is the registry whose names and routes the page shows."""
    global _recorder
    endpoint = signal_endpoint(os.getenv("PAYAM_AGGREGATOR_INGEST_URL"))
    token = os.getenv("PAYAM_AGGREGATOR_INGEST_TOKEN", "").strip()
    with _lock:
        if _recorder is not None or not endpoint or not token:
            return
        _recorder = Recorder(lane, endpoint, token, state)
        _recorder.thread.start()
    emit("run_started", agent=None, detail={"agents": [
        {"key": a["key"], "name": a["name"], "destinations": list(a["destinations"])}
        for a in (agents or {}).values() if a["enabled"]]} if agents else None)


@_safe
def finish(state=None, failed=False):
    global _recorder
    with _lock:
        recorder, _recorder = _recorder, None
    if recorder is None:
        return
    recorder.add("run_failed" if failed else "run_finished")
    recorder.finish(state)


def first_time(kind, ident):
    recorder = _recorder
    return recorder is not None and bool(ident) and recorder.is_new(kind + ":" + str(ident))


def set_agent(key):
    """The agent whose collectors run next (collection is sequential)."""
    global _agent
    _agent = key


@_safe
def emit(kind, item=None, agent="", source=None, dest=None, reason=None, count=None, title=None, detail=None):
    recorder = _recorder
    if recorder is None:
        return
    if isinstance(item, dict):
        title = title or item.get("title") or item.get("content")
        agent = agent or item.get("agent_key")
        item = item.get("id")
    recorder.add(kind, agent=agent or None, source=str(source)[:120] if source else None,
                 item=str(item)[:190] if item else None, dest=dest, reason=_token(reason), count=count,
                 title=" ".join(str(title).split())[:200] if title else None, detail=detail)


class Check:
    def __init__(self, source, agent):
        self.source, self.agent, self.error, self.new = source, agent, None, 0

    def fail(self, reason):
        self.error = reason or "failed"

    @_safe
    def received(self, rows, ident=None):
        """Report the stories this source gave us for the first time."""
        recorder = _recorder
        for row in rows or []:
            key = ident(row) if ident else row.get("id")
            if recorder is None or not key or not recorder.is_new(key):
                continue
            self.new += 1
            emit("received", key, agent=self.agent, source=self.source,
                 title=row.get("title") or row.get("content"))


@contextmanager
def checking(source, agent=None):
    """Report the real start and end of reading one source."""
    check = Check(source, agent or _agent)
    emit("check_started", agent=check.agent, source=source)
    try:
        yield check
    except BaseException as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        check.fail(f"http_{status}" if status else type(exc).__name__)
        raise
    finally:
        if check.error:
            emit("check_failed", agent=check.agent, source=source, reason=check.error, count=check.new)
        else:
            emit("check_finished", agent=check.agent, source=source, count=check.new)


class Batch:
    """Several sources read by one request: they start together and end together."""
    def __init__(self, names, agent):
        self.names, self.agent = names, agent
        self.counts = dict.fromkeys(names, 0)
        for name in names.values():
            emit("check_started", agent=agent, source=name)

    def received(self, key, item):
        if first_time("received", item.get("id")):
            self.counts[key] = self.counts.get(key, 0) + 1
            emit("received", item, agent=self.agent, source=self.names.get(key))

    def fail(self, reason):
        for name in self.names.values():
            emit("check_failed", agent=self.agent, source=name, reason=reason)

    def finish(self):
        for key, name in self.names.items():
            emit("check_finished", agent=self.agent, source=name, count=self.counts[key])
