// Вкладка «Покупки»

// ---------- Покупки ----------
function renderCart(items) {
  const list = document.getElementById("cart");
  list.innerHTML = "";
  document.getElementById("cart-count").textContent = items.filter(i => !i.done).length || "";
  document.getElementById("clear").hidden = !items.some(i => i.done);
  document.getElementById("cart-expense").hidden = !items.some(i => i.done);

  if (!items.length) {
    list.append(emptyState("🛒", "Список покупок порожній"));
    return;
  }
  for (const it of items) {
    const li = el("li", "row");
    if (it.done) li.classList.add("done");
    if (it.id === highlightId) li.classList.add("flash");

    const cb = el("input", "check");
    cb.type = "checkbox";
    cb.checked = it.done;
    cb.onchange = async () => {
      tg.HapticFeedback?.impactOccurred("light");
      try {
        await api(`/api/cart/${it.id}`, { method: "PATCH", body: JSON.stringify({ done: cb.checked }) });
        if (cb.checked) toast(`«${it.title}» → на склад`);
      } catch (e) { toast("Помилка: " + e.message); }
      loadCart();
    };

    const text = el("div", "row-text");
    text.append(el("span", "row-title", it.title), el("span", "row-meta", whoWhen(it)));

    const label = el("label");
    label.append(cb, text);
    if (it.quantity) label.append(el("span", "qty", it.quantity));
    li.append(label);
    list.append(li);
  }
  highlightId = null;
}

async function loadCart() {
  try { renderCart(await api("/api/cart")); }
  catch (e) { toast("Помилка: " + e.message); }
}

document.getElementById("add-cart").onsubmit = async (ev) => {
  ev.preventDefault();
  const input = document.getElementById("cart-title");
  const title = input.value.trim();
  if (!title) return;
  input.value = "";
  try {
    reportAdd(await api("/api/cart", { method: "POST", body: JSON.stringify({ title }) }), "в покупках");
    loadCart();
  } catch (e) { toast("Помилка: " + e.message); }
};

function parseAmount(text) {
  const value = parseFloat(String(text).replace(/\s/g, "").replace(",", "."));
  return value > 0 ? value : null;
}

document.getElementById("cart-expense").onsubmit = async (ev) => {
  ev.preventDefault();
  const input = document.getElementById("ce-amount");
  const amount = parseAmount(input.value);
  if (!amount) { toast("Вкажи суму"); return; }
  try {
    const tx = await api("/api/cart/expense", { method: "POST", body: JSON.stringify({ amount }) });
    input.value = "";
    input.blur();
    tg.HapticFeedback?.notificationOccurred("success");
    toast(`Записано: −${fmtMoney(tx.amount_cents)} · куплене прибрано`);
    loadCart();
  } catch (e) { toast("Помилка: " + e.message); }
};

document.getElementById("clear").onclick = async () => {
  await api("/api/cart/clear-done", { method: "POST" });
  loadCart();
};
