// Вкладка «Записи»

// ---------- Записи ----------
function renderTypeChips(types) {
  const row = document.getElementById("type-chips");
  for (const [value, label] of [["", "Усі"], ...Object.entries(types)]) {
    const chip = el("button", "chip", label);
    chip.dataset.value = value;
    if (value === typeFilter) chip.classList.add("active");
    chip.onclick = () => {
      typeFilter = value;
      row.querySelectorAll(".chip").forEach(c => c.classList.toggle("active", c.dataset.value === value));
      tg.HapticFeedback?.selectionChanged();
      loadItems();
    };
    row.append(chip);
  }
}

function fillSelect(id, values) {
  const sel = document.getElementById(id);
  for (const v of values) {
    const o = el("option", null, v);
    o.value = v;
    sel.append(o);
  }
}

async function loadMeta() {
  const meta = await api("/api/meta");
  renderTypeChips(meta.types);
  fillSelect("f-category", meta.categories);
  fillSelect("f-project", meta.projects);
  if (meta.is_admin) document.getElementById("admin-tab-btn").hidden = false;
  if (meta.show_bugs_tab) {
    document.getElementById("bugs-tab-btn").hidden = false;
    loadBugsBadge();
  }
}

function renderItems(items) {
  const list = document.getElementById("items");
  list.innerHTML = "";
  if (!items.length) {
    list.append(scope === "mine"
      ? emptyState("🔒", document.getElementById("items-search").value.trim()
          ? "Нічого не знайдено" : "Тут будуть твої особисті записи")
      : emptyState("👥", document.getElementById("items-search").value.trim()
          ? "Нічого не знайдено" : "Спільних записів поки немає"));
    return;
  }
  for (const it of items) {
    const li = el("li", "card");
    li.style.setProperty("--type-color", TYPE_COLORS[it.type] || "var(--accent)");

    const head = el("div", "card-head");
    const info = el("div");
    info.append(el("div", "card-type", it.type_label + (it.important ? "  ⭐" : "")));
    info.append(el("div", "card-title", it.title));

    const actions = el("div", "actions");
    // Для подій з датою ділимося через «Запропонувати» — так вона потрапляє і в календар партнера
    if (it.mine && !it.event) {
      const share = el("button", "icon-btn", it.shared ? "🔒" : "👥");
      share.setAttribute("aria-label", it.shared ? "Зробити моїм" : "Поділитися");
      share.onclick = async () => {
        try {
          const res = await api(`/api/items/${it.id}/visibility`, {
            method: "PATCH", body: JSON.stringify({ shared: !it.shared }),
          });
          tg.HapticFeedback?.notificationOccurred("success");
          toast(res.shared ? "Перенесено у «Спільне»" : "Перенесено у «Моє»");
          loadItems();
        } catch (e) { toast("Помилка: " + e.message); }
      };
      actions.append(share);
    }
    actions.append(deleteButton(it.title, async () => {
      await api(`/api/items/${it.id}`, { method: "DELETE" });
      loadItems();
    }));

    head.append(info, actions);
    li.append(head);

    if (it.past) li.classList.add("past");
    if (it.details) li.append(el("div", "card-details", it.details));
    if (it.body) li.append(el("div", "card-body", it.body));
    if (it.link) {
      const src = el("button", "link-small card-link", `🔗 ${it.source || "Відкрити посилання"}`);
      src.onclick = () => tg.openLink(it.link);
      li.append(src);
    } else if (it.source) {
      li.append(el("div", "card-source", `📨 ${it.source}`));
    }

    const tags = [it.category, it.project].filter(Boolean);
    if (tags.length) {
      const box = el("div", "tags");
      for (const t of tags) box.append(el("span", "tag", t));
      li.append(box);
    }
    if (it.event && !it.past) li.append(eventBlock(it));
    li.append(el("div", "meta", whoWhen(it)));
    list.append(li);
  }
}

// ---------- Події: хто йде, календар, пропозиція партнеру ----------
const EVENT_STATUS = { going: "йде", invited: "запрошено", declined: "не йде" };

function eventBlock(it) {
  const ev = it.event;
  const box = el("div", "event-block");
  const who = [];
  if (ev.me === "going") who.push(ev.muted ? "Ти йдеш · 🔕" : "Ти йдеш");
  else if (ev.me === "invited") who.push("Тебе запросили");
  else if (ev.me === "declined") who.push("Ти не йдеш");
  if (ev.partner_name && ev.partner) who.push(`${ev.partner_name}: ${EVENT_STATUS[ev.partner]}`);
  if (who.length) box.append(el("div", "event-who", who.join(" · ")));

  const row = el("div", "event-actions");
  const button = (cls, text, handler) => {
    const b = el("button", cls, text);
    b.onclick = handler;
    row.append(b);
  };
  if (ev.me === "going") {
    button("secondary", "📅 В календар", () => tg.openLink(ev.add_url));
  } else {
    button("primary", ev.me === "invited" ? "✅ Йду теж" : "✅ Йду", () => respondEvent(it, true));
  }
  if (ev.partner_name && ev.partner !== "going" && ev.partner !== "invited") {
    button("secondary", `👥 Запропонувати: ${ev.partner_name}`, () => inviteEvent(it));
  }
  if (ev.me === "going") button("link-small", "Не йду", () => respondEvent(it, false));
  if (ev.me === "invited") button("secondary", "❌ Не цього разу", () => respondEvent(it, false));
  if (ev.maps_url) button("link-small", "🗺 Маршрут", () => tg.openLink(ev.maps_url));
  box.append(row);
  return box;
}

async function inviteEvent(it) {
  try {
    const res = await api(`/api/events/${it.id}/invite`, { method: "POST" });
    tg.HapticFeedback?.notificationOccurred("success");
    toast(res.status === "already_going" ? `${res.partner} вже йде 💛` : `Запропоновано: ${res.partner}`);
    loadItems();
  } catch (e) { toast("Помилка: " + e.message); }
}

async function respondEvent(it, going) {
  try {
    await api(`/api/events/${it.id}/respond`, { method: "POST", body: JSON.stringify({ going }) });
    tg.HapticFeedback?.notificationOccurred("success");
    toast(going ? "Додано в твій календар і нагадування" : "Прибрано з твого календаря");
    loadItems();
  } catch (e) { toast("Помилка: " + e.message); }
}

async function openCalendarSubscription() {
  try {
    const res = await api("/api/calendar");
    tg.openLink(res.subscribe_url);
  } catch (e) { toast("Помилка: " + e.message); }
}

async function loadItems() {
  document.getElementById("calendar-sub").hidden = typeFilter !== "event";
  const params = new URLSearchParams({ scope });
  const query = document.getElementById("items-search").value.trim();
  if (query) params.set("q", query);
  if (typeFilter) params.set("type", typeFilter);
  const category = document.getElementById("f-category").value;
  const project = document.getElementById("f-project").value;
  if (category) params.set("category", category);
  if (project) params.set("project", project);
  if (importantOnly) params.set("important", "true");
  try { renderItems(await api("/api/items?" + params)); }
  catch (e) { toast("Помилка: " + e.message); }
}

// Пошук: чекаємо паузу в наборі, щоб не смикати сервер на кожну літеру
let itemsSearchTimer;
document.getElementById("items-search").oninput = () => {
  clearTimeout(itemsSearchTimer);
  itemsSearchTimer = setTimeout(loadItems, 300);
};

document.getElementById("f-category").onchange = loadItems;
document.getElementById("f-project").onchange = loadItems;
document.getElementById("f-important").onclick = (ev) => {
  importantOnly = !importantOnly;
  ev.currentTarget.classList.toggle("active", importantOnly);
  tg.HapticFeedback?.selectionChanged();
  loadItems();
};

document.querySelectorAll("#scope button").forEach(btn => {
  btn.onclick = () => {
    scope = btn.dataset.scope;
    document.querySelectorAll("#scope button").forEach(b => b.classList.toggle("active", b === btn));
    tg.HapticFeedback?.selectionChanged();
    loadItems();
  };
});

document.getElementById("calendar-sub").onclick = openCalendarSubscription;
