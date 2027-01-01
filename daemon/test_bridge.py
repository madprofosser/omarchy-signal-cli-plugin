#!/usr/bin/env python3
"""Tests für signal-bridge Phase 2: Gruppen-Keying, Sync-Verarbeitung,
Echo-Dedup, Kontakt-Namen, UUID-Fallback.

Direkt ausführen: python3 test_bridge.py  (alle Pfade zeigen in ein
temporäres Verzeichnis; handle_sse_event markiert nur dirty).
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bridge  # noqa: E402

_TEST_DIR = tempfile.TemporaryDirectory(prefix="signal-bridge-test-")
bridge.SIGNAL_DIR = _TEST_DIR.name
bridge.STATE_FILE = os.path.join(_TEST_DIR.name, "state.json")
bridge.OUTBOX_FILE = os.path.join(_TEST_DIR.name, "outbox.jsonl")
bridge.READ_FILE = os.path.join(_TEST_DIR.name, "read.jsonl")

# Tests dürfen nicht vom Signal_OWN_NUMBER der Umgebung abhängen:
# deterministische Kunstnummer setzen (Default-Fallback ist bewusst leer).
bridge.OWN_NUMBER = "+15550000000"

FAIL = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), "|", name, "" if cond else detail)
    if not cond:
        FAIL.append(name)


notifications = []
bridge.notify_incoming = lambda t, b: notifications.append((t, b))


def reset():
    bridge.state["conversations"].clear()
    bridge.state["ok"] = True
    bridge.contact_names.clear()
    bridge.group_names.clear()
    bridge.uuid_by_number.clear()
    bridge.dirty[0] = 0


def ev(envelope, event="receive"):
    bridge.handle_sse_event(event, json.dumps({"envelope": envelope}))


# --- 1) Eingehende DM -------------------------------------------------------
reset(); notifications.clear()
ev({"sourceNumber": "+15550000001", "sourceUuid": "u-test",
    "sourceName": "Test Contact", "timestamp": 1000,
    "dataMessage": {"message": "Hallo", "timestamp": 1000}})
convs = bridge.state["conversations"]
check("1a DM keyed by uuid", "u-test" in convs, str(list(convs)))
c = convs.get("u-test", {})
check("1b kind=dm", c.get("kind") == "dm")
check("1c title=sourceName", c.get("title") == "Test Contact", repr(c.get("title")))
check("1d unread=1", c.get("unread") == 1)
check("1e notification fired", len(notifications) == 1, str(notifications))
check("1f uuid stored for send", c.get("uuid") == "u-test")
check("1g number alias stored", c.get("number") == "+15550000001", repr(c))

# --- 2) DM ohne sourceNumber -> UUID-Fallback -------------------------------
reset()
ev({"sourceUuid": "u-mystery", "sourceName": "Mysterio", "timestamp": 2000,
    "dataMessage": {"message": "hi", "timestamp": 2000}})
convs = bridge.state["conversations"]
check("2 keyed by uuid (sourceNumber fehlt)", "u-mystery" in convs, str(list(convs)))

# --- 2b) Number/UUID aliases share one conversation --------------------------
reset()
bridge.rpc = lambda method, params=None: (
    [{"number": "+15550000003", "uuid": "uuid-test"}]
    if method == "listContacts" else []
)
bridge.refresh_maps()
ev({"sourceUuid": "uuid-test", "timestamp": 2100,
    "dataMessage": {"message": "hello", "timestamp": 2100}})
ev({"syncMessage": {"sentMessage": {"destinationNumber": "+15550000003",
                                    "message": "reply", "timestamp": 2101}}},
   event="sync")
check("2b UUID and number merge", list(convs) == ["uuid-test"], str(list(convs)))
check("2b number alias retained",
      convs.get("uuid-test", {}).get("number") == "+15550000003", repr(convs))

# --- 3) Gruppen-Nachricht ----------------------------------------------------
reset(); notifications.clear()
ev({"sourceNumber": "+15550000001", "sourceUuid": "u-test",
    "sourceName": "Test Contact", "timestamp": 3000,
    "dataMessage": {"message": "Grüß Gott", "timestamp": 3000,
                    "groupInfo": {"groupId": "Z3J1cHBFTEU="}}})
convs = bridge.state["conversations"]
check("3a group keyed group:<id>", "group:Z3J1cHBFTEU=" in convs, str(list(convs)))
g = convs.get("group:Z3J1cHBFTEU=", {})
check("3b kind=group", g.get("kind") == "group")
check("3c groupId stored", g.get("groupId") == "Z3J1cHBFTEU=")
hist = g.get("history", [])
check("3d sender in history", bool(hist) and hist[-1].get("sender") == "Test Contact", str(hist))
check("3e unread=1", g.get("unread") == 1)
check("3f notify title != raw number", bool(notifications) and notifications[0][0] != "+15550000001", str(notifications))

# --- 3g) Gruppenname aus listGroups-Karte ------------------------------------
reset()
bridge.group_names["Z3J1cHBFTEU="] = "Test Group"
ev({"sourceNumber": "+15550000002", "timestamp": 4000,
    "dataMessage": {"message": "x", "timestamp": 4000,
                    "groupInfo": {"groupId": "Z3J1cHBFTEU="}}})
g = bridge.state["conversations"].get("group:Z3J1cHBFTEU=", {})
check("3g group title from group_names map", g.get("title") == "Test Group", repr(g.get("title")))

# --- 4) syncMessage.sentMessage: eigene DM vom Handy -------------------------
reset(); notifications.clear()
ev({"syncMessage": {"sentMessage": {"timestamp": 5000, "message": "Antwort",
                                    "destinationNumber": "+15550000001"}}},
   event="sync")
convs = bridge.state["conversations"]
check("4a sync DM keyed by destination", "+15550000001" in convs, str(list(convs)))
c = convs.get("+15550000001", {})
check("4b direction=out", c.get("direction") == "out")
check("4c unread untouched", c.get("unread") == 0)
check("4d no notification", len(notifications) == 0, str(notifications))

# --- 5) syncMessage mit groupId: Gruppen-Send vom Handy ----------------------
reset()
ev({"syncMessage": {"sentMessage": {"timestamp": 6000, "message": "in die Gruppe",
                                    "groupInfo": {"groupId": "Z3J1cHBFTEU="}}}},
   event="sync")
g = bridge.state["conversations"].get("group:Z3J1cHBFTEU=", {})
check("5a group sync keyed", g.get("kind") == "group", str(list(bridge.state["conversations"])))
check("5b direction=out", g.get("direction") == "out")

# --- 6) Echo-Dedup: gleiches timestamp zweimal -------------------------------
reset()
ev({"syncMessage": {"sentMessage": {"timestamp": 7000, "message": "dup",
                                    "destinationNumber": "+15550000006"}}}, event="sync")
ev({"syncMessage": {"sentMessage": {"timestamp": 7000, "message": "dup",
                                    "destinationNumber": "+15550000006"}}}, event="sync")
c = bridge.state["conversations"].get("+15550000006", {})
check("6a dedup by history-ts", len(c.get("history", [])) == 1, str(c.get("history")))

# --- 6b) Outbox-Merge + Sync-Echo duplicieren nicht --------------------------
reset()
bridge.touch_conversation("+15550000006", "dm", "+15550000006", "hallo", 7500, True)
ev({"syncMessage": {"sentMessage": {"timestamp": 7500, "message": "hallo",
                                    "destinationNumber": "+15550000006"}}}, event="sync")
c = bridge.state["conversations"].get("+15550000006", {})
check("6b outbox+echo dedup", len(c.get("history", [])) == 1, str(c.get("history")))

# --- 7) editMessage.dataMessage updates the target, not a new bubble -----------
reset()
ev({"sourceNumber": "+15550000001", "sourceName": "C", "timestamp": 8000,
    "dataMessage": {"message": "original", "timestamp": 8000}})
ev({"sourceNumber": "+15550000001", "sourceName": "C", "timestamp": 8001,
    "editMessage": {"targetSentTimestamp": 8000,
                    "dataMessage": {"message": "redigiert", "timestamp": 8001}}})
c = bridge.state["conversations"].get("+15550000001", {})
hist = c.get("history", [])
check("7 edit updates original", len(hist) == 1 and hist[0].get("text") == "redigiert", str(hist))
check("7 edit keeps target timestamp", hist[0].get("ts") == 8000, str(hist))
check("7 edit marked", hist[0].get("edited") is True, str(hist))

# --- 8) Note-to-Self (eigene Nummer) => outgoing, kein Unread ----------------
reset()
ev({"sourceNumber": bridge.OWN_NUMBER, "timestamp": 9000,
    "dataMessage": {"message": "notiz", "timestamp": 9000}})
c = bridge.state["conversations"].get(bridge.OWN_NUMBER, {})
check("8 note-to-self outgoing", c.get("direction") == "out" and c.get("unread") == 0, str(c))

# --- 9) Kontaktname schlägt Rohnummer -----------------------------------------
reset()
bridge.contact_names["+15550000004"] = "Test Contact"  # fiktiver Name — keine echten Kontakte/Dinge testen
ev({"sourceNumber": "+15550000004", "timestamp": 9500,
    "dataMessage": {"message": "hi", "timestamp": 9500}})
c = bridge.state["conversations"].get("+15550000004", {})
check("9 contact name wins over raw number", c.get("title") == "Test Contact", repr(c.get("title")))

# --- 10) drain_reads mit neuem id-Feld -----------------------------------------
reset()
bridge.state["conversations"]["group:Z3J1cHBFTEU="] = {
    "id": "group:Z3J1cHBFTEU=", "kind": "group", "title": "G",
    "preview": "", "timestamp": 0, "unread": 3, "direction": "in", "history": []}
with open(bridge.READ_FILE, "w", encoding="utf-8") as f:
    f.write(json.dumps({"id": "group:Z3J1cHBFTEU="}) + "\n")
bridge.drain_reads()
check("10 drain_reads by id",
      bridge.state["conversations"]["group:Z3J1cHBFTEU="]["unread"] == 0)

# --- 11) Textlose dataMessages (Reactions etc.) erzeugen History-Müll ----------
reset()
ev({"sourceNumber": "+15550000001", "timestamp": 9600,
    "dataMessage": {"message": "", "timestamp": 9600,
                    "reaction": {"emoji": "\U0001f44d", "targetTimestamp": 9500}}})
check("11 reaction skipped (no empty bubbles)",
      "+15550000001" not in bridge.state["conversations"],
      str(list(bridge.state["conversations"])))

# --- 12) A processing failure must not truncate unprocessed queue entries ----
reset()
with open(bridge.OUTBOX_FILE, "w", encoding="utf-8") as f:
    f.write(json.dumps({"id": "+15550000006", "text": "retry", "ts": 10000}) + "\n")
original_touch = bridge.touch_conversation
def failing_touch(*args, **kwargs):
    raise RuntimeError("injected processing failure")
bridge.touch_conversation = failing_touch
try:
    bridge.drain_outbox()
except RuntimeError:
    pass
finally:
    bridge.touch_conversation = original_touch
with open(bridge.OUTBOX_FILE, encoding="utf-8") as f:
    queued = f.read()
check("12 failed queue entry retained", "retry" in queued, repr(queued))

# --- 13) Persisted duplicate copies must not double-count unread -------------
reset()
duplicate_entry = {"ts": 11000, "text": "same", "out": False}
with open(bridge.STATE_FILE, "w", encoding="utf-8") as f:
    json.dump({"conversations": [
        {"id": "uuid-test", "number": "+15550000003", "uuid": "uuid-test",
         "unread": 1, "history": [duplicate_entry]},
        {"id": "+15550000003", "number": "+15550000003", "uuid": "uuid-test",
         "unread": 1, "history": [dict(duplicate_entry)]},
    ]}, f)
bridge.load_state()
merged = bridge.state["conversations"].get("uuid-test", {})
check("13 duplicate merge unread counted once", merged.get("unread") == 1, repr(merged))
check("13 duplicate merge history deduplicated", len(merged.get("history", [])) == 1, repr(merged))

# --- 14) Outbox state is persisted before queue truncation ---------------------
reset()
outbox_entry = {"id": "+15550000006", "text": "durable", "ts": 12000}
with open(bridge.OUTBOX_FILE, "w", encoding="utf-8") as f:
    f.write(json.dumps(outbox_entry) + "\n")
bridge.drain_outbox()
with open(bridge.STATE_FILE, encoding="utf-8") as f:
    saved = json.load(f)
with open(bridge.OUTBOX_FILE, encoding="utf-8") as f:
    queued = f.read()
check("14 outbox state persisted", saved["conversations"][0]["history"][-1]["text"] == "durable", repr(saved))
check("14 outbox queue drained", queued == "", repr(queued))

# --- 15) A flush failure retains the outbox entry ------------------------------
reset()
with open(bridge.OUTBOX_FILE, "w", encoding="utf-8") as f:
    f.write(json.dumps({"id": "+15550000006", "text": "flush-retry", "ts": 12500}) + "\n")
original_flush = bridge.flush_state
def failing_flush():
    raise RuntimeError("injected flush failure")
bridge.flush_state = failing_flush
try:
    bridge.drain_outbox()
except RuntimeError:
    pass
finally:
    bridge.flush_state = original_flush
with open(bridge.OUTBOX_FILE, encoding="utf-8") as f:
    queued = f.read()
check("15 flush failure retains queue", "flush-retry" in queued, repr(queued))

# --- 16) A concurrent dirty update is flushed before clearing the generation ---
reset()
bridge.touch_conversation("+15550000006", "dm", "+15550000006", "old", 13000, True)
original_replace = bridge.os.replace
replace_calls = []
def replacing(src, dst):
    replace_calls.append((src, dst))
    if len(replace_calls) == 1:
        bridge.touch_conversation("+15550000006", "dm", "+15550000006", "new", 14000, True)
    original_replace(src, dst)
bridge.os.replace = replacing
try:
    bridge.flush_state()
finally:
    bridge.os.replace = original_replace
with open(bridge.STATE_FILE, encoding="utf-8") as f:
    saved = json.load(f)
check("16 concurrent update flushed", saved["conversations"][0]["history"][-1]["text"] == "new", repr(saved))
check("16 dirty cleared only when stable", bridge.dirty[0] == 0, repr(bridge.dirty))
check("16 flush retried", len(replace_calls) >= 2, repr(replace_calls))

# --- 17) Out-of-order events preserve the newest preview -----------------------
reset()
bridge.touch_conversation("+15550000006", "dm", "+15550000006", "newer", 15000, False)
bridge.touch_conversation("+15550000006", "dm", "+15550000006", "older", 14000, False)
c = bridge.state["conversations"].get("+15550000006", {})
check("17 newest timestamp retained", c.get("timestamp") == 15000, repr(c))
check("17 newest preview retained", c.get("preview") == "newer", repr(c))
check("17 history sorted", [h.get("ts") for h in c.get("history", [])] == [14000, 15000], repr(c))

# --- 18) A raw ID cannot overwrite a known contact title -----------------------
reset()
bridge.touch_conversation("u-test", "dm", "Test Contact", "in", 16000, False,
                          number="+15550000006", uuid="u-test")
bridge.touch_conversation("+15550000006", "dm", "+15550000006", "out", 17000, True,
                          number="+15550000006", uuid="u-test")
c = bridge.state["conversations"].get("u-test", {})
check("18 known title retained", c.get("title") == "Test Contact", repr(c))

# --- 19) Edits work with same and different event timestamps -------------------
reset()
ev({"sourceNumber": "+15550000001", "sourceName": "C", "timestamp": 19000,
    "dataMessage": {"message": "original", "timestamp": 19000}})
ev({"sourceNumber": "+15550000001", "sourceName": "C", "timestamp": 19001,
    "editMessage": {"targetSentTimestamp": 19000,
                    "dataMessage": {"message": "edited-new-ts", "timestamp": 19001}}})
c = bridge.state["conversations"].get("+15550000001", {})
hist = c.get("history", [])
check("19 new-ts edit has no extra bubble", len(hist) == 1 and hist[0].get("text") == "edited-new-ts", str(hist))
ev({"sourceNumber": "+15550000001", "sourceName": "C", "timestamp": 19002,
    "editMessage": {"targetSentTimestamp": 19000,
                    "dataMessage": {"message": "edited-same-ts", "timestamp": 19000}}})
hist = c.get("history", [])
check("19 same-ts edit updates text", len(hist) == 1 and hist[0].get("text") == "edited-same-ts", str(hist))
check("19 edit does not add unread", c.get("unread") == 1, repr(c))
check("19 edited preview retained", c.get("preview") == "edited-same-ts", repr(c))

# --- 20) Own-number validation accepts only E.164 ------------------------------
original_own_number = bridge.OWN_NUMBER
try:
    for value in ("", bridge.OWN_NUMBER_PLACEHOLDER, "4999000000000", "+49ABC", "+0123456789"):
        bridge.OWN_NUMBER = value
        check("20 reject " + repr(value), not bridge.validate_own_number())
    bridge.OWN_NUMBER = "+15550000005"
    check("20 accept E.164", bridge.validate_own_number())
finally:
    bridge.OWN_NUMBER = original_own_number

# --- 21) Legacy state is normalized to its newest history entry ----------------
reset()
legacy_conv = {
    "id": "+1", "title": "+1", "preview": "older", "timestamp": 1000,
    "direction": "in", "unread": 1,
    "history": [{"ts": 2000, "text": "newer", "out": True},
                {"ts": 1000, "text": "older", "out": False}],
}
with open(bridge.STATE_FILE, "w", encoding="utf-8") as f:
    json.dump({"conversations": [legacy_conv]}, f)
bridge.load_state()
c = bridge.state["conversations"].get("+1", {})
check("21 legacy history sorted", [h.get("ts") for h in c.get("history", [])] == [1000, 2000], repr(c))
check("21 legacy timestamp repaired", c.get("timestamp") == 2000, repr(c))
check("21 legacy preview repaired", c.get("preview") == "newer", repr(c))
check("21 legacy direction repaired", c.get("direction") == "out", repr(c))

print()
print("ERGEBNIS:", "ALLE GRÜN" if not FAIL else f"{len(FAIL)} FEHLER: {FAIL}")
_TEST_DIR.cleanup()
sys.exit(1 if FAIL else 0)
