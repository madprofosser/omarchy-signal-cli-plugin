#!/usr/bin/env python3
"""Tests für signal-bridge Phase 2: Gruppen-Keying, Sync-Verarbeitung,
Echo-Dedup, Kontakt-Namen, UUID-Fallback.

Direkt ausführen: python3 test_bridge.py  (keine Side Effects auf state.json —
handle_sse_event markiert nur dirty, flush passiert nicht).
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bridge  # noqa: E402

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


def ev(envelope, event="receive"):
    bridge.handle_sse_event(event, json.dumps({"envelope": envelope}))


# --- 1) Eingehende DM -------------------------------------------------------
reset(); notifications.clear()
ev({"sourceNumber": "+15550000001", "sourceUuid": "u-test",
    "sourceName": "Test Contact", "timestamp": 1000,
    "dataMessage": {"message": "Hallo", "timestamp": 1000}})
convs = bridge.state["conversations"]
check("1a DM keyed by number", "+15550000001" in convs, str(list(convs)))
c = convs.get("+15550000001", {})
check("1b kind=dm", c.get("kind") == "dm")
check("1c title=sourceName", c.get("title") == "Test Contact", repr(c.get("title")))
check("1d unread=1", c.get("unread") == 1)
check("1e notification fired", len(notifications) == 1, str(notifications))
check("1f uuid stored for send", c.get("uuid") == "u-test")

# --- 2) DM ohne sourceNumber -> UUID-Fallback -------------------------------
reset()
ev({"sourceUuid": "u-mystery", "sourceName": "Mysterio", "timestamp": 2000,
    "dataMessage": {"message": "hi", "timestamp": 2000}})
convs = bridge.state["conversations"]
check("2 keyed by uuid (sourceNumber fehlt)", "u-mystery" in convs, str(list(convs)))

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

# --- 7) editMessage.dataMessage ------------------------------------------------
reset()
ev({"sourceNumber": "+15550000001", "sourceName": "C", "timestamp": 8000,
    "editMessage": {"dataMessage": {"message": "redigiert", "timestamp": 8001}}})
c = bridge.state["conversations"].get("+15550000001", {})
hist = c.get("history", [])
check("7 editMessage processed", bool(hist) and hist[-1].get("text") == "redigiert", str(hist))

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

print()
print("ERGEBNIS:", "ALLE GRÜN" if not FAIL else f"{len(FAIL)} FEHLER: {FAIL}")
sys.exit(1 if FAIL else 0)
