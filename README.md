# Signal — Omarchy Plugin

Signal-CLI integration for the Omarchy bar. Send and receive Signal messages natively from your bar — no web client, no Electron bloat.

## Features

- **Instant messaging** via [signal-cli](https://github.com/timvisee/signal-cli) (CLI + HTTP API)
- **Bar icon** with unread badge (live count, updates every 2 s)
- **Conversation panel** (click the bar icon) with:
  - Conversation list with contact names, previews, timestamps, unread counts
  - Keyboard navigation (↑/↓ arrows, Enter to open, Esc to close/back)
  - **Quick-reply composer** — type directly into the panel, no switch-to-terminal needed
  - Search / filter conversations by name or message content
  - Mark single conversation or all as read
- **Native notifications** via `omarchy-notification-send` (click to open panel)
- **Full keyboard operability** — no mouse required

## Requirements

- [signal-cli](https://github.com/timvisee/signal-cli) installed (`sudo apt install signal-cli` or build from source)
- Omarchy shell running

## Setup

### 1. Install signal-cli

```bash
# AUR (recommended)
sudo pacman -S signal-cli

# Or build from source
git clone https://github.com/signalapp/Signal-CLI.git
cd Signal-CLI && ./gradlew build
sudo cp build/install/signal-cli/bin/signal-cli /usr/local/bin/
```

### 2. Register your account

```bash
# One-time setup (needs SMS verification)
signal-cli -a +15550000005 register --api-model
```

> The `--api-model` flag enables the HTTP API on `127.0.0.1:8080`.

### 3. Start the daemon

Create `~/.config/systemd/user/signal-cli.service`:

```ini
[Unit]
Description=Signal CLI (HTTP API mode)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/signal-cli -a +49XXXXXXXXXX -d /home/anonymous/.local/share/signal-cli -a +49XXXXXXXXXX --http-api-port 8080
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
```

```bash
systemctl --user enable --now signal-cli.service
```

### 4. Start the bridge

```bash
# Start the SSE→state bridge daemon
systemctl --user enable --now signal-bridge.service
```

The bridge service is at `~/.config/systemd/user/signal-bridge.service`:

```ini
[Unit]
Description=Signal → Omarchy bridge (SSE → state.json)
After=signal-cli.service
Wants=signal-cli.service

[Service]
Type=simple
ExecStart=/usr/bin/python3 %h/.config/omarchy/signal/bridge.py
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
```

### 5. Reload the shell

```bash
omarchy shell reload   # or: omarchy plugin enable signal-cli
```

### 6. Use it

- **Click the 💬 icon** in the bar → conversation panel opens
- **↑/↓ + Enter** → select a conversation
- **Type** → quick-reply in the composer
- **Esc** → back to list / close panel
- **Middle-click** the bar icon → mark all read

## CLI Usage

The `omarchy-signal` helper (in `~/.local/bin/`):

```bash
omarchy-signal list                    # list recent conversations (JSON)
omarchy-signal read +15550000005     # mark conversation as read
omarchy-signal read-all                # mark all as read
omarchy-signal send +15550000005 "msg"  # send a message
omarchy-signal status                  # check daemon + account status
```

## Data Flow

```
signal-cli daemon (port 8080, SSE)
        │
        ▼
bridge.py  ──────►  ~/.config/omarchy/signal/state.json
        │                       │
        │ (notifications)      │ (FileView poll, 2s)
        ▼                       ▼
omarchy-notification-send   BarWidget.qml (badge)
                              Panel.qml (list + chat)
```

## Files

| File | Purpose |
|---|---|
| `BarWidget.qml` | Bar icon + unread badge, click opens panel |
| `Panel.qml` | Conversation list + chat view + composer |
| `Model.js` | Pure JS helpers (timeAgo, initials, displayName) |
| `manifest.json` | Plugin metadata + settings schema |
| `bridge.py` | SSE → state.json daemon (separate service) |
| `omarchy-signal` | CLI helper (`~/.local/bin/`) |

## Uninstall

```bash
omarchy plugin disable signal-cli
systemctl --user disable --now signal-bridge.service
rm -rf ~/.config/omarchy/plugins/signal-cli
```
