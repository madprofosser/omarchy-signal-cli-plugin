# Signal — Omarchy Plugin

> **Status:** `0.9.0` development snapshot. This README describes the code in
> this repository, not necessarily the copies deployed on another machine.
> The plugin integrates [signal-cli](https://github.com/AsamK/signal-cli) with
> the Omarchy shell without requiring Signal Desktop or an Electron web client.

## Features

- Signal daemon integration through JSON-RPC and the HTTP SSE event stream.
- Bar icon with a live unread-count badge.
- Conversation panel with contact/group names, message previews, timestamps,
  unread counts, search/filtering, and a quick-reply composer.
- Keyboard operation for conversation selection, filtering, chat scrolling,
  and sending.
- Mark one conversation or all conversations as read.
- Desktop notifications for new incoming messages.
- Local persistence of the conversation cache across bridge restarts.
- Handling for incoming messages, linked-device sent-message sync events, and
  message edits; duplicate timestamps are suppressed.

## Requirements

- Omarchy shell with third-party plugin support, `omarchy-shell`, and
  `omarchy-notification-send`.
- A `signal-cli` installation whose daemon provides:
  - `POST /api/v1/rpc`
  - `GET /api/v1/events`
  - `GET /api/v1/check`
- Python 3 for the bridge and CLI helper. The implementation uses only the
  Python standard library and Unix `fcntl` locking.
- A registered or linked Signal account.
- `omarchy-signal` must be available on the Omarchy shell's `PATH`.

The local daemon on `omarchbee` is `signal-cli 0.14.11`, and its health
endpoint responded during this documentation pass. Compatibility with other
signal-cli versions is **[UNVERIFIED]**; no minimum version is asserted here.

## Architecture and data flow

```text
omarchy-signal send/read
        │
        ├── send: POST /api/v1/rpc ──► signal-cli daemon
        ├── read: append read.jsonl ─┐
        │                            │
signal-cli daemon                   │
  127.0.0.1:8080                    │
  │ GET /api/v1/events (SSE)         │
  │ GET /api/v1/check (health)       │
  ▼                                  │
bridge.py  ── drains outbox.jsonl ───┤
  │                                  │
  ├── only writer of state.json      │
  ├── sends desktop notifications    │
  └── refreshes contact/group names  │
        │                            │
        ▼                            ▼
~/.config/omarchy/signal/state.json ◄──┘
        │
        ├── BarWidget.qml: unread badge
        └── Panel.qml: list, history, composer
```

Important boundaries:

- `bridge.py` is the **only writer** of `state.json`.
- The CLI sends messages directly through JSON-RPC and then appends an outbox
  entry so the bridge can add the outgoing message to the local state.
- The panel and bar widget read `state.json`; they do not write it.
- `outbox.jsonl` and `read.jsonl` are queue files drained by the bridge.
- The daemon listens on localhost only in the supplied configuration. Do not
  expose port `8080` to the network without adding appropriate authentication
  and access controls.

## Files

| File | Purpose |
| --- | --- |
| `manifest.json` | Plugin ID, bar-widget entry point, and settings schema |
| `BarWidget.qml` | Signal icon, unread badge, click actions, panel loader |
| `Panel.qml` | Conversation list, chat history, filter, composer, IPC handlers |
| `Model.js` | Pure JavaScript formatting and unread-count helpers |
| `daemon/bridge.py` | SSE/RPC bridge, state persistence, queues, notifications |
| `daemon/omarchy-signal` | User-facing CLI helper |
| `daemon/test_bridge.py` | Bridge regression tests using a temporary directory |
| `daemon/systemd/signal-cli.service` | signal-cli daemon user unit template |
| `daemon/systemd/signal-bridge.service` | Bridge user unit template |

## Installation

If the plugin is not already installed, clone it first from any directory.
Run the remaining commands from the plugin repository root.

### 1. Install the plugin files

```bash
git clone https://github.com/madprofosser/omarchy-signal-cli-plugin.git \
  ~/.config/omarchy/plugins/signal-cli
```

### 2. Install signal-cli

On this Omarchy/Arch host, `signal-cli` is an AUR package:

```bash
omarchy pkg aur add signal-cli
signal-cli --version
```

On another distribution, install a signal-cli build that provides the HTTP
daemon and SSE endpoints listed above. Do not assume that the Arch package
name or version is identical elsewhere.

### 3. Register or link an account

For a new number, the registration flow is:

```bash
signal-cli -a '<NUMBER>' register
signal-cli -a '<NUMBER>' verify '<CODE>'
```

Use the full number in international format, for example `+49…`. If the account
is already linked to another Signal device, use the linking flow appropriate to
your signal-cli version; `signal-cli link --help` and
`signal-cli addDevice --help` describe the available commands. Do not paste
account URIs or recovery keys into this repository.

### 4. Install the daemon, bridge, and CLI helper

```bash
mkdir -p ~/.config/systemd/user ~/.local/bin
install -d -m 0700 ~/.config/omarchy/signal
install -m 0644 daemon/systemd/signal-cli.service \
  ~/.config/systemd/user/signal-cli.service
install -m 0644 daemon/systemd/signal-bridge.service \
  ~/.config/systemd/user/signal-bridge.service
install -m 0600 daemon/bridge.py \
  ~/.config/omarchy/signal/bridge.py
install -m 0755 daemon/omarchy-signal ~/.local/bin/omarchy-signal
```

Edit both installed units before starting them:

- In `~/.config/systemd/user/signal-cli.service`, replace `+49XXXXXXXXXX` in
  `ExecStart` with the full account number.
- In `~/.config/systemd/user/signal-bridge.service`, set
  `Environment="SIGNAL_OWN_NUMBER=<NUMBER>"` to the same real number.

The bridge rejects an empty, placeholder, or malformed own number with exit
status `1`. This is intentional: without a valid number it cannot reliably
classify outgoing messages and note-to-self messages.

The daemon command in the unit is:

```ini
ExecStart=/usr/bin/signal-cli -a <NUMBER> daemon --http 127.0.0.1:8080 --no-receive-stdout
```

### 5. Start the services and enable the plugin

```bash
systemctl --user daemon-reload
systemctl --user enable --now signal-cli.service
systemctl --user enable --now signal-bridge.service
omarchy plugin enable signal-cli
omarchy restart shell
```

### 6. Verify the installation

```bash
omarchy plugin validate ~/.config/omarchy/plugins/signal-cli
command -v omarchy-signal
omarchy-signal status
systemctl --user is-active signal-cli.service signal-bridge.service
omarchy-shell shell summon signal-cli
```

`omarchy-signal status` checks only the signal-cli HTTP health endpoint. It
does not prove that the bridge is running or that `state.json` is current.

## Use

- **Left-click** the Signal bar icon to open or close the panel.
- **Middle-click** the bar icon to mark all conversations as read.
- In the conversation list, use **↑/↓** to move, **Enter** to open a
  conversation, and type to filter by name or message preview.
- **Backspace** shortens the filter when the list has focus.
- In chat, use **↑/↓** to scroll, **Tab** to focus the composer, and **Enter**
  to send.
- **Esc** goes from chat back to the list; another **Esc** closes the panel.
- Failed sends retain the composer text and display an error for four seconds.

The manifest exposes two settings:

| Setting | Default | Effect |
| --- | --- | --- |
| `showUnreadBadge` | `true` | Show the unread-count badge |
| `showIcon` | `true` | Show the Signal glyph; disabling it leaves the badge visible |

## CLI reference

`omarchy-signal` is installed as `~/.local/bin/omarchy-signal`.

| Command | Behavior |
| --- | --- |
| `omarchy-signal send <id> "text"` | Send through JSON-RPC, then append an outbox entry |
| `omarchy-signal read <id>` | Append a read marker for one conversation |
| `omarchy-signal read-all` | Append an all-read marker |
| `omarchy-signal status` | Check `GET /api/v1/check` |
| `omarchy-signal contacts` | Print `listContacts` JSON |
| `omarchy-signal groups` | Print `listGroups` JSON |

`<id>` is a chat target from `state.json`: a phone number, UUID, or
`group:<base64 groupId>`. Direct messages prefer a known UUID as the send
recipient and fall back to the number. Group sends use `groupId`.

A successful `send` means that the RPC and queue append succeeded; it does not
mean that the bridge has already persisted the new history entry. The bridge
normally drains queues on its two-second tick.

## State and queue contracts

### `state.json`

The bridge atomically writes this file using a temporary file, `fsync`, and
`os.replace`. It contains at most 50 conversations and 50 history entries per
conversation:

```json
{
  "ok": true,
  "updated": 1767225600,
  "own_number": "+49…",
  "conversations": [
    {
      "id": "u-example",
      "kind": "dm",
      "title": "Example contact",
      "number": "+49…",
      "uuid": "u-example",
      "preview": "Latest message",
      "timestamp": 1767225600000,
      "unread": 1,
      "direction": "in",
      "history": [
        {"ts": 1767225600000, "text": "Latest message", "out": false}
      ]
    }
  ]
}
```

Group conversations use `kind: "group"`, a `groupId`, and an ID of the form
`group:<base64 groupId>`. History entries can also contain `sender`, `edited`,
and `out: true`. The file is a local cache, not a complete Signal mailbox;
older history is discarded when the limits are exceeded.

### Queues

`outbox.jsonl` entries contain `id`, `kind`, `title`, `text`, and `ts`, plus
optional `number`, `uuid`, or `groupId` fields. `read.jsonl` entries contain an
`id`; the all-read form is `{"id": "*", "all": true}`.

The bridge locks and drains these files. It persists state before truncating a
successfully processed queue so a crash can leave a deduplicated retry instead
of silently losing an entry.

## Runtime configuration

| Setting | Value / location |
| --- | --- |
| Own number | `SIGNAL_OWN_NUMBER` in `signal-bridge.service`; required E.164 format |
| Daemon address | Hard-coded `127.0.0.1:8080` in both Python programs |
| State directory | `~/.config/omarchy/signal` |
| State file | `state.json` |
| Send queue | `outbox.jsonl` |
| Read queue | `read.jsonl` |
| Bridge tick | 2 seconds |
| Health check | 30 seconds |
| Contact/group map refresh | 900 seconds |
| Bar file-watch fallback | 30 seconds |
| Open-panel fallback poll | 5 seconds |
| Retained conversations / history | 50 / 50 |

The directory is created or tightened to mode `0700`; state and queue files are
mode `0600`. There is no separate bridge configuration file for the host, port,
or paths. If those values are changed, change both Python programs together.

## Privacy and security

- `state.json`, `outbox.jsonl`, and `read.jsonl` can contain message text,
  contact names, phone numbers, UUIDs, and group identifiers. Protect backups
  and do not commit them.
- The real phone number belongs in the local systemd units, not in committed
  files. The repository units contain placeholders.
- Message text passed as an `omarchy-signal send` argument is visible briefly
  in process arguments to other processes running as the same user. This is a
  consideration on shared multi-user systems.
- The provided signal-cli HTTP endpoint has no application-level authentication
  in this setup. Keep it bound to `127.0.0.1` and do not expose it through a
  reverse proxy without authentication.
- Signal-cli's own account data and cryptographic keys live below
  `~/.local/share/signal-cli/`; they are not part of this plugin repository.

## Known issues and limitations

### Notification click target

The bridge configures notifications with:

```python
NOTIFICATION_EXEC = ["omarchy-shell", "shell", "summon", "signal-cli"]
```

This matches the enabled plugin ID in `manifest.json`, so the notification
click action targets the Signal panel.

### Deployment drift

The repository and deployed files are separate copies. `bridge.py` has been
redeployed and matches this repository. `omarchy-signal` and both systemd
units may still differ from this repository. After updating any of those
files, redeploy them and restart the affected services; use `cmp` or a diff
to verify the copies.

### Other limits

- No Do-Not-Disturb integration is implemented.
- Attachments are represented by the placeholder `(Anhang)`; attachment
  download and preview are not implemented.
- Text-less events such as reactions are ignored rather than rendered as empty
  history entries.
- The cache is bounded and is not a complete Signal message archive.
- The supplied setup is single-account and localhost-only.
- Real incoming-message end-to-end behavior and other signal-cli versions were
  not fully verified during this documentation pass.

## Troubleshooting

### `omarchy-signal status` reports `down`

Check the daemon and its journal:

```bash
systemctl --user status signal-cli.service
journalctl --user -u signal-cli.service -n 50 --no-pager
```

Also check for a second daemon or another process using port `8080`.

### The bridge exits immediately

Check the own-number setting and bridge journal:

```bash
systemctl --user status signal-bridge.service
journalctl --user -u signal-bridge.service -n 50 --no-pager
```

Set a valid `SIGNAL_OWN_NUMBER`, run `systemctl --user daemon-reload`, and
restart the bridge.

### The bar shows offline or no conversations

Check both services and the deployed bridge, then inspect only non-sensitive
status fields rather than printing the whole state file:

```bash
systemctl --user is-active signal-cli.service signal-bridge.service
omarchy-signal status
ls -l ~/.config/omarchy/signal/
```

If the deployed files differ from the repository, redeploy them before
debugging the QML.

### QML changes appear not to take effect

QML files may hot-reload, but IPC registrations and some panel instances can
retain the first shell instance. Run:

```bash
omarchy restart shell
```

### `omarchy-signal` is not found by the panel

Check the shell's `PATH` and the installed helper:

```bash
command -v omarchy-signal
ls -l ~/.local/bin/omarchy-signal
```

The helper must be available to the Omarchy shell process, not only to an
interactive terminal.

## Development and verification

The bridge tests use a temporary directory and replace notification delivery
with a mock; they do not send real Signal messages:

```bash
python3 daemon/test_bridge.py
python3 -m py_compile daemon/bridge.py daemon/omarchy-signal daemon/test_bridge.py
node --check Model.js
omarchy plugin validate .
```

At the time of this documentation pass, all bridge checks passed, Python and
JavaScript syntax checks passed, and plugin validation exited with status `0`.
Expected own-number validation warnings can appear during the negative test
cases.

`Model.js` contains pure helpers for relative time, initials, display names,
unread totals, previews, and avatar colors. `BarWidget.qml` and `Panel.qml`
import it as `Model`.

`IpcHandler` methods are engine-side IPC entry points, not ordinary QML
JavaScript functions. Internal QML callers must call plain functions on the
root object; the handlers delegate to those functions. The panel IPC target is
`signal-cli` and exposes `open`, `close`, `toggle`, `refresh`, and `clearAll`.

## Uninstall

```bash
omarchy plugin disable signal-cli
systemctl --user disable --now signal-bridge.service signal-cli.service
rm -f ~/.local/bin/omarchy-signal \
  ~/.config/systemd/user/signal-cli.service \
  ~/.config/systemd/user/signal-bridge.service
rm -rf ~/.config/omarchy/plugins/signal-cli ~/.config/omarchy/signal
systemctl --user daemon-reload
```

This leaves the signal-cli account data and keys in
`~/.local/share/signal-cli/` untouched. Remove or back up that directory only
when you also intend to delete or migrate the Signal account.
