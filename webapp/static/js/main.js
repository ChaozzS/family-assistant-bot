// Головні вкладки і запуск. Підключається останнім.

// ---------- Головні вкладки ----------
const LOADERS = { cart: loadCart, kitchen: loadKitchen, money: loadMoney, items: loadItems, bugs: loadBugs,
                  admin: loadAdmin };

function refresh() {
  LOADERS[currentTab]();
}

document.querySelectorAll("#main-tabs button").forEach(btn => {
  btn.onclick = () => {
    currentTab = btn.dataset.tab;
    document.querySelectorAll("#main-tabs button").forEach(b => b.classList.toggle("active", b === btn));
    for (const name of Object.keys(LOADERS)) {
      document.getElementById(`tab-${name}`).hidden = name !== currentTab;
    }
    tg.HapticFeedback?.selectionChanged();
    refresh();
  };
});

api("/api/me").then(u => {
  myName = u.first_name;
  document.getElementById("hello").textContent = `Привіт, ${u.first_name} 👋`;
  loadCart();
}).catch(e => toast("Помилка: " + e.message));
loadMeta().catch(e => toast("Помилка: " + e.message));
function autoRefresh() {
  // Книга рецептів велика і не змінюється сама, тож її не оновлюємо автоматично
  if (currentTab === "kitchen" && kitchenSub === "recipes") return;
  if (currentTab === "bugs") return;  // не перебиваємо набір тексту
  if (currentTab === "admin") return;  // журнал і git не смикаємо щопівхвилини
  refresh();
}

// Згорнутий застосунок нічого не питає: сервер (ноутбук від станції) не працює даремно
setInterval(() => { if (!document.hidden) autoRefresh(); }, 15000);

// Світло оновлюємо окремо від вкладок: плашка видна завжди
loadPower();
setInterval(() => { if (!document.hidden) loadPower(); }, 60000);

// Повернулись у застосунок — одразу свіжі дані, не чекаючи таймера
document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  autoRefresh();
  loadPower();
});
