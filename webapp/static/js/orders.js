// Замовлення страв і панель «Приготували»

// ---------- Список замовлень ----------
function orderCard(o) {
  const li = el("li", "card order-card");
  const head = el("div", "card-head");
  const info = el("div");
  info.append(el("div", "card-type", o.incoming ? `Від: ${o.requester}` : `Для: ${o.cook}`));
  info.append(el("div", "card-title", o.title));
  head.append(info);
  const pillClass = o.status === "accepted" ? "good" : o.status === "new" ? "warn" : "muted";
  head.append(el("span", `pill ${pillClass}`, o.status_label));
  li.append(head);

  const meta = [o.when, fmtTime(o.created_at)].filter(Boolean).join(" · ");
  if (o.note) li.append(el("div", "card-body", "💬 " + o.note));
  li.append(el("div", "meta", meta));

  const actions = el("div", "order-actions");
  const button = (cls, text, handler) => {
    const b = el("button", cls, text);
    b.onclick = handler;
    actions.append(b);
  };
  if (o.incoming && o.status === "new") {
    button("primary", "✅ Приготую", () => setOrderStatus(o, "accepted"));
    button("secondary", "❌ Не вийде", () => setOrderStatus(o, "declined"));
  } else if (o.incoming && o.status === "accepted") {
    button("primary", "👨‍🍳 Готово", () => {
      if (o.recipe_id) openCookSheet(o.recipe_id, o.title, o.id);
      else setOrderStatus(o, "cooked");
    });
    button("secondary", "❌ Не вийде", () => setOrderStatus(o, "declined"));
  } else if (!o.incoming && (o.status === "new" || o.status === "accepted")) {
    button("secondary", "↩️ Скасувати", () => setOrderStatus(o, "cancelled"));
  }
  if (actions.childElementCount) li.append(actions);
  return li;
}

function renderOrders(data) {
  const list = document.getElementById("orders");
  list.innerHTML = "";
  document.getElementById("orders-count").textContent =
    data.incoming.filter(o => o.status === "new").length || "";
  const sections = [
    ["Мені замовили", data.incoming],
    ["Я замовив(ла)", data.outgoing],
    ["Історія", data.history],
  ];
  if (!data.incoming.length && !data.outgoing.length && !data.history.length) {
    list.append(emptyState("🍽", "Замовлень поки немає",
      "Відкрий рецепт і натисни «🍽 Замовити» або напиши боту «хочу сирники на вечерю»"));
    return;
  }
  for (const [title, rows] of sections) {
    if (!rows.length) continue;
    list.append(el("div", "section-head", title));
    for (const o of rows) list.append(orderCard(o));
  }
}

async function loadOrders() {
  try { renderOrders(await api("/api/orders")); }
  catch (e) { toast("Помилка: " + e.message); }
}

async function loadOrdersBadge() {
  try {
    const data = await api("/api/orders");
    document.getElementById("orders-count").textContent =
      data.incoming.filter(o => o.status === "new").length || "";
  } catch (e) { /* не критично */ }
}

async function setOrderStatus(o, status) {
  try {
    await api(`/api/orders/${o.id}/status`, { method: "POST", body: JSON.stringify({ status }) });
    tg.HapticFeedback?.notificationOccurred("success");
    loadOrders();
  } catch (e) { toast("Помилка: " + e.message); }
}

// ---------- Панель «Приготували» ----------
let cookContext = null;  // { recipeId, orderId }

async function openCookSheet(recipeId, title, orderId) {
  cookContext = { recipeId, orderId };
  document.getElementById("cook-title").textContent = `👨‍🍳 ${title}`;
  const list = document.getElementById("cook-list");
  list.innerHTML = "";
  const loading = el("div", "loading");
  loading.append(el("div", "spinner"));
  list.append(loading);
  document.getElementById("cook-backdrop").hidden = false;
  document.getElementById("cook-sheet").classList.add("open");

  try {
    const used = await api(`/api/recipes/${recipeId}/used-stock`);
    list.innerHTML = "";
    if (!used.length) {
      list.append(el("div", "recipe-note", "Зі складу на цю страву нічого не пішло — просто запишу, що приготували."));
    }
    for (const item of used) {
      const row = el("label", "cook-item");
      const cb = el("input", "check");
      cb.type = "checkbox";
      cb.value = item.id;
      const text = el("div", "row-text");
      text.append(el("span", "row-title", item.title));
      if (item.quantity) text.append(el("span", "row-meta", `було: ${item.quantity}`));
      row.append(cb, text);
      list.append(row);
    }
  } catch (e) {
    closeCookSheet();
    toast("Помилка: " + e.message);
  }
}

function closeCookSheet() {
  document.getElementById("cook-sheet").classList.remove("open");
  document.getElementById("cook-backdrop").hidden = true;
  cookContext = null;
}

document.getElementById("cook-backdrop").onclick = closeCookSheet;
document.getElementById("cook-done").onclick = async () => {
  if (!cookContext) return;
  const finished = [...document.querySelectorAll("#cook-list input:checked")].map(i => Number(i.value));
  const btn = document.getElementById("cook-done");
  btn.disabled = true;
  try {
    const res = await api(`/api/recipes/${cookContext.recipeId}/cooked`, {
      method: "POST",
      body: JSON.stringify({
        finished_ids: finished,
        to_cart: document.getElementById("cook-to-cart").checked,
        order_id: cookContext.orderId,
      }),
    });
    tg.HapticFeedback?.notificationOccurred("success");
    toast(res.finished.length ? `Смачного! Закінчилось: ${res.finished.join(", ")}` : "Смачного! 🍽");
    closeCookSheet();
    loadCart();
    loadKitchen();
  } catch (e) {
    toast("Помилка: " + e.message);
  } finally {
    btn.disabled = false;
  }
};
