// Спільне: Telegram, тема, запити до API, допоміжні функції.
// Файли підключаються звичайними <script> по черзі й ділять глобальні змінні.

const tg = window.Telegram.WebApp;
tg.ready();
tg.expand();

const TYPE_COLORS = {
  note: "#7c8cff", idea: "#ffb547", link: "#4fb3ff", wish: "#ff6fa8",
  recipe: "#4cc985", film: "#a77cff", place: "#ff7a59", trip: "#2fbdbd", event: "#e5484d",
};
const TRASH_ICON = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/><path d="M10 11v6M14 11v6"/></svg>';
const CHEVRON_ICON = '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>';

let currentTab = "cart";
let scope = "mine";
let typeFilter = "";
let importantOnly = false;
let highlightId = null;
let myName = "";
const openRecipes = new Set();

// ---------- Тема ----------
function applyTheme() {
  const dark = tg.colorScheme === "dark";
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  const color = dark ? "#1c1a29" : "#fff4ec";
  try { tg.setHeaderColor(color); tg.setBackgroundColor(color); } catch (e) {}
}
applyTheme();
tg.onEvent("themeChanged", applyTheme);

// ---------- Допоміжне ----------
async function api(path, options = {}) {
  const r = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", "X-Init-Data": tg.initData },
  });
  if (!r.ok) {
    const e = await r.json().catch(() => ({}));
    throw new Error(e.detail || r.status);
  }
  return r.json();
}

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

let toastTimer;
function toast(text) {
  const t = document.getElementById("toast");
  t.textContent = text;
  t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), 2200);
}

function emptyState(icon, text, hint) {
  const box = el("div", "empty");
  box.append(el("div", null, icon), el("span", null, text));
  if (hint) box.append(el("small", null, hint));
  return box;
}

function fmtTime(isoString) {
  const d = new Date(isoString);
  const now = new Date();
  const minutes = Math.round((now - d) / 60000);
  if (minutes < 1) return "щойно";
  if (minutes < 60) return `${minutes} хв тому`;
  const time = d.toLocaleTimeString("uk-UA", { hour: "2-digit", minute: "2-digit" });
  if (d.toDateString() === now.toDateString()) return `сьогодні, ${time}`;
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (d.toDateString() === yesterday.toDateString()) return `вчора, ${time}`;
  return d.toLocaleDateString("uk-UA", { day: "numeric", month: "short" }) + `, ${time}`;
}

function whoWhen(it) {
  const who = it.mine === true || it.author === myName ? "Ти" : it.author;
  return `${who} · ${fmtTime(it.created_at)}`;
}

function deleteButton(title, onConfirm) {
  const del = el("button", "del");
  del.innerHTML = TRASH_ICON;
  del.setAttribute("aria-label", "Видалити");
  del.onclick = (ev) => {
    ev.stopPropagation();
    tg.showConfirm(`Видалити «${title}»?`, async (ok) => {
      if (!ok) return;
      try {
        await onConfirm();
        tg.HapticFeedback?.notificationOccurred("success");
      } catch (e) { toast("Помилка: " + e.message); }
    });
  };
  return del;
}

function reportAdd(res, place) {
  if (res.status === "exists") {
    highlightId = res.item.id;
    tg.HapticFeedback?.notificationOccurred("warning");
    toast(`«${res.item.title}» вже є ${place}`);
  } else if (res.status === "restored" || res.status === "updated") {
    highlightId = res.item.id;
    tg.HapticFeedback?.notificationOccurred("success");
    toast(res.status === "restored" ? `«${res.item.title}» знову в покупках` : `Оновлено: ${res.item.title}`);
  } else {
    tg.HapticFeedback?.impactOccurred("light");
  }
}
