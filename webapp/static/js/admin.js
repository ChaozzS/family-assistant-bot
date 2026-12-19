// Вкладка «⚙️»: стан бота, оновлення, перезапуск, відкат, останні помилки. Лише для адміна.

let adminUpdate = null;  // знайдене оновлення: { sha, commits }

function fmtUptime(seconds) {
  if (seconds == null) return "—";
  const d = Math.floor(seconds / 86400), h = Math.floor(seconds % 86400 / 3600), m = Math.floor(seconds % 3600 / 60);
  return d ? `${d} д ${h} год` : h ? `${h} год ${m} хв` : `${m} хв`;
}

function admRow(label, value) {
  const row = el("div", "adm-row");
  row.append(el("span", null, label), el("span", null, value));
  return row;
}

async function loadAdmin() {
  const box = document.getElementById("adm-status");
  try {
    const s = await api("/api/admin/status");
    box.innerHTML = "";
    box.append(
      admRow("Версія", s.version || "—"),
      admRow("Бот працює", fmtUptime(s.bot_uptime_seconds)),
      admRow("Сервер увімкнений", fmtUptime(s.server_uptime_seconds)),
      admRow("Вільно на диску", `${s.disk_free_gb} ГБ`),
      admRow("Резервна копія", s.last_backup ? s.last_backup.replace("T", " ") : "—"),
    );
    for (const id of ["adm-check", "adm-restart"]) document.getElementById(id).disabled = !s.can_manage;
    document.getElementById("adm-rollback").hidden = !s.can_rollback;
    return s;
  } catch (e) {
    box.textContent = "Помилка: " + e.message;
  }
}

// Після перезапуску чекаємо, поки бот знову відповість (новий час старту)
async function waitForRestart(startedBefore) {
  for (let i = 0; i < 60; i++) {
    await new Promise(r => setTimeout(r, 3000));
    try {
      const s = await api("/api/admin/status");
      if (s.bot_started !== startedBefore) {
        toast("✅ Бот знову працює");
        tg.HapticFeedback?.notificationOccurred("success");
        loadAdmin();
        return;
      }
    } catch (e) { /* ще перезапускається */ }
  }
  toast("Бот довго не відповідає — глянь /power або журнал");
}

async function adminAction(path, body, busyText) {
  const before = (await api("/api/admin/status")).bot_started;
  toast(busyText);
  const r = await api(path, { method: "POST", body: body ? JSON.stringify(body) : undefined });
  toast(r.text);
  if (r.restarting) waitForRestart(before);
  return r;
}

function confirmPopup(message, okText, action) {
  tg.showPopup({ message, buttons: [{ id: "ok", type: "destructive", text: okText }, { type: "cancel" }] },
    (id) => { if (id === "ok") action().catch(e => toast(e.message)); });
}

function renderAdminUpdate() {
  const box = document.getElementById("adm-update");
  box.innerHTML = "";
  box.hidden = !adminUpdate;
  if (!adminUpdate) return;
  if (!adminUpdate.commits.length) {
    box.textContent = "✅ Версія актуальна";
    return;
  }
  box.append(el("b", null, `Нового: ${adminUpdate.commits.length}`));
  const list = el("ul");
  for (const c of adminUpdate.commits.slice(0, 15)) list.append(el("li", null, c));
  box.append(list);
  const go = el("button", "primary", "⬆️ Оновити (спершу тести)");
  go.onclick = async () => {
    go.disabled = true;
    try {
      await adminAction("/api/admin/update", { sha: adminUpdate.sha }, "⏳ Тести нової версії…");
      adminUpdate = null;
      renderAdminUpdate();
    } catch (e) {
      toast(e.message);
      go.disabled = false;
    }
  };
  box.append(go);
}

document.getElementById("adm-check").onclick = async () => {
  try {
    adminUpdate = await api("/api/admin/check", { method: "POST" });
    renderAdminUpdate();
  } catch (e) { toast("Помилка: " + e.message); }
};

document.getElementById("adm-restart").onclick = () =>
  confirmPopup("Перезапустити бота? Це займе до хвилини.", "🔄 Перезапустити",
    () => adminAction("/api/admin/restart", null, "Перезапускаю…"));

document.getElementById("adm-rollback").onclick = () =>
  confirmPopup("Повернути версію, що була до останнього оновлення?", "↩️ Повернути",
    () => adminAction("/api/admin/rollback", null, "Повертаю попередню версію…"));

document.getElementById("adm-errors").onclick = async () => {
  const log = document.getElementById("adm-log");
  try {
    const r = await api("/api/admin/errors");
    log.textContent = r.lines.length ? r.lines.join("\n") : "Помилок у журналі нема 🎉";
    log.hidden = false;
  } catch (e) { toast("Помилка: " + e.message); }
};
