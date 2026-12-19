// Вкладка «Кухня»: склад, рецепти, перемикач

// ---------- Склад ----------
function renderStock(items) {
  const list = document.getElementById("stock");
  list.innerHTML = "";
  if (!items.length) {
    list.append(emptyState("🏠", "Склад порожній", "Куплене з покупок потрапляє сюди автоматично"));
    return;
  }
  for (const it of items) {
    const li = el("li", "row");
    if (it.id === highlightId) li.classList.add("flash");
    const line = el("div", "line");

    const text = el("div", "row-text");
    text.append(el("span", "row-title", it.title), el("span", "row-meta", whoWhen(it)));
    line.append(text);
    if (it.quantity) line.append(el("span", "qty", it.quantity));

    const toCart = el("button", "icon-btn", "🛒");
    toCart.setAttribute("aria-label", "Закінчилось, додати в покупки");
    toCart.onclick = async () => {
      try {
        const res = await api(`/api/stock/${it.id}/to-cart`, { method: "POST" });
        tg.HapticFeedback?.notificationOccurred("success");
        toast(res.status === "exists" ? `«${it.title}» прибрано, в покупках вже є` : `«${it.title}» → у покупки`);
        loadStock();
      } catch (e) { toast("Помилка: " + e.message); }
    };

    const del = deleteButton(it.title, async () => {
      await api(`/api/items/${it.id}`, { method: "DELETE" });
      loadStock();
    });

    line.append(toCart, del);
    li.append(line);
    list.append(li);
  }
  highlightId = null;
}

async function loadStock() {
  try { renderStock(await api("/api/stock")); }
  catch (e) { toast("Помилка: " + e.message); }
}

document.getElementById("add-stock").onsubmit = async (ev) => {
  ev.preventDefault();
  const input = document.getElementById("stock-title");
  const title = input.value.trim();
  if (!title) return;
  input.value = "";
  try {
    reportAdd(await api("/api/stock", { method: "POST", body: JSON.stringify({ title }) }), "на складі");
    loadStock();
  } catch (e) { toast("Помилка: " + e.message); }
};

// ---------- Рецепти ----------
let savedRecipes = [];
let ideas = [];
let stockMode = false;
let recipeCategory = "";       // "" = усі, "__mine" = додані вами
const recipeDetails = new Map();  // повні рецепти, довантажені при розгортанні
const MAX_MISSING = 2;  // «підходить», якщо бракує не більше двох продуктів

function recipeCard(r, key, actionsFor) {
  const li = el("li", "card recipe");
  if (key.startsWith("idea")) li.classList.add("idea");

  // Шапка: натискання розкриває рецепт
  const head = el("button", "recipe-head");
  const text = el("div", "row-text");
  text.append(el("span", "recipe-title", r.title));
  const sub = [];
  if (r.category) sub.push(r.category);
  if (r.time_minutes) sub.push(`⏱ ${r.time_minutes} хв`);
  if (r.servings) sub.push(`👥 ${r.servings}`);
  if (r.created_at) sub.push(whoWhen(r));
  if (sub.length) text.append(el("span", "recipe-sub", sub.join(" · ")));
  head.append(text);

  if (r.total_count) {
    head.append(r.missing_count
      ? el("span", "pill warn", `Бракує ${r.missing_count} з ${r.total_count}`)
      : el("span", "pill good", "✓ Є все"));
  }
  const chev = el("span", "chevron");
  chev.innerHTML = CHEVRON_ICON;
  head.append(chev);
  li.append(head);

  const body = el("div", "recipe-body");
  li.append(body);

  async function open() {
    li.classList.add("open");
    if (body.childElementCount) return;
    // Ідеї від ШІ вже містять усе; збережені рецепти довантажуємо
    let full = r.steps ? r : recipeDetails.get(r.id);
    if (!full) {
      const loading = el("div", "loading");
      loading.append(el("div", "spinner"));
      body.append(loading);
      try {
        full = await api(`/api/recipes/${r.id}`);
        recipeDetails.set(r.id, full);
      } catch (e) {
        body.innerHTML = "";
        li.classList.remove("open");
        openRecipes.delete(key);
        toast("Помилка: " + e.message);
        return;
      }
      body.innerHTML = "";
    }
    fillRecipeBody(body, full, actionsFor);
  }

  head.onclick = () => {
    tg.HapticFeedback?.selectionChanged();
    if (li.classList.contains("open")) {
      li.classList.remove("open");
      openRecipes.delete(key);
    } else {
      openRecipes.add(key);
      open();
    }
  };
  if (openRecipes.has(key)) open();
  return li;
}

function fillRecipeBody(body, r, actionsFor) {
  if (r.body) body.append(el("div", "card-body", r.body));

  if (r.ingredients.length) {
    body.append(el("h4", null, "Інгредієнти"));
    const ul = el("ul");
    for (const ing of r.ingredients) {
      const state = ing.have ? (ing.staple ? "staple" : "have") : (ing.optional ? "optional" : "miss");
      const marks = { have: "✓", miss: "✕", staple: "•", optional: "○" };
      const row = el("li", `ing ${state}`);
      row.append(el("span", `ing-mark ${state}`, marks[state]), el("span", "ing-name", ing.name));
      const amount = [ing.amount, ing.optional ? "за бажанням" : null].filter(Boolean).join(" · ");
      if (amount) row.append(el("span", "ing-amount", amount));
      ul.append(row);
    }
    body.append(ul);
  }

  if (r.uses_recipes?.length) {
    body.append(el("div", "recipe-note", "Також знадобиться: " + r.uses_recipes.join(", ")));
  }

  if (r.steps.length) {
    body.append(el("h4", null, "Приготування"));
    const ol = el("ol", "steps");
    for (const step of r.steps) ol.append(el("li", null, step));
    body.append(ol);
  }

  if (r.source_full) body.append(el("div", "recipe-note", "📚 " + r.source_full));

  const actions = el("div", "recipe-actions");
  actionsFor(r, actions);
  body.append(actions);
}

function savedActions(r, actions) {
  if (r.missing_count) {
    const add = el("button", "primary", `🛒 Додати відсутнє (${r.missing_count})`);
    add.onclick = async () => {
      try {
        const res = await api(`/api/recipes/${r.id}/add-missing`, { method: "POST" });
        tg.HapticFeedback?.notificationOccurred("success");
        toast(res.added.length ? `У покупки: ${res.added.join(", ")}` : "Усе відсутнє вже є в покупках");
        loadCart();  // оновить лічильник на вкладці
        loadRecipes();
      } catch (e) { toast("Помилка: " + e.message); }
    };
    actions.append(add);
  } else if (r.total_count) {
    actions.append(el("div", "all-good", "Можна готувати 👨‍🍳"));
  }
  actions.append(deleteButton(r.title, async () => {
    await api(`/api/items/${r.id}`, { method: "DELETE" });
    openRecipes.delete(`saved-${r.id}`);
    loadRecipes();
  }));

  // Другий ряд: замовити партнеру / записати, що приготували
  const row2 = el("div", "recipe-actions2");
  const order = el("button", "secondary", "🍽 Замовити");
  const cooked = el("button", "secondary", "👨‍🍳 Приготували");
  order.onclick = () => showOrderForm(r, row2);
  cooked.onclick = () => openCookSheet(r.id, r.title, null);
  row2.append(order, cooked);
  // actions ще не вставлено в картку, тож додаємо ряд одразу після вставки
  queueMicrotask(() => actions.after(row2));
}

function showOrderForm(r, row) {
  if (row.nextElementSibling?.classList.contains("order-form")) return;
  const form = el("form", "order-form");
  const when = el("input");
  when.placeholder = "Коли? Напр.: на вечерю, завтра";
  when.maxLength = 100;
  const note = el("input");
  note.placeholder = "Побажання (необов'язково)";
  note.maxLength = 300;
  const send = el("button", "primary", "Надіслати замовлення");
  send.type = "submit";
  form.append(when, note, send);
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    send.disabled = true;
    try {
      const o = await api("/api/orders", {
        method: "POST",
        body: JSON.stringify({ recipe_id: r.id, when: when.value.trim() || null, note: note.value.trim() || null }),
      });
      tg.HapticFeedback?.notificationOccurred("success");
      toast(`Замовлення надіслано: ${o.cook}`);
      form.remove();
    } catch (e) {
      send.disabled = false;
      toast("Помилка: " + e.message);
    }
  };
  row.after(form);
  when.focus();
}

function ideaActions(index) {
  return (r, actions) => {
    const save = el("button", "primary", "💾 Зберегти рецепт");
    save.onclick = async () => {
      save.disabled = true;
      try {
        const res = await api("/api/recipes", {
          method: "POST",
          body: JSON.stringify({
            title: r.title, body: r.body, steps: r.steps,
            time_minutes: r.time_minutes, servings: r.servings,
            ingredients: r.ingredients.map(i => ({ name: i.name, amount: i.amount, staple: i.staple })),
          }),
        });
        tg.HapticFeedback?.notificationOccurred("success");
        toast(res.status === "exists" ? `«${r.title}» вже є в рецептах` : `«${r.title}» збережено`);
        ideas.splice(index, 1);
        openRecipes.delete(`idea-${index}`);
        renderIdeas();
        loadRecipes();
      } catch (e) {
        save.disabled = false;
        toast("Помилка: " + e.message);
      }
    };
    actions.append(save);
  };
}

function renderIdeas() {
  const list = document.getElementById("ideas");
  list.innerHTML = "";
  document.getElementById("ideas-block").hidden = !ideas.length;
  ideas.forEach((r, i) => list.append(recipeCard(r, `idea-${i}`, ideaActions(i))));
}

// Основа слова без закінчення, як у боті: «яйця» -> «яйц», «куркою» -> «курк», «борщ» -> «борщ»
const ENDINGS = ["ями", "ами", "ові", "еві", "ого", "ому", "ими", "ій", "ий", "ої", "ою", "ею", "ям", "ам",
                 "ах", "ях", "ів", "ей", "ем", "ом", "і", "и", "а", "я", "у", "ю", "е", "о", "ь", "й", "ы"];
// Службові слова не несуть змісту: «тост з авокадо та лососем» шукається як «тост авокадо лосось»
const STOPWORDS = new Set(["з", "із", "зі", "та", "і", "й", "а", "або", "в", "у", "на", "до", "для", "без",
  "по", "під", "від", "що", "як", "це", "рецепт", "рецепти", "страва", "страву", "и", "с", "со"]);
function wordStem(word) {
  word = word.replace("ё", "е");
  for (const ending of ENDINGS) {
    if (word.endsWith(ending) && word.length - ending.length >= 3) return word.slice(0, -ending.length);
  }
  return word;
}

function words(text) {
  return text.toLocaleLowerCase("uk").match(/[a-zа-яіїєґё'0-9]+/g) || [];
}

function queryStems(query) {
  return words(query).filter(w => w.length >= 2 && !STOPWORDS.has(w)).map(wordStem);
}

// Скільки слів запиту знайшлося в рецепті: усього і саме в назві
function recipeHits(r, stems) {
  const names = r.ingredient_names || r.ingredients.map(i => i.name);
  const titleWords = words(r.title);
  const all = titleWords.concat(words([r.category || "", ...(r.tags || []), ...names].join(" ")));
  const has = (list, stem) => list.some(w => w.startsWith(stem));
  return {
    hits: stems.filter(s => has(all, s)).length,
    titleHits: stems.filter(s => has(titleWords, s)).length,
  };
}

function filteredRecipes() {
  const query = document.getElementById("recipe-search").value.trim();
  const stems = queryStems(query);
  let pool = savedRecipes;
  if (recipeCategory === "__mine") pool = pool.filter(r => !r.catalog);
  else if (recipeCategory) pool = pool.filter(r => r.category === recipeCategory);

  let shown = pool;
  let partial = false;
  if (stems.length) {
    const scored = pool.map(r => ({ r, ...recipeHits(r, stems) })).filter(x => x.hits);
    let picked = scored.filter(x => x.hits === stems.length);
    if (!picked.length) {
      // Точних збігів немає: показуємо схожі — збіглась більшість слів, і хоча б одне в назві
      const need = Math.floor(stems.length / 2) + 1;
      picked = scored.filter(x => x.hits >= need && x.titleHits > 0);
      partial = picked.length > 0;
    }
    picked.sort((a, b) => b.hits - a.hits || b.titleHits - a.titleHits || a.r.missing_count - b.r.missing_count);
    shown = picked.map(x => x.r);
  }
  if (stockMode) {
    shown = shown
      .filter(r => r.total_count && r.missing_count <= MAX_MISSING)
      .sort((a, b) => a.missing_count - b.missing_count);
  }
  return { query, shown, partial };
}

function aiOffer(query) {
  const box = el("div", "ai-offer");
  const what = [query ? `«${query}»` : null, stockMode ? "з того, що є вдома" : null].filter(Boolean).join(", ");
  box.append(el("p", null, what
    ? `У базі немає рецептів: ${what}. Можу підібрати нові через ШІ.`
    : "Можу підібрати нові рецепти через ШІ."));
  const btn = el("button", "primary", "✨ Підібрати через ШІ");
  btn.onclick = () => askAiDiscover(query, btn);
  box.append(btn);
  return box;
}

function askAiDiscover(query, btn) {
  const what = [query ? `за запитом «${query}»` : null, stockMode ? "з того, що є вдома" : null]
    .filter(Boolean).join(" ");
  tg.showConfirm(
    `Підібрати рецепти ${what || "через ШІ"}?\n\n💰 Це платний запит до ШІ (≈ $0.01).`,
    (ok) => { if (ok) discover(query, stockMode, btn); },
  );
}

function renderRecipes() {
  const list = document.getElementById("recipes");
  const { query, shown, partial } = filteredRecipes();
  const head = document.getElementById("recipes-head");
  if (partial) head.textContent = `Точного збігу немає. Схожі (${shown.length})`;
  else if (stockMode) head.textContent = `Можна приготувати (${shown.length})`;
  else if (query || recipeCategory) head.textContent = `Знайдено (${shown.length})`;
  else head.textContent = savedRecipes.length ? `Усі рецепти (${savedRecipes.length})` : "Рецепти";

  list.innerHTML = "";
  if (!shown.length) {
    if (!savedRecipes.length) {
      list.append(emptyState("🍳", "Рецептів ще немає", "Надішли рецепт через ✨ або бота"));
    } else {
      list.append(emptyState("🔎", "Підходящих рецептів у базі немає",
        stockMode ? `Шукав ті, де бракує не більше ${MAX_MISSING} продуктів` : null));
    }
    // ШІ пропонуємо лише тоді, коли в базі нічого не знайшлося
    if (!ideas.length) list.append(aiOffer(query));
    return;
  }
  for (const r of shown) list.append(recipeCard(r, `saved-${r.id}`, savedActions));
  // Серед схожих потрібної страви може не бути — залишаємо можливість підібрати через ШІ
  if (partial && !ideas.length) list.append(aiOffer(query));
}

const CATEGORY_ORDER = ["Сніданок", "Суп", "Основна страва", "Гарнір", "Салат", "Закуска",
                        "Соус", "Випічка", "Десерт", "Напій"];

function renderCategoryChips() {
  const row = document.getElementById("recipe-cats");
  const present = new Set(savedRecipes.map(r => r.category).filter(Boolean));
  const cats = [...CATEGORY_ORDER.filter(c => present.has(c)),
                ...[...present].filter(c => !CATEGORY_ORDER.includes(c))];
  const options = [["", "Усі"], ...cats.map(c => [c, c])];
  if (savedRecipes.some(r => !r.catalog)) options.push(["__mine", "⭐ Додані нами"]);
  row.innerHTML = "";
  for (const [value, label] of options) {
    const chip = el("button", "chip", label);
    if (value === recipeCategory) chip.classList.add("active");
    chip.onclick = () => {
      recipeCategory = value;
      tg.HapticFeedback?.selectionChanged();
      renderCategoryChips();
      renderRecipes();
    };
    row.append(chip);
  }
}

async function loadRecipes() {
  try {
    savedRecipes = await api("/api/recipes");
    recipeDetails.clear();  // склад міг змінитись: позначки «є / бракує» треба перерахувати
    renderCategoryChips();
    renderRecipes();
  } catch (e) { toast("Помилка: " + e.message); }
}

document.getElementById("recipe-search").oninput = renderRecipes;

async function discover(query, useStock, btn) {
  const block = document.getElementById("ideas-block");
  const list = document.getElementById("ideas");
  if (btn) btn.disabled = true;
  block.hidden = false;
  list.innerHTML = "";
  const loading = el("div", "loading");
  loading.append(el("div", "spinner"), el("span", null, "Підбираю рецепти… до 20 секунд"));
  list.append(loading);
  block.scrollIntoView({ behavior: "smooth", block: "start" });
  try {
    ideas = await api("/api/recipes/discover", {
      method: "POST", body: JSON.stringify({ query, use_stock: useStock }),
    });
    [...openRecipes].filter(k => k.startsWith("idea")).forEach(k => openRecipes.delete(k));
    tg.HapticFeedback?.notificationOccurred("success");
    renderIdeas();
    renderRecipes();
    if (!ideas.length) toast("Нічого не придумалось, спробуй інакше");
  } catch (e) {
    block.hidden = true;
    toast("Помилка: " + e.message);
  } finally {
    if (btn) btn.disabled = false;
  }
}

document.getElementById("stock-mode").onclick = (ev) => {
  stockMode = !stockMode;
  ev.currentTarget.classList.toggle("active", stockMode);
  tg.HapticFeedback?.selectionChanged();
  renderRecipes();
};
document.getElementById("ideas-close").onclick = () => {
  ideas = [];
  renderIdeas();
  renderRecipes();
};


// ---------- Кухня: рецепти / склад ----------
let kitchenSub = "recipes";

const KITCHEN_LOADERS = { recipes: () => loadRecipes(), stock: () => loadStock(), orders: () => loadOrders() };

function loadKitchen() {
  KITCHEN_LOADERS[kitchenSub]();
  if (kitchenSub !== "orders") loadOrdersBadge();
}

document.querySelectorAll("#kitchen-seg button").forEach(btn => {
  btn.onclick = () => {
    kitchenSub = btn.dataset.sub;
    document.querySelectorAll("#kitchen-seg button").forEach(b => b.classList.toggle("active", b === btn));
    for (const name of Object.keys(KITCHEN_LOADERS)) {
      document.getElementById(`sub-${name}`).hidden = name !== kitchenSub;
    }
    tg.HapticFeedback?.selectionChanged();
    loadKitchen();
  };
});
