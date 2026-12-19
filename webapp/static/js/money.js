// Вкладка «Гроші»: підсумки за місяць, ліміти за категоріями, регулярні платежі, операції

const MONTH_NAMES = ["Січень", "Лютий", "Березень", "Квітень", "Травень", "Червень", "Липень",
                     "Серпень", "Вересень", "Жовтень", "Листопад", "Грудень"];
const MONTH_GENITIVE = ["січня", "лютого", "березня", "квітня", "травня", "червня", "липня",
                        "серпня", "вересня", "жовтня", "листопада", "грудня"];
let moneyScope = "mine";
let moneyKind = "expense";
let moneyMonth = null;       // "YYYY-MM"; null = поточний місяць
let moneyToday = null;
let moneyCategories = null;
let editingTx = null;        // операція, яку зараз редагуємо
let editingCategory = null;  // категорія, для якої відкрито поле ліміту

function fmtMoney(cents) {
  const value = Math.abs(cents) / 100;
  const digits = Math.abs(cents) % 100 ? 2 : 0;  // 12 845,50 ₴, але 250 ₴
  return value.toLocaleString("uk-UA", { minimumFractionDigits: digits, maximumFractionDigits: 2 }) + " ₴";
}

function shiftMonth(month, delta) {
  const [y, m] = month.split("-").map(Number);
  const d = new Date(y, m - 1 + delta, 1);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
}

function shiftDay(iso, delta) {
  const d = new Date(iso + "T12:00:00");
  d.setDate(d.getDate() + delta);
  return d.toISOString().slice(0, 10);
}

function dayTitle(iso) {
  if (iso === moneyToday) return "Сьогодні";
  if (iso === shiftDay(moneyToday, -1)) return "Вчора";
  const d = new Date(iso + "T12:00:00");
  return d.toLocaleDateString("uk-UA", { day: "numeric", month: "long", weekday: "short" });
}

function fillMoneySelect(sel, items, selected) {
  sel.innerHTML = "";
  for (const c of items) {
    const o = el("option", null, `${c.icon} ${c.name}`);
    o.value = c.name;
    if (c.name === selected) o.selected = true;
    sel.append(o);
  }
}

function fillMoneyCategories(selected) {
  fillMoneySelect(document.getElementById("m-category"), moneyCategories[moneyKind], selected);
}

function setMoneyKind(kind) {
  moneyKind = kind;
  document.querySelectorAll("#money-kind button").forEach(b => b.classList.toggle("active", b.dataset.kind === kind));
  if (moneyCategories) fillMoneyCategories();
}

// ---------- Форма: додавання і редагування ----------
function openMoneyForm() {
  document.getElementById("money-form").hidden = false;
  document.getElementById("m-amount").focus();
}

function resetMoneyForm() {
  editingTx = null;
  document.getElementById("m-amount").value = "";
  document.getElementById("m-note").value = "";
  document.getElementById("m-shared").checked = false;
  document.getElementById("m-repeat").checked = false;
  document.getElementById("m-date").value = moneyToday || "";
  document.getElementById("m-form-title").hidden = true;
  document.getElementById("m-repeat-label").hidden = false;
  document.getElementById("m-cancel-edit").hidden = true;
  document.getElementById("m-submit").textContent = "Додати";
}

function startEdit(tx) {
  editingTx = tx;
  setMoneyKind(tx.kind);
  fillMoneyCategories(tx.category);
  document.getElementById("m-amount").value = String(tx.amount_cents / 100).replace(".", ",");
  document.getElementById("m-note").value = tx.note || "";
  document.getElementById("m-date").value = tx.date;
  document.getElementById("m-shared").checked = tx.shared;
  document.getElementById("m-form-title").hidden = false;
  document.getElementById("m-repeat-label").hidden = true;
  document.getElementById("m-cancel-edit").hidden = false;
  document.getElementById("m-submit").textContent = "Зберегти";
  openMoneyForm();
  document.getElementById("money-form").scrollIntoView({ behavior: "smooth", block: "center" });
}

function txActions(tx) {
  if (!tx.mine) { toast(`Це операція: ${tx.author}`); return; }
  tg.showPopup({
    title: `${tx.icon} ${tx.category}`,
    message: `${tx.kind === "expense" ? "−" : "+"}${fmtMoney(tx.amount_cents)}${tx.note ? " · " + tx.note : ""}`,
    buttons: [
      { id: "edit", type: "default", text: "✏️ Редагувати" },
      { id: "delete", type: "destructive", text: "Видалити" },
      { type: "cancel" },
    ],
  }, async (id) => {
    if (id === "edit") { startEdit(tx); return; }
    if (id !== "delete") return;
    try {
      await api(`/api/money/${tx.id}`, { method: "DELETE" });
      tg.HapticFeedback?.notificationOccurred("success");
      toast("Видалено");
      loadMoney();
    } catch (e) { toast("Помилка: " + e.message); }
  });
}

function itemsCount(n) {
  const last = n % 10, teen = n % 100 >= 11 && n % 100 <= 14;
  return `${n} ${!teen && last === 1 ? "товар" : !teen && last >= 2 && last <= 4 ? "товари" : "товарів"}`;
}

function txItems(tx, items) {
  const box = el("div", "tx-items");
  for (const item of items) {
    const line = el("div", "tx-item");
    line.append(el("span", null, item.name),
                el("span", "tx-item-price", item.price_cents ? fmtMoney(item.price_cents) : ""));
    box.append(line);
  }
  if (tx.mine) {
    const actions = el("button", "link-btn", "✏️ Редагувати або видалити");
    actions.onclick = () => txActions(tx);
    box.append(actions);
  }
  return box;
}

// ---------- Що купували: товари з чеків ----------
let purchaseGroup = null;   // вибрана група товарів; null — усі
let purchaseSearch = null;  // результати пошуку за весь час; null — показуємо місяць
let purchasesAll = false;   // «Показати всі» замість перших PURCHASES_SHOWN
const PURCHASES_SHOWN = 20;

function shortDay(iso) {
  const d = new Date(iso + "T12:00:00");
  return d.toLocaleDateString("uk-UA", { day: "numeric", month: "short" });
}

function purchaseRow(p) {
  const row = el("li", "tx purchase");
  const text = el("div", "row-text");
  text.append(el("span", "row-title", p.name));
  text.append(el("span", "row-meta", [shortDay(p.date), p.store].filter(Boolean).join(" · ")));
  row.append(el("span", "tx-icon", p.icon), text,
             el("span", "tx-amount", p.price_cents ? fmtMoney(p.price_cents) : ""));
  return row;
}

function renderPurchases() {
  const data = lastMoneyData;
  const groups = document.getElementById("p-groups");
  const list = document.getElementById("p-list");
  const note = document.getElementById("p-note");
  const more = document.getElementById("p-more");
  groups.innerHTML = list.innerHTML = "";
  more.hidden = true;

  if (purchaseSearch) {
    note.hidden = false;
    note.textContent = purchaseSearch.length
      ? `Знайдено за весь час: ${purchaseSearch.length}`
      : "У чеках такого не знайшов";
    for (const p of purchaseSearch) list.append(purchaseRow(p));
    return;
  }

  const max = Math.max(1, ...data.purchase_groups.map(g => g.amount_cents));
  for (const g of data.purchase_groups) {
    const row = el("li", "cat-row" + (purchaseGroup === g.group ? " selected" : ""));
    const line = el("div", "cat-line");
    line.append(el("span", null, `${g.icon} ${g.group}`),
                el("b", null, g.amount_cents ? fmtMoney(g.amount_cents) : `${g.count} шт`));
    const bar = el("div", "cat-bar");
    const fill = el("div");
    fill.style.width = `${Math.max(2, g.amount_cents / max * 100)}%`;
    bar.append(fill);
    row.append(line, bar);
    row.onclick = () => {
      purchaseGroup = purchaseGroup === g.group ? null : g.group;
      purchasesAll = false;
      tg.HapticFeedback?.selectionChanged();
      renderPurchases();
    };
    groups.append(row);
  }

  const rows = data.purchases.filter(p => !purchaseGroup || p.group === purchaseGroup);
  note.hidden = rows.length > 0;
  note.textContent = "Тут з'являться товари з чеків: надішли боту фото чека.";
  const shown = purchasesAll ? rows : rows.slice(0, PURCHASES_SHOWN);
  for (const p of shown) list.append(purchaseRow(p));
  if (shown.length < rows.length) {
    more.hidden = false;
    more.textContent = `Показати всі (${rows.length})`;
    more.onclick = () => { purchasesAll = true; renderPurchases(); };
  }
}

let purchaseTimer;
document.getElementById("p-search").addEventListener("input", (ev) => {
  clearTimeout(purchaseTimer);
  const q = ev.target.value.trim();
  purchaseTimer = setTimeout(async () => {
    if (q.length < 2) { purchaseSearch = null; renderPurchases(); return; }
    try {
      const params = new URLSearchParams({ q, scope: moneyScope });
      purchaseSearch = await api("/api/purchases?" + params);
      renderPurchases();
    } catch (e) { toast("Помилка: " + e.message); }
  }, 300);
});

// ---------- Ліміти за категоріями ----------
async function saveBudget(category, amountText) {
  const amount = amountText.trim() === "" ? 0 : parseAmount(amountText) ?? 0;
  try {
    await api("/api/money/budget", {
      method: "PUT", body: JSON.stringify({ category, amount, scope: moneyScope }),
    });
    tg.HapticFeedback?.notificationOccurred("success");
    toast(amount ? `Ліміт «${category}»: ${fmtMoney(Math.round(amount * 100))}` : `Ліміт «${category}» прибрано`);
    editingCategory = null;
    document.getElementById("budget-form").hidden = true;
    loadMoney();
  } catch (e) { toast("Помилка: " + e.message); }
}

function categoryRow(c, data, max) {
  const li = el("li", "cat-row");
  const over = c.budget_cents && c.amount_cents > c.budget_cents;
  if (over) li.classList.add("over");

  const line = el("div", "cat-line");
  const share = data.expense_cents ? Math.round(c.amount_cents / data.expense_cents * 100) : 0;
  const right = c.budget_cents
    ? `${fmtMoney(c.amount_cents)} з ${fmtMoney(c.budget_cents)}`
    : `${fmtMoney(c.amount_cents)} · ${share}%`;
  line.append(el("span", null, `${c.icon} ${c.category}`), el("b", null, right));

  const bar = el("div", "cat-bar");
  const fill = el("div");
  const ratio = c.budget_cents ? c.amount_cents / c.budget_cents : c.amount_cents / max;
  fill.style.width = `${Math.min(100, Math.max(3, ratio * 100))}%`;
  bar.append(fill);
  li.append(line, bar);

  if (c.budget_cents) {
    const left = c.budget_cents - c.amount_cents;
    li.append(el("div", "cat-limit", left >= 0
      ? `Залишилось ${fmtMoney(left)}`
      : `Перевищено на ${fmtMoney(-left)}`));
  }

  // Натискання відкриває поле ліміту для цієї категорії
  if (editingCategory === c.category) {
    const form = el("form", "cat-edit");
    const input = el("input");
    input.inputMode = "decimal";
    input.placeholder = "Ліміт на місяць, ₴ (порожньо — прибрати)";
    if (c.budget_cents) input.value = String(c.budget_cents / 100).replace(".", ",");
    const save = el("button", "primary", "OK");
    save.type = "submit";
    form.append(input, save);
    form.onclick = (ev) => ev.stopPropagation();
    form.onsubmit = (ev) => { ev.preventDefault(); saveBudget(c.category, input.value); };
    li.append(form);
    setTimeout(() => input.focus(), 50);
  }
  li.onclick = () => {
    editingCategory = editingCategory === c.category ? null : c.category;
    renderMoney(lastMoneyData);
  };
  return li;
}

// ---------- Регулярні платежі ----------
function recurringRow(r) {
  const row = el("div", "tx");
  const text = el("div", "row-text");
  text.append(el("span", "row-title", r.note || r.category));
  const meta = [r.note ? r.category : null, `щомісяця ${r.day}-го`, r.shared ? "👥 спільна" : null]
    .filter(Boolean).join(" · ");
  text.append(el("span", "row-meta", meta));
  const amount = el("span", `tx-amount ${r.kind === "expense" ? "neg" : "pos"}`,
    (r.kind === "expense" ? "−" : "+") + fmtMoney(r.amount_cents));
  row.append(el("span", "tx-icon", "🔁"), text, amount);
  if (r.mine) {
    row.append(deleteButton(`${r.note || r.category} щомісяця`, async () => {
      await api(`/api/money/recurring/${r.id}`, { method: "DELETE" });
      loadMoney();
    }));
  }
  return row;
}

// ---------- Відображення ----------
let lastMoneyData = null;

function renderMoney(data) {
  lastMoneyData = data;
  moneyToday = data.today;
  if (data.month !== moneyMonth) { purchaseGroup = null; purchasesAll = false; }
  moneyMonth = data.month;
  if (!moneyCategories) {
    moneyCategories = data.categories;
    fillMoneyCategories();
    fillMoneySelect(document.getElementById("b-category"), moneyCategories.expense);
    document.getElementById("m-date").value = data.today;
  }

  const [y, m] = data.month.split("-").map(Number);
  document.getElementById("month-label").textContent = `${MONTH_NAMES[m - 1]} ${y}`;
  document.getElementById("month-next").disabled = data.month >= data.today.slice(0, 7);

  // У картках округлюємо до гривні, щоб суми вміщались на вузькому екрані
  const whole = (cents) => fmtMoney(Math.round(cents / 100) * 100);
  document.getElementById("m-income").textContent = "+" + whole(data.income_cents);
  document.getElementById("m-expense").textContent = "−" + whole(data.expense_cents);
  const balance = document.getElementById("m-balance");
  balance.textContent = (data.balance_cents < 0 ? "−" : "") + whole(data.balance_cents);
  balance.className = data.balance_cents < 0 ? "neg" : "pos";

  // Порівняння з минулим місяцем
  const prevMonth = MONTH_GENITIVE[(m + 10) % 12];
  const compare = document.getElementById("m-compare");
  if (data.prev_expense_cents && data.expense_cents) {
    const diff = Math.round((data.expense_cents - data.prev_expense_cents) / data.prev_expense_cents * 100);
    compare.textContent = diff === 0
      ? `Витрати на рівні ${prevMonth} (${fmtMoney(data.prev_expense_cents)})`
      : `Витрати ${diff > 0 ? "▲" : "▼"} ${Math.abs(diff)}% до ${prevMonth} (${fmtMoney(data.prev_expense_cents)})`;
  } else {
    compare.textContent = data.prev_expense_cents ? `Минулого місяця витрачено ${fmtMoney(data.prev_expense_cents)}` : "";
  }

  // Категорії витрат з лімітами
  const cats = document.getElementById("m-cats");
  cats.innerHTML = "";
  const max = Math.max(1, ...data.by_category.map(c => c.amount_cents));
  for (const c of data.by_category) cats.append(categoryRow(c, data, max));
  renderPurchases();
  if (!data.by_category.length) {
    cats.append(el("div", "recipe-note", "Витрат цього місяця ще немає. «＋ Ліміт» задає місячний ліміт на категорію."));
  }

  // Регулярні
  const rec = document.getElementById("m-recurring");
  rec.innerHTML = "";
  document.getElementById("m-recurring-block").hidden = !data.recurring.length;
  for (const r of data.recurring) rec.append(recurringRow(r));

  // Операції по днях
  const list = document.getElementById("m-list");
  list.innerHTML = "";
  if (!data.transactions.length) {
    list.append(emptyState("💸", "Операцій за цей місяць немає",
      "Додай вручну або напиши боту: «кава 85», «зарплата 30000»"));
    return;
  }
  let lastDay = null;
  for (const tx of data.transactions) {
    if (tx.date !== lastDay) {
      lastDay = tx.date;
      list.append(el("div", "day-head", dayTitle(tx.date)));
    }
    const row = el("button", "tx");
    const text = el("div", "row-text");
    text.append(el("span", "row-title", tx.note || tx.category));
    const items = tx.items || [];
    const meta = [tx.note ? tx.category : null, items.length ? `🧾 ${itemsCount(items.length)}` : null,
                  tx.shared ? "👥 спільна" : null, tx.mine ? null : tx.author].filter(Boolean).join(" · ");
    if (meta) text.append(el("span", "row-meta", meta));
    const amount = el("span", `tx-amount ${tx.kind === "expense" ? "neg" : "pos"}`,
      (tx.kind === "expense" ? "−" : "+") + fmtMoney(tx.amount_cents));
    row.append(el("span", "tx-icon", tx.icon), text, amount);
    list.append(row);
    if (!items.length) { row.onclick = () => txActions(tx); continue; }
    // Чек: натискання розгортає товари, а дії — кнопкою під ними
    const details = txItems(tx, items);
    details.hidden = true;
    row.onclick = () => { details.hidden = !details.hidden; };
    list.append(details);
  }
}

async function loadMoney() {
  const params = new URLSearchParams({ scope: moneyScope });
  if (moneyMonth) params.set("month", moneyMonth);
  try { renderMoney(await api("/api/money?" + params)); }
  catch (e) { toast("Помилка: " + e.message); }
}

// ---------- Обробники ----------
document.querySelectorAll("#money-scope button").forEach(btn => {
  btn.onclick = () => {
    moneyScope = btn.dataset.scope;
    editingCategory = null;
    document.querySelectorAll("#money-scope button").forEach(b => b.classList.toggle("active", b === btn));
    tg.HapticFeedback?.selectionChanged();
    loadMoney();
  };
});
document.getElementById("month-prev").onclick = () => { moneyMonth = shiftMonth(moneyMonth, -1); loadMoney(); };
document.getElementById("month-next").onclick = () => { moneyMonth = shiftMonth(moneyMonth, 1); loadMoney(); };

document.getElementById("m-toggle-form").onclick = () => {
  const form = document.getElementById("money-form");
  if (form.hidden) { resetMoneyForm(); openMoneyForm(); }
  else { form.hidden = true; resetMoneyForm(); }
};
document.getElementById("m-cancel-edit").onclick = () => {
  resetMoneyForm();
  document.getElementById("money-form").hidden = true;
};

document.querySelectorAll("#money-kind button").forEach(btn => {
  btn.onclick = () => setMoneyKind(btn.dataset.kind);
});

document.getElementById("money-form").onsubmit = async (ev) => {
  ev.preventDefault();
  const amount = parseAmount(document.getElementById("m-amount").value);
  if (!amount) { toast("Вкажи суму"); return; }
  const body = {
    kind: moneyKind,
    amount,
    category: document.getElementById("m-category").value,
    note: document.getElementById("m-note").value.trim() || null,
    date: document.getElementById("m-date").value || null,
    shared: document.getElementById("m-shared").checked,
    repeat: !editingTx && document.getElementById("m-repeat").checked,
  };
  try {
    if (editingTx) {
      await api(`/api/money/${editingTx.id}`, { method: "PATCH", body: JSON.stringify(body) });
      toast("Збережено");
      document.getElementById("money-form").hidden = true;
    } else {
      await api("/api/money", { method: "POST", body: JSON.stringify(body) });
      toast(body.repeat ? "Додано і повторюватиметься щомісяця" : "Додано");
    }
    tg.HapticFeedback?.notificationOccurred("success");
    resetMoneyForm();
    loadMoney();
  } catch (e) { toast("Помилка: " + e.message); }
};

document.getElementById("m-budget-toggle").onclick = () => {
  const form = document.getElementById("budget-form");
  form.hidden = !form.hidden;
  if (!form.hidden) document.getElementById("b-amount").focus();
};
document.getElementById("budget-form").onsubmit = (ev) => {
  ev.preventDefault();
  saveBudget(document.getElementById("b-category").value, document.getElementById("b-amount").value);
  document.getElementById("b-amount").value = "";
};
