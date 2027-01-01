# Signal — Omarchy Plugin

> **Disclaimer — fully AI-generated code.** This plugin (including the bridge
> daemon, CLI and all fixes) was created by AI agents — **Qwen3.8-37B** and
> **Qwen3.8-Flash-Next** — running in Pi/Hermes agent harnesses, with a human
> reviewing and steering only. No line was hand-typed.

Signal-CLI integration for the Omarchy bar. Send and receive Signal messages natively from your bar — no web client, no Electron bloat.

> **Status: 0.9.0.** Feature-complete for daily use, but not declared 1.0 until
> it has survived a full week of real traffic without a hiccup.

## Features

- **Instant messaging** via [signal-cli](https://github.com/AsamK/signal-cli) (JSON-RPC daemon)
- **Bar icon** with unread badge — live updates via inotify (`FileView.watchChanges`), plus a 30 s safety poll for systems without working file watches
- **Conversation panel** (left-click the bar icon) with:
  - Conversation list with contact names, previews, timestamps, unread counts
  - Keyboard navigation (↑/↓ arrows, Enter to open, Esc back to list / close, Backspace shortens the filter)
  - **Quick-reply composer** — type directly into the panel, no switch-to-terminal needed. Failed sends keep your text.
  - Search / filter conversations by name or message content
  - Mark single conversation or all as read
- **Native notifications** via `omarchy-notification-send` (click to open panel)
- **Full keyboard operability** — no mouse required

## Requirements

- [signal-cli](https://github.com/AsamK/signal-cli) ≥ 0.13 (JSON-RPC `daemon --http` support)
- Omarchy shell running
- Python 3 for the bridge (ships with the system)

## Setup

### 1. Install signal-cli

```bash
# Arch / Omarchy (official repo)
sudo pacman -S signal-cli

# Or build from source (Java 25+ required)
git clone https://github.com/AsamK/signal-cli.git
cd Signal-CLI && ./gradlew build
```

### 2. Register your account

One-time, needs SMS verification. Replace `<NUMBER>` with your number in
international format (e.g. `+49XXXXXXXXXX`):

```bash
signal-cli -a <NUMBER> register          # requests the SMS code
signal-cli -a <NUMBER> verify 123456     # the code you received
```

> Tip: if the SMS never arrives, wait 60 s and retry with `register --voice`.
> See the [registration docs](https://github.com/AsamK/signal-cli/wiki) for captcha handling.

### 3. Start the signal-cli daemon

Create `~/.config/systemd/user/signal-cli.service` (also provided in
[`daemon/systemd/`](daemon/systemd/)):

```ini
[Unit]
Description=Signal-CLI daemon (JSON-RPC over HTTP on 127.0.0.1:8080)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/signal-cli -a <NUMBER> daemon --http 127.0.0.1:8080 --no-receive-stdout
Restart=on-failure
RestartSec=5
TimeoutStopSec=15

[Install]
WantedBy=default.target
```

```bash
systemctl --user enable --now signal-cli.service
```

### 4. Start the bridge

The bridge consumes the daemon's JSON-RPC receive events, maintains
`~/.config/omarchy/signal/state.json` atomically (tmp + rename), sends
desktop notifications, and processes the `send`/`read` queues.

Install the files from this repo's [`daemon/`](daemon/) directory:

```bash
mkdir -p ~/.config/omarchy/signal
cp daemon/bridge.py ~/.config/omarchy/signal/
cp daemon/omarchy-signal ~/.local/bin/
chmod +x ~/.local/bin/omarchy-signal
cp daemon/systemd/signal-bridge.service ~/.config/systemd/user/
```

Then edit `~/.config/systemd/user/signal-bridge.service` and set your real
number in the `Environment=SIGNAL_OWN_NUMBER=` line (the bridge needs it to
classify outgoing messages). Without a real number, the bridge exits with
status 1 instead of starting with misclassified own messages.

```bash
systemctl --user enable --now signal-bridge.service
```

### 5. Reload the shell

```bash
omarchy shell reload   # or: omarchy plugin enable signal-cli
```

### 6. Use it

- **Left-click the 💬 icon** in the bar → conversation panel opens
- **↑/↓ + Enter** → select a conversation
- **Type** → quick-reply in the composer
- **Esc** → back to list, Esc again → close panel
- **Middle-click** the bar icon → mark all read

## CLI Usage

The `omarchy-signal` helper (in `~/.local/bin/`):

```bash
omarchy-signal list                     # list recent conversations (JSON)
omarchy-signal read <id>                # mark conversation as read
omarchy-signal read-all                 # mark all as read
omarchy-signal send <id> "msg"          # send a message
omarchy-signal status                   # check daemon + account status
omarchy-signal contacts / groups        # daemon contact/group lists (JSON)
```

`<id>` is a chat target: phone number, UUID, or `group:<base64 groupId>`
(as found in `state.json`).

## Data Flow

```
signal-cli daemon (127.0.0.1:8080, JSON-RPC)
        │
        ▼
bridge.py  ──────►  ~/.config/omarchy/signal/state.json
        │                       │
        │ (notifications)      │ (FileView watchChanges + 30 s poll)
        ▼                       ▼
omarchy-notification-send   BarWidget.qml (badge)
                            Panel.qml (list + chat)
Panel/Bar ──send/read──► outbox.jsonl / read.jsonl ──► bridge.py ──► daemon
```

## Privacy Notes

- The bridge stores `state.json`, `outbox.jsonl` and `read.jsonl` below
  `~/.config/omarchy/signal` with directory mode `0700` and file mode `0600`.
  Existing permissions are tightened when the bridge starts.
- The message text passed to `omarchy-signal send` travels as a process
  argument and is briefly visible to other processes of the **same user**
  via `ps`. On a single-seat desktop this is a non-issue; on shared systems,
  don't run this.
- Keep your real number out of this repo. The `Environment=SIGNAL_OWN_NUMBER=`
  line in the bridge unit is the only place it belongs.

## Files

| File | Purpose |
| --- | --- |
| `BarWidget.qml` | Bar icon + unread badge, left-click opens panel, middle-click marks all read |
| `Panel.qml` | Conversation list + chat view + composer |
| `Model.js` | Pure JS helpers (timeAgo, initials, displayName, unreadTotal) — unit-testable without Qt |
| `manifest.json` | Plugin metadata + settings schema |
| `daemon/bridge.py` | JSON-RPC → state.json daemon (install to `~/.config/omarchy/signal/`) |
| `daemon/omarchy-signal` | CLI helper (install to `~/.local/bin/`) |
| `daemon/systemd/` | Both user-service unit files |

## Development Notes

- QML under `~/.config/omarchy/plugins/` hot-reloads on save — **but**
  `IpcHandler` registrations stick to the instance that first claimed the
  target. New/renamed IPC functions only work after `omarchy restart shell`.
- `IpcHandler` methods are engine-side IPC entry points and are **not
  callable from QML JS** — internal callers must call plain functions on the
  root object, which the handlers then delegate to.

## Uninstall

```bash
omarchy plugin disable signal-cli
systemctl --user disable --now signal-bridge.service signal-cli.service
rm -rf ~/.config/omarchy/plugins/signal-cli ~/.config/omarchy/signal
```
