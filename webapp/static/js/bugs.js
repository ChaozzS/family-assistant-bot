// Тимчасова вкладка «🐞 Баги»: швидко записати проблему і передати список Claude

let bugStatus = "open";
let bugSeverity = "major";
let bugImage = null;
const bugImageUrls = new Map();  // скріншоти вантажимо з авторизацією і кешуємо як blob

async function fetchAuthed(path) {
  const r = await fetch(path, { headers: { "X-Init-Data": tg.initData } });
  if (!r.ok) throw new Error(r.status);
  return r;
}

async function loadBugImage(id, img) {
  try {
    if (!bugImageUrls.has(id)) {
      const blob = await (await fetchAuthed(`/api/bugs/${id}/image`)).blob();
      bugImageUrls.set(id, URL.createObjectURL(blob));
    }
    img.src = bugImageUrls.get(id);
  } catch (e) { img.remove(); }
}

function bugContextText(ctx) {
  const parts = [];
  if (ctx.message) parts.push(["Повідомлення боту", `«${ctx.message}»`]);
  if (ctx.actions?.length) parts.push(["ШІ вирішив", ctx.actions.join("; ")]);
  if (ctx.reply) parts.push(["Відповідь бота", `«${ctx.reply}»`]);
  if (ctx.replied_to) parts.push(["Про повідомлення", `«${ctx.replied_to}»`]);
  return parts;
}

function bugCard(b) {
  const li = el("li", `card bug-card sev-${b.severity}`);
  const head = el("div", "card-head");
  const info = el("div");
  info.append(el("div", "card-type", `#${b.id} · ${b.severity_label}`));
  head.append(info);
  const pill = b.status === "in_progress" ? "good" : b.status === "fixed" ? "muted" : "warn";
  head.append(el("span", `pill ${pill}`, b.status_label));
  li.append(head);

  li.append(el("div", "bug-text", b.text));

  if (b.context) {
    const box = el("div", "bug-ctx");
    for (const [label, value] of bugContextText(b.context)) {
      const line = el("div");
      line.append(el("b", null, label + ": "), document.createTextNode(value));
      box.append(line);
    }
    if (box.childElementCount) li.append(box);
  }

  if (b.has_image) {
    const img = el("img", "bug-shot");
    img.alt = "Скріншот";
    li.append(img);
    loadBugImage(b.id, img);
  }

  li.append(el("div", "meta", `${b.mine ? "Ти" : b.author} · ${fmtTime(b.created_at)}`));

  const actions = el("div", "order-actions");
  const button = (cls, text, status) => {
    const btn = el("button", cls, text);
    btn.onclick = () => setBugStatus(b.id, status);
    actions.append(btn);
  };
  if (b.status === "open") button("secondary", "🔧 В роботі", "in_progress");
  if (b.status !== "fixed") button("primary", "✅ Виправлено", "fixed");
  else button("secondary", "↩️ Повернути", "open");
  actions.append(deleteButton(`баг #${b.id}`, async () => {
    await api(`/api/bugs/${b.id}`, { method: "DELETE" });
    loadBugs();
  }));
  li.append(actions);
  return li;
}

async function loadBugs() {
  try {
    const rows = await api(`/api/bugs?status=${bugStatus}`);
    if (bugStatus === "open") document.getElementById("bugs-count").textContent = rows.length || "";
    const list = document.getElementById("bug-list");
    list.innerHTML = "";
    if (!rows.length) {
      list.append(bugStatus === "open"
        ? emptyState("🎉", "Відкритих багів немає", "Записуй тут або командою /bug у боті")
        : emptyState("🐞", "Виправлених поки немає"));
      return;
    }
    for (const b of rows) list.append(bugCard(b));
  } catch (e) { toast("Помилка: " + e.message); }
}

async function loadBugsBadge() {
  try {
    const rows = await api("/api/bugs?status=open");
    document.getElementById("bugs-count").textContent = rows.length || "";
  } catch (e) { /* не критично */ }
}

async function setBugStatus(id, status) {
  try {
    await api(`/api/bugs/${id}/status`, { method: "POST", body: JSON.stringify({ status }) });
    tg.HapticFeedback?.notificationOccurred("success");
    loadBugs();
  } catch (e) { toast("Помилка: " + e.message); }
}

// ---------- Форма ----------
document.querySelectorAll("#bug-severity button").forEach(btn => {
  btn.onclick = () => {
    bugSeverity = btn.dataset.sev;
    document.querySelectorAll("#bug-severity button").forEach(b => b.classList.toggle("active", b === btn));
  };
});

function clearBugImage() {
  bugImage = null;
  document.getElementById("bug-preview").hidden = true;
  document.getElementById("bug-img").removeAttribute("src");
}

document.getElementById("bug-photo").onchange = async (ev) => {
  const file = ev.target.files[0];
  ev.target.value = "";
  if (!file) return;
  try {
    const dataUrl = await shrinkImage(file);  // з assistant.js: до 1280 px
    bugImage = dataUrl.split(",")[1];
    document.getElementById("bug-img").src = dataUrl;
    document.getElementById("bug-preview").hidden = false;
  } catch (e) { toast("Не вдалося відкрити зображення"); }
};
document.getElementById("bug-img-remove").onclick = clearBugImage;

document.getElementById("bug-form").onsubmit = async (ev) => {
  ev.preventDefault();
  const textarea = document.getElementById("bug-text");
  const text = textarea.value.trim();
  if (!text) { toast("Опиши, що сталося"); return; }
  const submit = ev.currentTarget.querySelector("button[type=submit]");
  submit.disabled = true;
  try {
    const bug = await api("/api/bugs", {
      method: "POST", body: JSON.stringify({ text, severity: bugSeverity, image_base64: bugImage }),
    });
    textarea.value = "";
    clearBugImage();
    tg.HapticFeedback?.notificationOccurred("success");
    toast(`Баг #${bug.id} записано` + (bug.context ? " з контекстом розмови" : ""));
    loadBugs();
  } catch (e) {
    toast("Помилка: " + e.message);
  } finally {
    submit.disabled = false;
  }
};

document.querySelectorAll("#bug-status-seg button").forEach(btn => {
  btn.onclick = () => {
    bugStatus = btn.dataset.status;
    document.querySelectorAll("#bug-status-seg button").forEach(b => b.classList.toggle("active", b === btn));
    tg.HapticFeedback?.selectionChanged();
    loadBugs();
  };
});

// ---------- Копіювання списку ----------
document.getElementById("bug-copy").onclick = async () => {
  try {
    const text = await (await fetchAuthed(`/api/bugs/export?status=${bugStatus}`)).text();
    try {
      await navigator.clipboard.writeText(text);
      tg.HapticFeedback?.notificationOccurred("success");
      toast("Скопійовано — встав у чат з Claude");
    } catch (e) {
      // Деякі версії Telegram не дають доступу до буфера: показуємо текст, щоб виділити вручну
      let area = document.getElementById("bug-export");
      if (!area) {
        area = el("textarea");
        area.id = "bug-export";
        area.readOnly = true;
        document.getElementById("bug-copy").after(area);
      }
      area.value = text;
      area.focus();
      area.select();
      toast("Виділи текст і скопіюй");
    }
  } catch (e) { toast("Помилка: " + e.message); }
};

// Перехід з панелі ✨: «Відповідь неправильна — записати баг»
function openBugTab(prefill) {
  document.querySelector('#main-tabs button[data-tab="bugs"]').click();
  const textarea = document.getElementById("bug-text");
  if (prefill && !textarea.value) textarea.value = prefill;
  setTimeout(() => { textarea.focus(); textarea.setSelectionRange(textarea.value.length, textarea.value.length); }, 100);
}
