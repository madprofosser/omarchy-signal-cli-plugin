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

import http.client
import json
import logging
import os
import signal
import subprocess
import threading
import time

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

NOTIFICATION_EXEC = ["omarchy-shell", "shell", "summon", "omarchy.signal"]
NOTIFICATION_GLYPH = "\U000F074E"  # MDI "chat" glyph via Nerd Font

log = logging.getLogger("signal-bridge")

if not OWN_NUMBER:
    log.warning(
        "SIGNAL_OWN_NUMBER is not set — own messages will be classified "
        "as incoming. Set Environment=SIGNAL_OWN_NUMBER=+49... in "
        "signal-bridge.service."
    )

# --------------------------------------------------------------------------- state

state_lock = threading.Lock()
state: dict = {
    "ok": False,
    "updated": 0,
    "own_number": OWN_NUMBER,
    "conversations": {},  # keyed by chat_id (number / uuid / "group:<id>")
}
dirty = [False]  # list so the nested functions can mutate without global
stop_event = threading.Event()

# Daemon-derived lookup maps (no disk cache on purpose: daemon is source of truth).
contact_names: dict[str, str] = {}   # number or uuid -> display name
group_names: dict[str, str] = {}     # base64 internal groupId -> name
uuid_by_number: dict[str, str] = {}  # number -> uuid (preferred send target)


def set_dirty() -> None:
    dirty[0] = True


# ------------------------------------------------------------------- state handling

def flush_state() -> None:
    """Atomically write state.json from the in-memory model."""
    with state_lock:
        convs = sorted(
            state["conversations"].values(),
            key=lambda c: c.get("timestamp") or 0,
            reverse=True,
        )[:MAX_CONVERSATIONS]
        payload = {
            "ok": state["ok"],
            "updated": int(time.time()),
            "own_number": OWN_NUMBER,
            "conversations": convs,
        }
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, STATE_FILE)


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
    if restored:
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
) -> bool:
    """Update one conversation; returns True when a *new* incoming message arrived
    (i.e. a notification should fire). Duplicate timestamps are ignored — this
    dedups CLI outbox merges against syncMessage echoes."""
    with state_lock:
        conv = state["conversations"].get(chat_id)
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
        if title and title != conv.get("title"):
            conv["title"] = title

        # echo/duplicate guard: same timestamp already recorded -> no re-append
        if any(h.get("ts") == ts_ms for h in conv.get("history", [])):
            return False

        conv["preview"] = text[:300] or conv["preview"]
        conv["timestamp"] = ts_ms
        conv["direction"] = "out" if outgoing else "in"
        entry = {"ts": ts_ms, "text": text, "out": outgoing}
        if sender:
            entry["sender"] = sender
        conv.setdefault("history", []).append(entry)
        del conv["history"][:-MAX_HISTORY]
        notify_needed = not outgoing
        if not outgoing:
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
            if not name:
                continue
            number = str(ct.get("number") or "")
            uuid = str(ct.get("uuid") or "")
            if number:
                names[number] = name
                if uuid:
                    uuids[number] = uuid
            if uuid:
                names[uuid] = name
        with state_lock:
            contact_names.clear()
            contact_names.update(names)
            uuid_by_number.clear()
            uuid_by_number.update(uuids)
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
    with open(OUTBOX_FILE, "r", encoding="utf-8") as f:
        lines = f.readlines()
    if not lines:
        return
    with open(OUTBOX_FILE, "w", encoding="utf-8"):
        pass
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
            chat_id = str(entry.get("id") or entry.get("number") or "")
            text = str(entry.get("text") or "")
            ts_ms = int(entry.get("ts") or time.time() * 1000)
        except (json.JSONDecodeError, ValueError, AttributeError):
            log.warning("outbox: dropping malformed line: %r", line[:120])
            continue
        if not chat_id:
            continue
        kind = str(entry.get("kind") or ("group" if chat_id.startswith("group:") else "dm"))
        group_id = chat_id[6:] if chat_id.startswith("group:") else ""
        touch_conversation(
            chat_id, kind, str(entry.get("title") or ""), text, ts_ms,
            outgoing=True, group_id=group_id,
            number="" if group_id else chat_id,
        )


def drain_reads() -> None:
    """Mark conversations read (requests filed by the panel). Key: 'id' (legacy 'number')."""
    if not os.path.exists(READ_FILE):
        return
    with open(READ_FILE, "r", encoding="utf-8") as f:
        lines = f.readlines()
    if not lines:
        return
    with open(READ_FILE, "w", encoding="utf-8"):
        pass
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
            with state_lock:
                for conv in state["conversations"].values():
                    if conv.get("unread"):
                        conv["unread"] = 0
                        set_dirty()
            continue
        if not chat_id:
            continue
        with state_lock:
            conv = state["conversations"].get(chat_id)
            if conv and conv.get("unread"):
                conv["unread"] = 0
                set_dirty()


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
    if not data_message:
        edit = envelope.get("editMessage") or {}
        data_message = edit.get("dataMessage")
    if not data_message:
        sent = (envelope.get("syncMessage") or {}).get("sentMessage")
        if not sent:
            return  # typing / receipt / story / call etc.
        data_message = sent
        outgoing = True

    _process_data_message(envelope, data_message, outgoing)


def _process_data_message(envelope: dict, dm: dict, outgoing: bool) -> None:
    group = dm.get("groupInfo") or dm.get("group") or {}
    group_id = str(group.get("groupId") or group.get("groupIdentifier") or "")

    if group_id:
        chat_id = f"group:{group_id}"
        kind = "group"
    elif outgoing:
        # sync sentMessage: destination identifies the DM target
        number = str(dm.get("destinationNumber") or "")
        uuid = str(dm.get("destinationUuid") or "")
        raw = number or uuid or "unknown"
        chat_id, kind = raw, "dm"
    else:
        # remote envelope: sourceNumber can be absent -> UUID fallback
        number = str(envelope.get("sourceNumber") or "")
        uuid = str(envelope.get("sourceUuid") or envelope.get("source") or "")
        if not number and uuid and uuid.startswith("+"):
            number, uuid = uuid, ""
        raw = number or uuid or "unknown"
        chat_id, kind = raw, "dm"

    inline_name = str(envelope.get("sourceName") or group.get("groupName") or "")
    sender_name = str(envelope.get("sourceName") or "") or contact_names.get(
        envelope.get("sourceNumber") or "", ""
    ) or contact_names.get(envelope.get("sourceUuid") or "", "")

    if outgoing and not inline_name:
        # own DM/group title: known contact name of target, else raw id
        inline_name = contact_names.get(chat_id, "") if kind == "dm" else ""

    # note-to-self (own number via receive) counts as outgoing
    if not outgoing and number_of(envelope) == OWN_NUMBER:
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
        number="" if group_id else (chat_id if kind == "dm" and chat_id.startswith("+") else ""),
        uuid=uuid_of(envelope, dm, outgoing),
        group_id=group_id,
    ):
        notify_incoming(notify_title, text or "(Nachricht)")


def number_of(envelope: dict) -> str:
    return str(envelope.get("sourceNumber") or "")


def uuid_of(envelope: dict, dm: dict, outgoing: bool) -> str:
    if outgoing:
        return str(dm.get("destinationUuid") or "")
    uuid = str(envelope.get("sourceUuid") or "")
    number = str(envelope.get("sourceNumber") or "")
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
    os.makedirs(SIGNAL_DIR, exist_ok=True)

    def shutdown(signum, _frame):
        log.info("received SIG%s - shutting down", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    sse_thread = threading.Thread(target=sse_loop, name="sse", daemon=True)
    sse_thread.start()

    global dirty
    last_health = -1.0
    last_maps = -1.0
    load_state()  # restore conversations from a previous run
    refresh_maps()  # names before first flush
    if not os.path.exists(STATE_FILE):
        flush_state()  # seed the file so the panel has something to read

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
        if dirty[0]:
            flush_state()
            dirty[0] = False

    sse_thread.join(timeout=5.0)
    log.info("bye")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
