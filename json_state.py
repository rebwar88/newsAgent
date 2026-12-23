"""Encrypted JSON checkpoint on a dedicated Git ref, no database required.

Remote ref updates are compare-and-swap. The ref contains only ciphertext and
the previous encrypted snapshot; no state is placed on the code branch.
The intentionally rolling state ref is the only ref this module may update.
"""
import gzip
import hashlib
import io
import json
import os
import re
import subprocess
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

STATE_REF = "refs/heads/newsagent-json-state-v1"
STATE_BRANCH = "newsagent-json-state-v1"
LEASE_SECONDS = 900
MAX_PLAINTEXT = 24 * 1024 * 1024
MAX_CIPHERTEXT = 32 * 1024 * 1024
SCHEMA = 1
HEX = re.compile(r"^[a-f0-9]{40,64}$")


class CheckpointError(RuntimeError):
    pass


class LeaseBusy(CheckpointError):
    pass


def utcnow():
    return datetime.now(timezone.utc)


def encode(value):
    result = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(result) > MAX_PLAINTEXT:
        raise CheckpointError("JSON checkpoint exceeds configured safety limit")
    return result


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def seal(fernet, raw):
    return fernet.encrypt(gzip.compress(raw, compresslevel=3, mtime=0))


def unseal(fernet, ciphertext):
    if len(ciphertext) > MAX_CIPHERTEXT:
        raise CheckpointError("Encrypted checkpoint exceeds safety limit")
    try:
        compressed = fernet.decrypt(ciphertext)
        with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
            raw = stream.read(MAX_PLAINTEXT + 1)
        if len(raw) > MAX_PLAINTEXT:
            raise CheckpointError("Expanded checkpoint exceeds safety limit")
        return raw
    except (InvalidToken, OSError, EOFError) as exc:
        raise CheckpointError("Cannot authenticate or decode encrypted checkpoint") from None


def validate_state(state, seen):
    if not isinstance(state, dict):
        raise CheckpointError("Invalid JSON state")
    if not isinstance(seen, list) or not all(isinstance(x, str) and x for x in seen):
        raise CheckpointError("Invalid seen-ID list")
    if not isinstance(state.get("pending_items", []), list):
        raise CheckpointError("Invalid preparation queue")
    if not isinstance(state.get("distribution_outbox", {}), dict):
        raise CheckpointError("Invalid distribution queue")


LEGACY_GOVERNMENT_QUEUES = ("pending_items", "dashboard_sync_pending", "aggregator_sync_pending")


def decrypt_legacy_government_row(row, queue_name, fernet):
    """Restore one government_bridge envelope without changing its queue or identity."""
    if not isinstance(row, dict) or "government_sealed" not in row:
        return row
    token = row.get("government_sealed")
    if not isinstance(token, str) or not token:
        raise CheckpointError("Invalid sealed government queue envelope")
    try:
        raw = fernet.decrypt(token.encode("ascii"))
        envelope = json.loads(raw.decode("utf-8"))
    except (InvalidToken, ValueError, TypeError, UnicodeError):
        raise CheckpointError("Cannot authenticate legacy government queue item") from None
    item = envelope.get("item") if isinstance(envelope, dict) else None
    if (not isinstance(envelope, dict) or envelope.get("queue") != queue_name or
            not isinstance(item, dict) or item.get("id") != row.get("id") or
            item.get("government_inbox") is not True):
        raise CheckpointError("Legacy government queue envelope integrity mismatch")
    return item


def legacy_snapshot(root):
    try:
        state = json.loads((root / "publication_state.json").read_text(encoding="utf-8"))
        seen = json.loads((root / "seen_urls.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise CheckpointError("Legacy JSON files are missing or corrupt") from None
    validate_state(state, seen)

    # government_bridge protects public-branch queue rows with a separate
    # Fernet key. During migration, decrypt only those authenticated envelopes
    # in memory, verify their queue + item ID, then place the original item in
    # the encrypted private checkpoint. Never print or rewrite the legacy files.
    sealed_present = any(
        isinstance(row, dict) and "government_sealed" in row
        for name in LEGACY_GOVERNMENT_QUEUES
        for row in state.get(name, [])
    )
    if sealed_present:
        government_key = os.getenv("GOVERNMENT_STATE_KEY", "")
        if not government_key:
            raise CheckpointError("GOVERNMENT_STATE_KEY required for sealed legacy government items")
        try:
            government_fernet = Fernet(government_key.encode("ascii"))
        except (ValueError, TypeError, UnicodeError):
            raise CheckpointError("Invalid GOVERNMENT_STATE_KEY") from None
        for name in LEGACY_GOVERNMENT_QUEUES:
            rows = state.get(name, [])
            if not isinstance(rows, list):
                raise CheckpointError("Invalid legacy government queue")
            state[name] = [decrypt_legacy_government_row(row, name, government_fernet) for row in rows]

    validate_state(state, seen)
    if state.get("aggregator_sync_pending") or state.get("dashboard_sync_pending"):
        raise CheckpointError("Reconcile legacy destination outboxes before migration")
    for item in state.get("pending_items", []):
        if not isinstance(item, dict):
            raise CheckpointError("Invalid legacy pending article")
        if item.get("government_sealed"):
            raise CheckpointError("Unrecognized sealed government item; refusing migration")
        if item.get("telegram_delivery") or item.get("telegram_media_sent") or (item.get("progress") or {}).get("stage") in (
            "sending", "published", "delivery_failed", "sending_to_aggregator", "aggregator_queued"
        ):
            raise CheckpointError("Reconcile legacy in-flight deliveries before migration")
    return state, seen


class GitJsonState:
    def __init__(self, key, bootstrap=False, root=None, remote="origin", now=utcnow, read_only=False):
        try:
            self.fernet = Fernet(key.encode("ascii") if isinstance(key, str) else key)
        except (ValueError, TypeError, UnicodeError):
            raise CheckpointError("Invalid or missing NEWSAGENT_JSON_KEY") from None
        self.root = Path(root or ".").resolve()
        self.remote = remote
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", remote) or remote.startswith("-"):
            raise CheckpointError("Invalid Git remote name")
        self.now = now
        self.owner = uuid.uuid4().hex
        self.head = None
        self.parts = {}
        self.generation = 0
        self.closed = False
        self.failed = False
        self.expires = None
        self.head = self.remote_head()
        if self.head:
            self.read_remote()
        else:
            if not bootstrap:
                raise CheckpointError("Encrypted state branch absent; explicit migration required")
            self.state, seen = legacy_snapshot(self.root)
            self.seen = set(seen)
        if read_only:
            self.closed = True
            return
        # Claim before reading/sending remote news. A separate worker cannot
        # acquire until our lease expires or is explicitly released.
        self.durable_checkpoint(acquire=True)
        print("Encrypted JSON checkpoint ready.")

    def git(self, args, raw=None, timeout=35):
        env = os.environ.copy()
        env.update(GIT_AUTHOR_NAME="newsagent-state", GIT_AUTHOR_EMAIL="newsagent-state@users.noreply.github.com",
                   GIT_COMMITTER_NAME="newsagent-state", GIT_COMMITTER_EMAIL="newsagent-state@users.noreply.github.com",
                   GIT_TERMINAL_PROMPT="0")
        try:
            result = subprocess.run(["git", "-C", str(self.root), *args], input=raw, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, timeout=timeout, env=env, check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise CheckpointError("Git checkpoint transport unavailable") from None
        if result.returncode:
            # Git errors may contain credential-bearing remote URLs.
            raise CheckpointError("Git checkpoint operation rejected")
        return result.stdout

    def remote_head(self):
        result = self.git(["ls-remote", "--heads", self.remote, STATE_REF]).decode("ascii", "strict").strip()
        if not result:
            return None
        rows = result.splitlines()
        if len(rows) != 1:
            raise CheckpointError("Unexpected remote state reference")
        fields = rows[0].split()
        if len(fields) != 2 or not HEX.fullmatch(fields[0]) or fields[1] != STATE_REF:
            raise CheckpointError("Unexpected remote state reference")
        return fields[0]

    def read_remote(self):
        self.git(["fetch", "--no-tags", "--depth=1", self.remote, STATE_REF])
        actual = self.git(["rev-parse", "FETCH_HEAD"]).decode("ascii").strip()
        if actual != self.head:
            raise CheckpointError("State changed during fetch; retry a fresh run")
        objects = {}
        for name in ("control", "state", "seen"):
            path = name + ".enc"
            ciphertext = self.git(["show", self.head + ":" + path])
            raw = unseal(self.fernet, ciphertext)
            blob = self.git(["rev-parse", self.head + ":" + path]).decode("ascii").strip()
            objects[name] = (digest(raw), blob, raw)
        try:
            control = json.loads(objects["control"][2])
            if not isinstance(control, dict) or control.get("schema") != SCHEMA:
                raise CheckpointError("Unsupported encrypted checkpoint schema")
            if control.get("state_hash") != objects["state"][0] or control.get("seen_hash") != objects["seen"][0]:
                raise CheckpointError("Checkpoint manifest integrity mismatch")
            lease = control.get("lease")
            if lease:
                expiry = datetime.fromisoformat(lease["until"])
                if expiry.tzinfo is None:
                    raise CheckpointError("Invalid checkpoint lease")
                if expiry > self.now():
                    raise LeaseBusy("Another worker holds the encrypted JSON lease")
            self.generation = int(control["generation"])
            if self.generation < 1:
                raise CheckpointError("Invalid checkpoint generation")
            self.state = json.loads(objects["state"][2])
            seen = json.loads(objects["seen"][2])
            validate_state(self.state, seen)
            self.seen = set(seen)
            self.parts = {name: (row[0], row[1]) for name, row in objects.items()}
        except (KeyError, TypeError, ValueError, OverflowError):
            raise CheckpointError("Invalid encrypted checkpoint structure") from None

    def checkpoint(self):
        """Stage in-memory changes. No remote side effects may rely on this alone."""
        if self.closed or self.failed:
            raise CheckpointError("JSON checkpoint is closed or unsafe")

    def durable_checkpoint(self, acquire=False, release=False):
        """Atomically publish encrypted state; only a confirmed CAS permits sending."""
        self.checkpoint()
        now = self.now()
        if not acquire and (self.expires is None or self.expires <= now):
            self.failed = True
            raise CheckpointError("State lease expired; refusing further delivery")
        try:
            state_raw, seen_raw = encode(self.state), encode(sorted(self.seen))
            state_hash, seen_hash = digest(state_raw), digest(seen_raw)
            next_expiry = now + timedelta(seconds=LEASE_SECONDS)
            control_raw = encode({"schema": SCHEMA, "generation": self.generation + 1,
                                  "state_hash": state_hash, "seen_hash": seen_hash,
                                  "lease": None if release else {"owner": self.owner, "until": next_expiry.isoformat()}})
            new_parts = {}
            for name, raw in (("control", control_raw), ("state", state_raw), ("seen", seen_raw)):
                hashed = digest(raw)
                previous = self.parts.get(name)
                if previous and previous[0] == hashed:
                    new_parts[name] = previous
                else:
                    blob = self.git(["hash-object", "-w", "--stdin"], seal(self.fernet, raw)).decode("ascii").strip()
                    if not HEX.fullmatch(blob):
                        raise CheckpointError("Invalid Git object ID")
                    new_parts[name] = (hashed, blob)
            entries = []
            for name, (_, blob) in new_parts.items():
                entries.append("100644 blob " + blob + "\t" + name + ".enc\n")
            # Preserve one prior encrypted generation for forensic recovery only.
            # Never restore it automatically: it may predate a confirmed send.
            for name, (_, blob) in self.parts.items():
                entries.append("100644 blob " + blob + "\tprevious-" + name + ".enc\n")
            tree = self.git(["mktree"], "".join(entries).encode("ascii")).decode("ascii").strip()
            if not HEX.fullmatch(tree):
                raise CheckpointError("Invalid Git tree ID")
            # Dedicated rolling ref avoids an ever-growing reachable history of
            # encrypted snapshots. No parent, no main-branch rewrite.
            commit = self.git(["commit-tree", tree, "-m", "Encrypted NewsAgent checkpoint"]).decode("ascii").strip()
            if not HEX.fullmatch(commit):
                raise CheckpointError("Invalid Git checkpoint ID")
            if self.remote_head() != self.head:
                raise CheckpointError("State lease changed; refusing overwrite")
            lease = "--force-with-lease=" + STATE_REF + ":" + (self.head or "")
            try:
                self.git(["push", lease, self.remote, commit + ":" + STATE_REF], timeout=45)
            except CheckpointError:
                # The push may have succeeded before the transport disconnected.
                if self.remote_head() != commit:
                    raise
            if self.remote_head() != commit:
                raise CheckpointError("Remote checkpoint could not be confirmed")
            self.parts, self.head = new_parts, commit
            self.generation += 1
            self.expires = None if release else next_expiry
            if release:
                self.closed = True
        except BaseException:
            self.failed = True
            raise

    def release(self):
        self.durable_checkpoint(release=True)

    def close(self):
        # Never publish an in-memory rollback after a failed checkpoint.
        self.closed = True
