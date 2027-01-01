#!/usr/bin/env python3
"""Signal -> Omarchy bridge (Phase 2: groups, contacts, sync, echo-dedup).

Subscribes to the signal-cli daemon SSE stream (http://127.0.0.1:8080/api/v1/events)
and maintains:

  ~/.config/omarchy/signal/state.json   - conversation state, read by the QML panel
                                          (atomic writes, only when dirty)
  ~/.config/omarchy/signal/outbox.jsonl - drained: messages sent via the
                                          omarchy-signal CLI, merged into state
  ~/.config/omarchy/signal/read.jsonl   - drained: "mark read" requests from the
                                          panel, zero the unread counter

Conversation keys ("chat_id"):
  DM      -> source/destination number, UUID if no number is present
  Gruppe  -> "group:<base64 internal groupId>"  (dataMessage.groupInfo.groupId)

Handles (patterns adopted from Hermes agent's gateway/platforms/signal.py,
live-verified against the 0.14.x daemon):
  * dataMessage (incoming), editMessage.dataMessage (edits)
  * syncMessage.sentMessage -> own outgoing messages incl. linked devices and
    group sends (groupInfo.groupId on the sentMessage); echo of our own CLI
    sends is deduplicated via the message timestamp.
  * contact names via listContacts (allRecipients) + group names via
    listGroups, refreshed periodically; passive learning from envelope
    sourceName. sourceNumber may be absent -> UUID fallback.

New incoming messages fire a desktop notification via omarchy-notification-send
whose click action summons the Signal bar panel.

Architecture:
  * SSE thread - blocks on the event stream, reconnects with backoff on drop.
  * main loop  - 2 s tick: health probe (/api/v1/check), drain outbox/read
                  queues, refresh contact/group maps, flush state.json when dirty.

Only the Python standard library is used.
"""

from __future__ import annotations

import copy
import fcntl
import http.client
import json
import logging
import os
import re
import signal
import subprocess
import threading
import time
from contextlib import contextmanager

# --------------------------------------------------------------------------- config

HOST = "127.0.0.1"
PORT = 8080
TICK_SECONDS = 2.0
HEALTH_INTERVAL_SECONDS = 30.0
MAPS_REFRESH_SECONDS = 900.0
MAX_CONVERSATIONS = 50
MAX_HISTORY = 50
SIGNAL_DIR = os.path.expanduser("~/.config/omarchy/signal")
STATE_FILE = os.path.join(SIGNAL_DIR, "state.json")
OUTBOX_FILE = os.path.join(SIGNAL_DIR, "outbox.jsonl")
READ_FILE = os.path.join(SIGNAL_DIR, "read.jsonl")
OWN_NUMBER = os.environ.get("SIGNAL_OWN_NUMBER", "")
OWN_NUMBER_PLACEHOLDER = "+49XXXXXXXXXX"

NOTIFICATION_EXEC = ["omarchy-shell", "shell", "summon", "omarchy.signal"]
NOTIFICATION_GLYPH = "\U000F074E"  # MDI "chat" glyph via Nerd Font

log = logging.getLogger("signal-bridge")

def validate_own_number() -> bool:
    if not isinstance(OWN_NUMBER, str) or not re.fullmatch(r"\+[1-9]\d{7,14}", OWN_NUMBER):
        log.warning(
            "SIGNAL_OWN_NUMBER must be a valid E.164 number — refusing to start. "
            "Set Environment=SIGNAL_OWN_NUMBER to your real number in "
            "signal-bridge.service."
        )
        return False
    return True

# --------------------------------------------------------------------------- state

state_lock = threading.RLock()
state: dict = {
    "ok": False,
    "updated": 0,
    "own_number": OWN_NUMBER,
    "conversations": {},  # keyed by chat_id (number / uuid / "group:<id>")
}
dirty = [0]  # generation counter, guarded by state_lock
stop_event = threading.Event()

# Daemon-derived lookup maps (no disk cache on purpose: daemon is source of truth).
contact_names: dict[str, str] = {}   # number or uuid -> display name
group_names: dict[str, str] = {}     # base64 internal groupId -> name
uuid_by_number: dict[str, str] = {}  # number -> uuid (preferred send target)


def set_dirty() -> None:
    with state_lock:
        dirty[0] += 1


def dirty_pending() -> bool:
    with state_lock:
        return dirty[0] != 0


def ensure_secure_storage() -> None:
    """Create private storage and tighten permissions on existing files."""
    os.makedirs(SIGNAL_DIR, mode=0o700, exist_ok=True)
    os.chmod(SIGNAL_DIR, 0o700)
    for path in (STATE_FILE, OUTBOX_FILE, READ_FILE):
        try:
            os.chmod(path, 0o600)
        except FileNotFoundError:
            pass


@contextmanager
def locked_queue(path: str):
    """Hold the same exclusive lock used by the CLI while draining a queue."""
    ensure_secure_storage()
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "r+", encoding="utf-8") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        os.chmod(path, 0o600)
        f.seek(0)
        yield f


def _normalize_latest_message(conv: dict) -> None:
    history = conv.get("history") or []
    history.sort(key=lambda entry: entry.get("ts") or 0)
    conv["history"] = history[-MAX_HISTORY:]
    if not conv["history"]:
        return
    latest = conv["history"][-1]
    if latest.get("ts") is not None:
        conv["timestamp"] = latest["ts"]
    if latest.get("text"):
        conv["preview"] = latest["text"]
    if "out" in latest:
        conv["direction"] = "out" if latest.get("out") else "in"


def _merge_conversation(target: dict, source: dict) -> None:
    for field in ("number", "uuid", "groupId"):
        if source.get(field) and not target.get(field):
            target[field] = source[field]
    target_unread = target.get("unread", 0)
    source_unread = source.get("unread", 0)
    target_incoming = {
        entry.get("ts")
        for entry in (target.get("history") or [])
        if isinstance(entry, dict) and not entry.get("out")
    }
    source_incoming = {
        entry.get("ts")
        for entry in (source.get("history") or [])
        if isinstance(entry, dict) and not entry.get("out")
    }
    history = []
    seen_timestamps = set()
    for entry in (target.get("history") or []) + (source.get("history") or []):
        if not isinstance(entry, dict):
            continue
        ts = entry.get("ts")
        if ts in seen_timestamps:
            continue
        seen_timestamps.add(ts)
        history.append(entry)
    history.sort(key=lambda entry: entry.get("ts") or 0)
    target["history"] = history[-MAX_HISTORY:]
    if target_incoming == source_incoming:
        # Identical incoming histories are duplicate copies, not new messages.
        target["unread"] = max(target_unread, source_unread)
    else:
        # Only overlapping incoming messages can be duplicate unread entries.
        duplicate_incoming = len(target_incoming & source_incoming)
        target["unread"] = target_unread + source_unread - min(
            duplicate_incoming, target_unread, source_unread
        )
    _normalize_latest_message(target)
    if source.get("title") and (
        not target.get("title") or target.get("title") == target.get("id")
    ):
        target["title"] = source["title"]


def _matching_conversations(fallback: str, number: str, uuid: str):
    mapped_uuid = uuid_by_number.get(number, "") if number else ""
    wanted = {fallback, number, uuid, mapped_uuid}
    wanted.discard("")
    matches = []
    for cid, conv in state["conversations"].items():
        if not isinstance(conv, dict):
            continue
        aliases = {
            str(cid),
            str(conv.get("id") or ""),
            str(conv.get("number") or ""),
            str(conv.get("uuid") or ""),
        }
        if wanted.intersection(aliases):
            matches.append((cid, conv))
    return matches, mapped_uuid


def _resolve_conversation(
    fallback: str, number: str = "", uuid: str = "", group_id: str = ""
):
    """Return the canonical key and merge records that share a number/UUID."""
    fallback = str(fallback or "")
    number = str(number or "")
    uuid = str(uuid or "")
    group_id = str(group_id or "")
    if group_id:
        canonical = f"group:{group_id}"
        matches = [
            (cid, conv)
            for cid, conv in state["conversations"].items()
            if isinstance(conv, dict)
            and (cid == canonical or conv.get("groupId") == group_id)
        ]
        mapped_uuid = ""
    else:
        matches, mapped_uuid = _matching_conversations(fallback, number, uuid)
        target_uuid = uuid or mapped_uuid or ""
        if (
            not target_uuid
            and fallback
            and not fallback.startswith("+")
            and not fallback.startswith("group:")
        ):
            target_uuid = fallback
        if not target_uuid:
            for _, conv in matches:
                if conv.get("uuid"):
                    target_uuid = str(conv["uuid"])
                    break
        if not target_uuid:
            for cid, _ in matches:
                if cid and not cid.startswith("+") and not cid.startswith("group:"):
                    target_uuid = cid
                    break
        canonical = target_uuid or number or fallback or "unknown"

    canonical_conv = state["conversations"].get(canonical)
    if canonical_conv is not None and all(
        conv is not canonical_conv for _, conv in matches
    ):
        matches.append((canonical, canonical_conv))
    if not matches:
        return canonical, None

    primary = canonical_conv if canonical_conv is not None else matches[0][1]
    for _, conv in matches:
        if conv is not primary:
            _merge_conversation(primary, conv)
    for cid, conv in matches:
        if state["conversations"].get(cid) is conv:
            del state["conversations"][cid]
    primary["id"] = canonical
    state["conversations"][canonical] = primary
    if group_id:
        primary["groupId"] = group_id
    else:
        if number:
            primary["number"] = number
        if target_uuid:
            primary["uuid"] = target_uuid
    if number:
        target_uuid = uuid or mapped_uuid or str(primary.get("uuid") or "")
        if target_uuid:
            uuid_by_number[number] = target_uuid
    set_dirty()
    return canonical, primary


def _find_conversation(chat_id: str):
    for cid, conv in state["conversations"].items():
        if not isinstance(conv, dict):
            continue
        aliases = {
            str(cid),
            str(conv.get("id") or ""),
            str(conv.get("number") or ""),
            str(conv.get("uuid") or ""),
        }
        if chat_id in aliases:
            return conv
    return None


# ------------------------------------------------------------------- state handling

def flush_state() -> None:
    """Persist a consistent snapshot and retain dirty state on concurrent writes."""
    ensure_secure_storage()
    while True:
        with state_lock:
            generation = dirty[0]
            convs = copy.deepcopy(
                sorted(
                    state["conversations"].values(),
                    key=lambda c: c.get("timestamp") or 0,
                    reverse=True,
                )[:MAX_CONVERSATIONS]
            )
            payload = {
                "ok": state["ok"],
                "updated": int(time.time()),
                "own_number": OWN_NUMBER,
                "conversations": convs,
            }
        tmp = STATE_FILE + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            os.chmod(tmp, 0o600)
            json.dump(payload, f, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, STATE_FILE)
        dir_fd = os.open(SIGNAL_DIR, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        with state_lock:
            if dirty[0] == generation:
                dirty[0] = 0
                return


def _normalize_conversations() -> None:
    for cid, conv in list(state["conversations"].items()):
        number = str(conv.get("number") or (cid if cid.startswith("+") else ""))
        uuid = str(
            conv.get("uuid")
            or (
                cid
                if cid and not cid.startswith("+") and not cid.startswith("group:")
                else ""
            )
        )
        group_id = str(conv.get("groupId") or (cid[6:] if cid.startswith("group:") else ""))
        _resolve_conversation(cid, number, uuid, group_id)
    for conv in state["conversations"].values():
        if conv.get("number") and conv.get("uuid"):
            uuid_by_number[str(conv["number"])] = str(conv["uuid"])


def load_state() -> None:
    """Restore conversations from an existing state.json so they survive restarts."""
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            payload = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError) as e:
        log.info("no previous state to load (%s)", e)
        return
    convs = payload.get("conversations")
    if not isinstance(convs, list):
        return
    restored = 0
    with state_lock:
        for conv in convs:
            if not isinstance(conv, dict):
                continue
            cid = str(conv.get("id") or conv.get("number") or "")
            if not cid:
                continue
            conv["id"] = cid
            conv.setdefault("kind", "dm")
            conv.setdefault("title", conv.get("name") or cid)
            conv.setdefault("history", [])
            conv.setdefault("unread", 0)
            state["conversations"][cid] = conv
            restored += 1
        _normalize_conversations()
        for conv in state["conversations"].values():
            _normalize_latest_message(conv)
    if restored:
        set_dirty()
        log.info("restored %d conversation(s) from previous state", restored)


def touch_conversation(
    chat_id: str,
    kind: str,
    title: str,
    text: str,
    ts_ms: int,
    outgoing: bool,
    *,
    sender: str = "",
    number: str = "",
    uuid: str = "",
    group_id: str = "",
    edit_ts: int | None = None,
) -> bool:
    """Update a conversation; returns True for a new incoming message.

    Duplicate timestamps are ignored for normal messages. An edit updates the
    entry identified by edit_ts instead of appending a new bubble.
    """
    with state_lock:
        chat_id, conv = _resolve_conversation(chat_id, number, uuid, group_id)
        if conv is None:
            conv = {
                "id": chat_id,
                "kind": kind,
                "title": title or chat_id,
                "preview": "",
                "timestamp": 0,
                "unread": 0,
                "direction": "in",
                "history": [],
            }
            if number:
                conv["number"] = number
            if uuid:
                conv["uuid"] = uuid
            if group_id:
                conv["groupId"] = group_id
            state["conversations"][chat_id] = conv

        # keep send-target fields fresh (uuid may be learned later)
        if number:
            conv["number"] = number
        if uuid:
            conv["uuid"] = uuid
        if group_id:
            conv["groupId"] = group_id
        raw_titles = {
            chat_id,
            number,
            uuid,
            str(conv.get("id") or ""),
            str(conv.get("number") or ""),
            str(conv.get("uuid") or ""),
        }
        raw_titles.discard("")
        current_title = conv.get("title") or ""
        if title and title != current_title:
            if not current_title or current_title in raw_titles or title not in raw_titles:
                conv["title"] = title

        history = conv.setdefault("history", [])
        history.sort(key=lambda entry: entry.get("ts") or 0)
        if edit_ts is not None:
            target = next((entry for entry in history if entry.get("ts") == edit_ts), None)
            if target is not None:
                target["text"] = text
                target["edited"] = True
                if sender:
                    target["sender"] = sender
                if history[-1] is target:
                    conv["preview"] = text[:300] or conv["preview"]
                    conv["timestamp"] = target["ts"]
                    conv["direction"] = "out" if target.get("out") else "in"
                set_dirty()
                return False
            # If the original is outside the retained history, keep the edit at
            # its target timestamp without counting it as a new incoming message.
            ts_ms = edit_ts

        # echo/duplicate guard: same timestamp already recorded -> no re-append
        if any(h.get("ts") == ts_ms for h in history):
            return False

        previous_ts = max(
            [conv.get("timestamp") or 0]
            + [entry.get("ts") or 0 for entry in history]
        )
        entry = {"ts": ts_ms, "text": text, "out": outgoing}
        if edit_ts is not None:
            entry["edited"] = True
        if sender:
            entry["sender"] = sender
        history.append(entry)
        history.sort(key=lambda entry: entry.get("ts") or 0)
        del history[:-MAX_HISTORY]
        if ts_ms >= previous_ts:
            conv["preview"] = text[:300] or conv["preview"]
            conv["timestamp"] = ts_ms
            conv["direction"] = "out" if outgoing else "in"
        notify_needed = not outgoing and edit_ts is None
        if not outgoing and edit_ts is None:
            conv["unread"] = conv.get("unread", 0) + 1
    set_dirty()
    return notify_needed


# ----------------------------------------------------------------------- helpers

def http_get(path: str, timeout: float = 10.0):
    conn = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
    try:
        conn.request("GET", path)
        return conn.getresponse()
    finally:
        conn.close()


def rpc(method: str, params: dict | None = None, timeout: float = 15.0):
    """Call the daemon JSON-RPC endpoint; returns the result or raises."""
    payload = json.dumps(
        {"jsonrpc": "2.0", "method": method, "params": params or {}, "id": 1}
    ).encode()
    conn = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
    try:
        conn.request("POST", "/api/v1/rpc", body=payload,
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        body = resp.read().decode()
    finally:
        conn.close()
    data = json.loads(body)
    if "error" in data:
        raise RuntimeError(f"{method}: {data['error']}")
    return data.get("result")


def health_ok() -> bool:
    try:
        resp = http_get("/api/v1/check", timeout=5.0)
        return resp.status == 200
    except (OSError, http.client.HTTPException):
        return False


def display_name_of(contact: dict) -> str:
    name = str(contact.get("name") or "")
    if not name:
        given = str(contact.get("givenName") or "")
        family = str(contact.get("familyName") or "")
        name = " ".join(p for p in (given, family) if p)
    return name


def refresh_maps() -> None:
    """Refresh contact + group name maps from the daemon (best effort)."""
    try:
        contacts = rpc("listContacts", {"allRecipients": True}) or []
        names, uuids = {}, {}
        for ct in contacts:
            name = display_name_of(ct)
            number = str(ct.get("number") or "")
            uuid = str(ct.get("uuid") or "")
            if number and uuid:
                uuids[number] = uuid
            if name and number:
                names[number] = name
            if name and uuid:
                names[uuid] = name
        with state_lock:
            contact_names.clear()
            contact_names.update(names)
            uuid_by_number.clear()
            uuid_by_number.update(uuids)
            _normalize_conversations()
        set_dirty()
    except Exception as exc:
        log.warning("listContacts refresh failed: %s", exc)
    try:
        groups = rpc("listGroups", {}) or []
        gnames = {}
        for gr in groups:
            variants = gr.get("internalApiInfo") or [gr]
            for v in variants:
                gid = str(v.get("groupId") or v.get("id") or "")
                gname = str(v.get("name") or "")
                if gid and gname:
                    gnames[gid] = gname
        with state_lock:
            group_names.update(gnames)
    except Exception as exc:
        log.warning("listGroups refresh failed: %s", exc)


def resolve_title(kind: str, raw_id: str, inline_name: str, group_id: str = "") -> str:
    """Best display title: inline > contacts/groups map > raw id."""
    if kind == "group":
        return inline_name or group_names.get(group_id, "") or "Gruppe"
    return inline_name or contact_names.get(raw_id, "") or raw_id


# ------------------------------------------------------------------- queue drains

def drain_outbox() -> None:
    """Merge messages the CLI sent directly via JSON-RPC into conversation state.
    New entry schema: {"id", "kind", "title", "text", "ts"}; legacy: {"number", ...}."""
    if not os.path.exists(OUTBOX_FILE):
        return
    with locked_queue(OUTBOX_FILE) as f:
        lines = f.readlines()
        if not lines:
            return
        processed = False
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
                chat_id = str(entry.get("id") or entry.get("number") or "")
                text = str(entry.get("text") or "")
                ts_ms = int(entry.get("ts") or time.time() * 1000)
                number = str(entry.get("number") or "")
                uuid = str(entry.get("uuid") or "")
            except (json.JSONDecodeError, ValueError, AttributeError):
                log.warning("outbox: dropping malformed line: %r", line[:120])
                continue
            if not chat_id:
                continue
            processed = True
            if not number and chat_id.startswith("+"):
                number = chat_id
            if (
                not uuid
                and chat_id
                and not chat_id.startswith("+")
                and not chat_id.startswith("group:")
            ):
                uuid = chat_id
            group_id = str(
                entry.get("groupId") or (chat_id[6:] if chat_id.startswith("group:") else "")
            )
            kind = str(entry.get("kind") or ("group" if group_id else "dm"))
            touch_conversation(
                chat_id, kind, str(entry.get("title") or ""), text, ts_ms,
                outgoing=True, number=number, uuid=uuid, group_id=group_id,
            )
        if processed:
            # Persist before removing queue entries. A crash afterwards leaves
            # the entries available for deduplicated retry.
            flush_state()
        # Only processed entries are removed. If processing or persistence raises,
        # the file remains intact and the next run can retry without losing appends.
        f.seek(0)
        f.truncate()
        f.flush()
        os.fsync(f.fileno())


def drain_reads() -> None:
    """Mark conversations read (requests filed by the panel). Key: 'id' (legacy 'number')."""
    if not os.path.exists(READ_FILE):
        return
    with locked_queue(READ_FILE) as f:
        lines = f.readlines()
        if not lines:
            return
        processed = False
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(entry, dict):
                continue
            chat_id = str(entry.get("id") or entry.get("number") or "")
            read_all = bool(entry.get("all")) or chat_id == "*"
            if read_all:
                processed = True
                with state_lock:
                    for conv in state["conversations"].values():
                        if conv.get("unread"):
                            conv["unread"] = 0
                            set_dirty()
                continue
            if not chat_id:
                continue
            processed = True
            with state_lock:
                conv = _find_conversation(chat_id)
                if conv and conv.get("unread"):
                    conv["unread"] = 0
                    set_dirty()
        if processed:
            flush_state()
        f.seek(0)
        f.truncate()
        f.flush()
        os.fsync(f.fileno())


def notify_incoming(title: str, body: str) -> None:
    try:
        subprocess.run(
            [
                "omarchy-notification-send",
                "--app-name", "Signal",
                "-g", NOTIFICATION_GLYPH,
                "-u", "normal",
                title,
                body[:200],
                "--exec", *NOTIFICATION_EXEC,
            ],
            timeout=10,
            capture_output=True,
        )
    except Exception:
        log.exception("notification failed")


# ------------------------------------------------------------------- SSE thread

def handle_sse_event(event: str, data: str) -> None:
    try:
        payload = json.loads(data)
    except json.JSONDecodeError:
        log.warning("unparsable SSE payload: %r", data[:200])
        return
    envelope = payload.get("envelope") or {}
    if not envelope:
        return

    data_message = envelope.get("dataMessage")
    outgoing = False
    edit_ts = None
    if not data_message:
        edit = envelope.get("editMessage") or {}
        data_message = edit.get("dataMessage")
        if data_message:
            try:
                edit_ts = int(edit.get("targetSentTimestamp") or 0) or None
            except (TypeError, ValueError):
                edit_ts = None
    if not data_message:
        sent = (envelope.get("syncMessage") or {}).get("sentMessage")
        if not sent:
            return  # typing / receipt / story / call etc.
        data_message = sent
        outgoing = True

    _process_data_message(envelope, data_message, outgoing, edit_ts=edit_ts)


def _process_data_message(
    envelope: dict, dm: dict, outgoing: bool, edit_ts: int | None = None
) -> None:
    group = dm.get("groupInfo") or dm.get("group") or {}
    group_id = str(group.get("groupId") or group.get("groupIdentifier") or "")

    if group_id:
        chat_id = f"group:{group_id}"
        kind = "group"
        number = ""
        uuid = ""
    elif outgoing:
        # sync sentMessage: destination identifies the DM target
        number = str(dm.get("destinationNumber") or "")
        uuid = uuid_of(envelope, dm, outgoing)
        chat_id, kind = number or uuid or "unknown", "dm"
    else:
        # remote envelope: sourceNumber can be absent -> UUID fallback
        number = str(envelope.get("sourceNumber") or "")
        uuid = str(envelope.get("sourceUuid") or envelope.get("source") or "")
        if not number and uuid and uuid.startswith("+"):
            number, uuid = uuid, ""
        uuid = uuid_of(envelope, dm, outgoing) or uuid
        chat_id, kind = number or uuid or "unknown", "dm"

    inline_name = str(envelope.get("sourceName") or group.get("groupName") or "")
    sender_name = str(envelope.get("sourceName") or "") or contact_names.get(
        envelope.get("sourceNumber") or "", ""
    ) or contact_names.get(envelope.get("sourceUuid") or "", "")

    if kind == "dm" and not inline_name:
        inline_name = (
            contact_names.get(number, "")
            or contact_names.get(uuid, "")
            or contact_names.get(chat_id, "")
        )

    # note-to-self (own number via receive) counts as outgoing
    if (
        OWN_NUMBER
        and OWN_NUMBER != OWN_NUMBER_PLACEHOLDER
        and not outgoing
        and number_of(envelope) == OWN_NUMBER
    ):
        outgoing = True

    text = str(dm.get("message") or "")
    if not text and dm.get("attachments"):
        text = "(Anhang)"
    if not text:
        # Reactions, key-exchange, view-once controls etc. carry a text-less
        # dataMessage — they'd pile empty bubbles into the history.
        return
    ts_ms = int(dm.get("timestamp") or envelope.get("timestamp") or time.time() * 1000)
    title = resolve_title(kind, chat_id, inline_name, group_id)

    notify_title = title
    if kind == "group" and not outgoing and sender_name:
        notify_title = f"{title} — {sender_name}"

    if touch_conversation(
        chat_id, kind, title, text, ts_ms, outgoing,
        sender=("Du" if outgoing else sender_name) if kind == "group" else "",
        number=number,
        uuid=uuid,
        group_id=group_id,
        edit_ts=edit_ts,
    ):
        notify_incoming(notify_title, text or "(Nachricht)")


def number_of(envelope: dict) -> str:
    return str(envelope.get("sourceNumber") or "")


def uuid_of(envelope: dict, dm: dict, outgoing: bool) -> str:
    if outgoing:
        uuid = str(dm.get("destinationUuid") or "")
        number = str(dm.get("destinationNumber") or "")
        return uuid or uuid_by_number.get(number, "")
    uuid = str(envelope.get("sourceUuid") or "")
    number = str(envelope.get("sourceNumber") or "")
    if not number and uuid.startswith("+"):
        return ""
    return uuid or uuid_by_number.get(number, "")


def sse_loop() -> None:
    backoff = 1.0
    while not stop_event.is_set():
        event_name = None
        data_lines: list[str] = []
        try:
            conn = http.client.HTTPConnection(HOST, PORT, timeout=None)
            conn.request("GET", "/api/v1/events")
            resp = conn.getresponse()
            if resp.status != 200:
                raise ConnectionError(f"SSE endpoint returned HTTP {resp.status}")
            log.info("SSE stream connected")
            backoff = 1.0
            while not stop_event.is_set():
                line = resp.fp.readline()
                if not line:
                    raise ConnectionError("SSE stream closed by server")
                text = line.decode("utf-8", "replace").rstrip("\r\n")
                if text == "":
                    if event_name is not None:
                        handle_sse_event(event_name, "\n".join(data_lines))
                    event_name, data_lines = None, []
                elif text.startswith("event:"):
                    event_name = text[6:].strip()
                elif text.startswith("data:"):
                    data_lines.append(text[5:].lstrip())
                # ':' keep-alive comments and unknown fields are ignored.
        except Exception as exc:
            if stop_event.is_set():
                break
            log.warning("SSE dropped (%s); reconnecting in %.0fs", exc, backoff)
            stop_event.wait(backoff)
            backoff = min(backoff * 2, 30.0)


# ----------------------------------------------------------------------- main

def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not validate_own_number():
        return 1
    ensure_secure_storage()

    def shutdown(signum, _frame):
        log.info("received SIG%s - shutting down", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    sse_thread = threading.Thread(target=sse_loop, name="sse", daemon=True)
    # Restore before events can mutate the same conversations.
    load_state()
    refresh_maps()
    sse_thread.start()

    last_health = -1.0
    last_maps = -1.0
    if not os.path.exists(STATE_FILE):
        flush_state()  # seed the file so the panel has something to read

    try:
        while not stop_event.is_set():
            stop_event.wait(TICK_SECONDS)
            now = time.time()
            if now - last_health >= HEALTH_INTERVAL_SECONDS:
                last_health = now
                ok = health_ok()
                if ok != state["ok"]:
                    log.info("health: %s", "up" if ok else "down")
                    state["ok"] = ok
                    set_dirty()
            if now - last_maps >= MAPS_REFRESH_SECONDS:
                last_maps = now
                refresh_maps()
                set_dirty()  # re-resolve titles lazily on next touch
            drain_outbox()
            drain_reads()
            if dirty_pending():
                flush_state()
    finally:
        sse_thread.join(timeout=5.0)
        if dirty_pending():
            flush_state()

    log.info("bye")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
