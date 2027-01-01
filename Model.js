// Helpers for the Signal plugin. Pure JS, no Qt imports, so the logic is
// unit-testable with plain node / quickshell-script.

// Compact relative time for the list: "now", "4m", "3h", "Yesterday", "Mar 4".
function timeAgo(tsMs) {
  if (!tsMs) return "";
  const now = Date.now();
  const diff = Math.max(0, now - tsMs);
  const s = Math.floor(diff / 1000);
  if (s < 60) return "now"; // 45 s threshold used to render as "0m"
  if (s < 3600) return Math.floor(s / 60) + "m";
  if (s < 86400) return Math.floor(s / 3600) + "h";
  const days = Math.floor(s / 86400);
  if (days === 1) return "Yesterday";
  if (days < 7) return days + "d";
  const d = new Date(tsMs);
  const months = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
  return months[d.getMonth()] + " " + d.getDate();
}

// Up to two initials from a display name. For bare phone numbers, fall back to
// the last two digits so the badge stays short but distinguishable.
function initials(name) {
  if (!name) return "?";
  const s = String(name).trim();
  if (s.length === 0) return "?";
  if (!/[a-zA-Z]/.test(s)) {           // no letter at all → phone number
    const d = s.replace(/\D/g, "");    // last two digits, not "+6"-style garbage
    if (d.length >= 2) return d.slice(-2);
  }
  const parts = s.split(/\s+/).filter(p => p.length > 0);
  if (parts.length === 0) return "?";
  if (parts.length === 1) return s.slice(0, 2).toUpperCase();
  return (parts[0].charAt(0) + parts[parts.length - 1].charAt(0)).toUpperCase();
}

// Human-friendly label for a conversation. Phase 2 schema: title (contact or
// group name); name/number/id are legacy/ID fallbacks.
function displayName(conv) {
  if (!conv) return "";
  const t = conv.title || conv.name;
  if (t && String(t).length > 0) return String(t);
  return String(conv.number || conv.id || "");
}

// Sum unread counts over a conversation list. Single implementation —
// BarWidget and Panel both call this instead of hand-rolling the loop.
function unreadTotal(conversations) {
  if (!Array.isArray(conversations)) return 0;
  let total = 0;
  for (let i = 0; i < conversations.length; i++)
    total += (conversations[i] && conversations[i].unread) || 0;
  return total;
}

// One-line summary for the bar tooltip.
function unreadSummary(conversations) {
  const total = unreadTotal(conversations);
  if (total === 0) return "Signal";
  return "Signal — " + total + " unread";
}

// Build a compact preview of the most recent message, truncating long text.
function previewOf(conv, max = 60) {
  const hist = conv && Array.isArray(conv.history) ? conv.history : [];
  const last = hist.length ? hist[hist.length - 1] : null;
  let t = "";
  if (!last || !last.text) {
    // Legacy state can contain only a raw, potentially multiline preview.
    t = conv && conv.preview ? String(conv.preview) : "";
  } else {
    t = String(last.text);
    if (last.out) t = "You: " + t;
    else if (last.sender) t = last.sender + ": " + t;  // group chats
  }
  t = t.replace(/\s+/g, " ").trim();
  if (t.length > max) t = t.slice(0, max - 1) + "…";
  return t;
}

// Deterministic accent-ish hue for the avatar, derived from the identity.
function avatarColor(seed) {
  const palette = ["#676CD2", "#E75A7C", "#2F9E8F", "#E0A458", "#8E6FC0", "#4F9EEB", "#C45656", "#5FA97A"];
  if (!seed) return palette[0];
  const str = String(seed); // defensive: ids may one day arrive as numbers
  let h = 0;
  for (let i = 0; i < str.length; i++) h = (h * 31 + str.charCodeAt(i)) >>> 0;
  return palette[h % palette.length];
}
