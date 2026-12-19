// Світло: плашка в шапці і панель зарядної станції з історією відключень.

let powerInfo = null;

function fmtDuration(minutes) {
  const total = Math.max(0, Math.round(minutes));
  const h = Math.floor(total / 60), m = total % 60;
  return h ? `${h} год ${m} хв` : `${m} хв`;
}

// Коротко для плашки в шапці: 1:35 або 40 хв
function fmtShortDuration(minutes) {
  const total = Math.max(0, Math.round(minutes));
  return total < 60 ? `${total} хв` : `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

function fmtClock(iso) {
  return new Date(iso).toLocaleTimeString("uk-UA", { hour: "2-digit", minute: "2-digit" });
}

function fmtDay(iso) {
  const d = new Date(iso), now = new Date();
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (d.toDateString() === now.toDateString()) return "сьогодні";
  if (d.toDateString() === yesterday.toDateString()) return "вчора";
  return d.toLocaleDateString("uk-UA", { day: "numeric", month: "short" });
}

function outagesWord(n) {
  const last = n % 10, lastTwo = n % 100;
  if (last === 1 && lastTwo !== 11) return "відключення";
  if (last >= 2 && last <= 4 && (lastTwo < 12 || lastTwo > 14)) return "відключення";
  return "відключень";
}

async function loadPower() {
  try {
    powerInfo = await api("/api/power");
  } catch (e) {
    return;  // плашка лишається як була: не заважаємо решті застосунку
  }
  renderPowerPill();
  if (document.getElementById("power-sheet").classList.contains("open")) renderPowerSheet();
}

function renderPowerPill() {
  const pill = document.getElementById("power-pill");
  const info = powerInfo;
  pill.hidden = !info || !info.enabled;
  if (pill.hidden) return;
  if (!info.available) {
    // Станція мовчить, але світло може бути відоме від датчика
    const known = info.grid === true || info.grid === false;
    pill.className = "power-pill " + (known ? (info.grid ? "on" : "off") : "unknown");
    pill.textContent = known ? (info.grid ? "💡 ?" : "⚡ ?") : "🔌 ?";
    return;
  }
  pill.className = "power-pill " + (info.grid ? "on" : "off");
  pill.textContent = info.grid
    ? `💡 ${info.soc}%`
    : `⚡ ${info.soc}%` + (info.remain_minutes ? ` · ${fmtShortDuration(info.remain_minutes)}` : "");
}

function renderPowerSheet() {
  const info = powerInfo;
  const title = document.getElementById("power-title");
  const sub = document.getElementById("power-sub");
  const note = document.getElementById("power-note");
  if (!info || !info.available) {
    const known = info && (info.grid === true || info.grid === false);
    title.textContent = known ? (info.grid ? "💡 Світло є" : "⚡ Світла немає") : "🔌 Станція не відповідає";
    sub.textContent = known ? "За датчиком. Станція не відповідає, заряд невідомий" : "Спробуй за хвилину";
    return;
  }
  if (info.grid) {
    title.textContent = "💡 Світло є";
    sub.textContent = "Станція працює від мережі";
  } else {
    title.textContent = "⚡ Світла немає";
    sub.textContent = info.outage_since
      ? `З ${fmtClock(info.outage_since)} · вже ${fmtDuration(info.outage_minutes)}`
      : "Сервер працює від станції";
  }

  const fill = document.getElementById("power-bar-fill");
  fill.style.width = `${Math.min(100, Math.max(0, info.soc))}%`;
  fill.className = info.soc <= 15 ? "low" : info.soc <= 30 ? "warn" : "";
  document.getElementById("power-bar-label").textContent = `🔋 ${info.soc}%`;

  // Плитку без даних не показуємо: Марік дає лише залишок енергії, тож при світлі зазвичай нема жодної
  const tile = (id, value) => {
    document.getElementById(id).textContent = value || "";
    document.getElementById(id).parentElement.style.display = value ? "" : "none";
    return Boolean(value);
  };
  document.getElementById("power-remain-label").textContent = info.grid ? "Без світла" : "Залишок";
  const shown = [
    tile("power-in", info.input_watts ? `${info.input_watts} Вт` : ""),
    tile("power-out", info.output_watts ? `${info.output_watts} Вт` : ""),
    tile("power-remain", info.remain_minutes ? fmtDuration(info.remain_minutes) : ""),
  ];
  document.querySelector("#power-sheet .money-cards").style.display = shown.some(Boolean) ? "" : "none";

  const parts = [info.shutdown_enabled
    ? `На ${info.critical_soc}% сервер вимкнеться сам, щоб не знеструмитися.`
    : `Автовимкнення сервера на ${info.critical_soc}% вимкнене в налаштуваннях.`];
  if (info.stale) parts.push(`Станція зараз не відповідає, дані на ${fmtClock(info.at)}.`);
  note.textContent = parts.join(" ");
}

async function loadPowerHistory() {
  const list = document.getElementById("power-history");
  const summary = document.getElementById("power-summary");
  list.innerHTML = "";
  const loading = el("div", "loading");
  loading.append(el("div", "spinner"));
  list.append(loading);
  try {
    const h = await api("/api/power/history");
    list.innerHTML = "";
    const describe = (t) => t.count
      ? `${t.count} ${outagesWord(t.count)}, без світла ${fmtDuration(t.minutes)}`
      : "без відключень";
    summary.textContent = `За 7 днів: ${describe(h.week)} · за 30 днів: ${describe(h.month)}`;
    if (!h.outages.length) {
      list.append(emptyState("💡", "Відключень ще не було", "Тут з'являться всі відключення світла"));
      return;
    }
    for (const o of h.outages) {
      const row = el("li", "row");
      const line = el("div", "line");
      const text = el("div", "row-text");
      const end = o.ended_at ? fmtClock(o.ended_at) : "зараз";
      text.append(el("span", "row-title", `${fmtDay(o.started_at)}, ${fmtClock(o.started_at)} – ${end}`));
      const meta = [o.ended_at ? fmtDuration(o.minutes) : `триває ${fmtDuration(o.minutes)}`];
      if (o.soc_start != null) meta.push(`заряд ${o.soc_start}%` + (o.soc_end != null ? ` → ${o.soc_end}%` : ""));
      text.append(el("span", "row-meta", meta.join(" · ")));
      line.append(el("span", null, o.ended_at ? "⚡" : "🔴"), text);
      row.append(line);
      list.append(row);
    }
  } catch (e) {
    list.innerHTML = "";
    toast("Помилка: " + e.message);
  }
}

function openPowerSheet() {
  renderPowerSheet();
  document.getElementById("power-backdrop").hidden = false;
  document.getElementById("power-sheet").classList.add("open");
  tg.HapticFeedback?.impactOccurred("light");
  loadPower();
  loadPowerHistory();
}

function closePowerSheet() {
  document.getElementById("power-sheet").classList.remove("open");
  document.getElementById("power-backdrop").hidden = true;
}

document.getElementById("power-pill").onclick = openPowerSheet;
document.getElementById("power-backdrop").onclick = closePowerSheet;
