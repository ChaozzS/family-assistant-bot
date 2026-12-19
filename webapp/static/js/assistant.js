// Кнопка ✨: помічник, як чат з ботом

// ---------- Помічник ----------
const ASK_EXAMPLES = ["купити молоко і хліб", "вдома є яйця і сир", "закінчилась кава", "що приготувати?"];
let lastLogId = null;

async function loadUsage() {
  try {
    const u = await api("/api/usage");
    const left = Math.max(0, u.daily_limit - u.spent_today) / 1e6;
    document.getElementById("ask-usage").textContent =
      `🤖 Ліміт ШІ на сьогодні: залишилось $${left.toFixed(3)} з $${(u.daily_limit / 1e6).toFixed(3)}`;
  } catch (e) { /* не критично */ }
}

function openSheet() {
  loadUsage();
  document.getElementById("sheet-backdrop").hidden = false;
  document.getElementById("sheet").classList.add("open");
  setTimeout(() => document.getElementById("ask").focus(), 250);
}

function closeSheet() {
  document.getElementById("sheet").classList.remove("open");
  document.getElementById("sheet-backdrop").hidden = true;
  document.getElementById("ask").blur();
}

for (const example of ASK_EXAMPLES) {
  const chip = el("button", "chip", example);
  chip.onclick = () => {
    const ask = document.getElementById("ask");
    ask.value = example;
    ask.focus();
  };
  document.getElementById("ask-examples").append(chip);
}

// Фото зменшуємо прямо в телефоні: менше трафіку і менше токенів ШІ
let askImage = null;

async function shrinkImage(file, maxSide = 1280) {
  const url = URL.createObjectURL(file);
  try {
    const img = await new Promise((resolve, reject) => {
      const i = new Image();
      i.onload = () => resolve(i);
      i.onerror = reject;
      i.src = url;
    });
    const scale = Math.min(1, maxSide / Math.max(img.width, img.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(img.width * scale);
    canvas.height = Math.round(img.height * scale);
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#fff";  // прозорий PNG інакше стане чорним
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL("image/jpeg", 0.85);
  } finally {
    URL.revokeObjectURL(url);
  }
}

function clearAskImage() {
  askImage = null;
  document.getElementById("ask-preview").hidden = true;
  document.getElementById("ask-img").removeAttribute("src");
}

document.getElementById("ask-photo").onchange = async (ev) => {
  const file = ev.target.files[0];
  ev.target.value = "";
  if (!file) return;
  try {
    const dataUrl = await shrinkImage(file);
    askImage = dataUrl.split(",")[1];
    document.getElementById("ask-img").src = dataUrl;
    document.getElementById("ask-preview").hidden = false;
  } catch (e) {
    toast("Не вдалося відкрити зображення");
  }
};
document.getElementById("ask-img-remove").onclick = clearAskImage;

async function sendAsk() {
  const ask = document.getElementById("ask");
  const text = ask.value.trim();
  if (!text && !askImage) return;
  const send = document.getElementById("ask-send");
  send.disabled = true;
  send.textContent = "Думаю…";
  try {
    const res = await api("/api/assistant", {
      method: "POST", body: JSON.stringify({ text, image_base64: askImage }),
    });
    ask.value = "";
    clearAskImage();
    lastLogId = res.log_id;
    document.getElementById("ask-text").textContent = res.text;
    document.getElementById("ask-undo").hidden = !res.log_id;
    document.getElementById("ask-bug").hidden = document.getElementById("bugs-tab-btn").hidden;
    document.getElementById("ask-result").hidden = false;
    tg.HapticFeedback?.notificationOccurred("success");
    loadUsage();
    loadCart();
    if (currentTab !== "cart") refresh();
  } catch (e) {
    toast("Помилка: " + e.message);
  } finally {
    send.disabled = false;
    send.textContent = "Надіслати";
  }
}

document.getElementById("fab").onclick = openSheet;
document.getElementById("sheet-backdrop").onclick = closeSheet;
document.getElementById("ask-send").onclick = sendAsk;
document.getElementById("ask").onkeydown = (ev) => {
  if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) sendAsk();
};
document.getElementById("ask-undo").onclick = async () => {
  if (!lastLogId) return;
  try {
    await api(`/api/undo/${lastLogId}`, { method: "POST" });
    lastLogId = null;
    document.getElementById("ask-undo").hidden = true;
    document.getElementById("ask-text").textContent += "\n\n↩️ Скасовано";
    tg.HapticFeedback?.notificationOccurred("success");
    loadCart();
    refresh();
  } catch (e) { toast("Помилка: " + e.message); }
};

document.getElementById("ask-bug").onclick = () => {
  closeSheet();
  openBugTab("Помічник відповів неправильно: ");
};
