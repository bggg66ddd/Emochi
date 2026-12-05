/* ============================================================
   Telegram Roleplay Mini App — логика (3 экрана, Emochi-стиль)
   ============================================================ */
"use strict";

const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;

/* ---------- Telegram Mini App окружение ---------- */
if (tg) {
  try { tg.expand(); } catch (e) {}
  try { tg.setHeaderColor("#0d0a18"); tg.setBackgroundColor("#0d0a18"); } catch (e) {}
}

function haptic(type = "light") {
  try {
    if (!tg || !tg.HapticFeedback) return;
    if (type === "success" || type === "error" || type === "warning") {
      tg.HapticFeedback.notificationOccurred(type);
    } else {
      tg.HapticFeedback.impactOccurred(type);
    }
  } catch (e) {}
}

function initData() {
  return (tg && tg.initData) || "";
}

/* ---------- API-обёртка (инициатива Telegram в заголовке) ---------- */
async function api(path, opts = {}) {
  const res = await fetch(path, {
    method: opts.method || "GET",
    headers: {
      "Content-Type": "application/json",
      "X-Telegram-Init-Data": initData(),
    },
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
  });
  if (!res.ok) {
    // Ошибку сервера показываем как есть (в т.ч. текст про озвучку)
    let msg = `Ошибка ${res.status}`;
    try {
      const data = await res.json();
      if (data && data.error) msg = data.error;
    } catch (e) {}
    throw new Error(msg);
  }
  if (res.headers.get("content-type")?.includes("audio")) {
    return await res.blob();
  }
  const data = await res.json().catch(() => ({}));
  return data;
}

/* ---------- Утилиты ---------- */
const $ = (id) => document.getElementById(id);

function escapeHtml(s) {
  return String(s)
    .replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;").replaceAll("'", "&#39;");
}

/* *действия* → курсив золотистым; остальное — как есть */
function formatRp(text) {
  return escapeHtml(text).replace(/\*(.+?)\*/g, '<em class="act">$1</em>');
}

function toast(text, isError = false) {
  const el = $("toast");
  el.textContent = text;
  el.classList.toggle("error", isError);
  el.classList.remove("hidden");
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.add("hidden"), 2600);
}

function showScreen(name) {
  document.querySelectorAll(".screen").forEach((s) => s.classList.remove("active"));
  $(name).classList.add("active");
  window.scrollTo(0, 0);
}

function openModal(id) { $(id).classList.remove("hidden"); }
function closeModal(id) { $(id).classList.add("hidden"); }

/* ---------- Состояние ---------- */
const state = {
  characters: [],
  fandoms: [],
  filter: "all",
  currentChar: null,
  voiceChoices: [],
  lastVoiceUrl: null,
  covers: null,            // пул обложек (ленивая загрузка /api/covers)
  pickedCover: "",         // выбранная обложка в конструкторе
};

/* ---------- Пул обложек (реальный арт из webapp/covers) ---------- */

async function ensureCovers() {
  if (state.covers) return state.covers;
  const data = await api("/api/covers");
  state.covers = data.covers || [];
  return state.covers;
}

function buildCoverGrid(containerId, selectedFile, onPick) {
  const box = $(containerId);
  if (!state.covers.length) {
    box.innerHTML = '<p class="hint">Обложки не найдены (папка webapp/covers пуста)</p>';
    return;
  }
  box.innerHTML = state.covers.map((c) => `
    <div class="cover-item ${c.file === selectedFile ? "selected" : ""}" data-file="${escapeHtml(c.file)}">
      <img loading="lazy" src="${escapeHtml(c.url)}" alt="обложка">
    </div>`).join("");
  box.querySelectorAll(".cover-item").forEach((el) => {
    el.onclick = () => {
      haptic();
      box.querySelectorAll(".cover-item").forEach((x) => x.classList.remove("selected"));
      el.classList.add("selected");
      onPick(el.dataset.file);
    };
  });
}

/* ============================================================
   ЭКРАН 1: КАТАЛОГ
   ============================================================ */

function renderChips() {
  const chips = [
    { key: "all", label: "✨ Все" },
    ...state.fandoms.map((f) => ({ key: f, label: f })),
    { key: "mine", label: "⭐ Мои персонажи" },
  ];
  $("filter-chips").innerHTML = chips.map((c) =>
    `<div class="chip ${state.filter === c.key ? "active" : ""}" data-f="${escapeHtml(c.key)}">${escapeHtml(c.label)}</div>`
  ).join("");
  $("filter-chips").querySelectorAll(".chip").forEach((el) => {
    el.onclick = () => { state.filter = el.dataset.f; haptic(); renderChips(); renderGrid(); };
  });
}

function renderGrid() {
  const list = state.characters.filter((c) => {
    if (state.filter === "all") return true;
    if (state.filter === "mine") return c.is_custom;
    return c.fandom === state.filter;
  });
  const grid = $("char-grid");
  if (!list.length) {
    grid.innerHTML = `<div class="card" style="grid-column:1/-1;padding:26px;text-align:center;color:var(--muted)">
      Пока никого нет. Нажми «＋ Создать героя»!</div>`;
    return;
  }
  grid.innerHTML = list.map((c) => `
    <div class="card" data-id="${c.id}">
      <div class="ava">
        <span class="badge ${c.is_custom ? "mine" : ""}">${c.is_custom ? "⭐ МОЙ" : escapeHtml(c.fandom.toUpperCase().slice(0, 14))}</span>
        <img loading="lazy" src="${escapeHtml(c.avatar_url)}" alt="${escapeHtml(c.name)}">
      </div>
      <div class="info">
        <h3>${escapeHtml(c.name)}</h3>
        <span class="tag">${escapeHtml(c.fandom)}</span>
        <button class="open-btn">💬 Чат</button>
      </div>
    </div>`).join("");
  grid.querySelectorAll(".card").forEach((el) => {
    el.onclick = () => openChat(Number(el.dataset.id));
  });
}

async function loadCatalog() {
  try {
    const data = await api("/api/characters");
    state.characters = data.characters;
    state.fandoms = data.fandoms;
    state.voiceChoices = data.voice_choices || [];
    renderChips();
    renderGrid();
  } catch (e) {
    toast(e.message, true);
  }
}

/* ============================================================
   ЭКРАН 2: КОНСТРУКТОР ГЕРОЯ
   ============================================================ */

$("btn-create").onclick = async () => {
  haptic("medium");
  openModal("modal-create");
  try {
    await ensureCovers();
    state.pickedCover = "";
    $("c-cover").value = "";
    buildCoverGrid("cover-grid-create", "", (file) => {
      state.pickedCover = file;
      $("c-cover").value = file;
    });
  } catch (e) {
    toast(e.message, true);
  }
};

$("form-create").onsubmit = async (ev) => {
  ev.preventDefault();
  const btn = $("btn-save-char");
  btn.disabled = true;
  btn.textContent = "⏳ Создаю…";
  try {
    const body = {
      name: $("c-name").value.trim(),
      fandom: $("c-fandom").value.trim() || "Свой мир",
      prompt: $("c-prompt").value.trim(),
      appearance: $("c-appearance").value.trim(),
      greeting: $("c-greeting").value.trim(),
      voice: $("c-voice").value,
      cover: $("c-cover").value,
    };
    const data = await api("/api/new_character", { method: "POST", body });
    closeModal("modal-create");
    $("form-create").reset();
    $("c-cover").value = "";
    state.pickedCover = "";
    haptic("success");
    toast(`✅ Герой «${data.character.name}» создан!`);
    await loadCatalog();
    state.filter = "mine";
    renderChips(); renderGrid();
    openChat(data.character.id);
  } catch (e) {
    haptic("error");
    toast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "✅ Сохранить героя";
  }
};

/* ============================================================
   ЭКРАН 3: РОЛЕВОЙ ЧАТ
   ============================================================ */

/* {{user}}/{{char}} → реальные имена (как в Telegram-версии) */
function rpVars(text) {
  const user = (tg && tg.initDataUnsafe && tg.initDataUnsafe.user) || null;
  const userName = (user && (user.first_name || user.username)) || "Путник";
  return String(text)
    .replace(/\{\{user\}\}/gi, userName)
    .replace(/\{\{char\}\}/gi, state.currentChar ? state.currentChar.name : "Персонаж");
}

function addBubble(role, content, asHtml = false) {
  const div = document.createElement("div");
  div.className = `msg ${role}`;
  div.innerHTML = asHtml ? content : formatRp(rpVars(content));
  $("chat-messages").appendChild(div);
  scrollChat();
  return div;
}

function addFigure(src, caption, alt = "Сцена") {
  const fig = document.createElement("figure");
  fig.className = "msg-img";
  fig.innerHTML = `<img alt="${escapeHtml(alt)}"><figcaption>${escapeHtml(caption)}</figcaption>`;
  const img = fig.querySelector("img");
  img.src = src;
  $("chat-messages").appendChild(fig);
  scrollChat();
  return fig;
}

function addAudioPlayer(blobUrl) {
  const div = document.createElement("div");
  div.className = "msg-audio";
  div.innerHTML = `<span>🎙</span><audio controls src="${blobUrl}"></audio>`;
  $("chat-messages").appendChild(div);
  scrollChat();
  return div;
}

function addTyping() {
  const div = document.createElement("div");
  div.className = "msg char typing";
  div.innerHTML = "<i></i><i></i><i></i>";
  $("chat-messages").appendChild(div);
  scrollChat();
  return div;
}

function scrollChat() {
  const box = $("chat-messages");
  box.scrollTop = box.scrollHeight;
}

function renderHistory(messages) {
  const box = $("chat-messages");
  box.innerHTML = "";
  messages.forEach((m) => addBubble(m.role === "user" ? "user" : "char", m.content));
}

function showUserChip() {
  const user = tg && tg.initDataUnsafe && tg.initDataUnsafe.user;
  if (user) {
    const name = user.first_name || user.username || "Игрок";
    const photo = user.photo_url
      ? `<img src="${escapeHtml(user.photo_url)}" alt="">`
      : "👤";
    $("user-chip").innerHTML = `${photo} ${escapeHtml(name)}`;
  } else {
    $("user-chip").innerHTML = "🌐 Демо-режим (вне Telegram)";
  }
}

function applyCharVisual(c) {
  $("chat-avatar").src = c.avatar_url;
  $("chat-name").textContent = c.name;
  $("chat-fandom").textContent = c.fandom;
  $("chat-wallpaper").style.backgroundImage =
    c.avatar_url ? `url("${c.avatar_url}")` : "none";
}

async function openChat(characterId) {
  const c = state.characters.find((x) => x.id === characterId);
  if (!c) return;
  state.currentChar = c;
  haptic("medium");
  applyCharVisual(c);
  showScreen("screen-chat");
  renderHistory([]);
  addTyping();
  try {
    const data = await api(`/api/history?character_id=${characterId}`);
    addTyping().remove();
    renderHistory(data.messages);
    if (!data.messages.length && c.greeting) {
      addBubble("char", c.greeting);
    }
  } catch (e) {
    addTyping().remove();
    toast(e.message, true);
  }
}

$("btn-back").onclick = () => { haptic(); showScreen("screen-catalog"); };

async function sendCurrentMessage() {
  const input = $("chat-input");
  const text = input.value.trim();
  if (!text || !state.currentChar) return;
  input.value = "";
  autoGrow(input);
  addBubble("user", text);
  await runTurn({ character_id: state.currentChar.id, message: text });
}

async function runTurn(body, replaceLast = false) {
  const typing = addTyping();
  setActionsDisabled(true);
  try {
    const data = await api("/api/chat", { method: "POST", body });
    typing.remove();
    if (replaceLast) {
      const all = $("chat-messages").querySelectorAll(".msg.char:not(.typing)");
      if (all.length) all[all.length - 1].remove();
    }
    addBubble("char", data.reply);
    haptic("success");
  } catch (e) {
    typing.remove();
    haptic("error");
    toast(e.message, true);
  } finally {
    setActionsDisabled(false);
    $("chat-input").focus();
  }
}

function setActionsDisabled(disabled) {
  ["btn-photo", "btn-regen", "btn-voice", "btn-send"].forEach(
    (id) => { $(id).disabled = disabled; }
  );
}

$("btn-send").onclick = () => { haptic(); sendCurrentMessage(); };

const input = $("chat-input");
function autoGrow(el) {
  el.style.height = "auto";
  el.style.height = Math.min(el.scrollHeight, 110) + "px";
}
input.addEventListener("input", () => autoGrow(input));
input.addEventListener("keydown", (ev) => {
  if (ev.key === "Enter" && !ev.shiftKey) {
    ev.preventDefault();
    sendCurrentMessage();
  }
});

/* --- 📸 Фото сцены --- */
$("btn-photo").onclick = async () => {
  if (!state.currentChar) return;
  haptic();
  const fig = addFigure("", "🖼 Рисую сцену…");
  try {
    const data = await api("/api/image", {
      method: "POST", body: { character_id: state.currentChar.id },
    });
    fig.querySelector("img").src = data.url;
    fig.querySelector("figcaption").textContent = data.caption;
    fig.querySelector("img").onerror = () => {
      fig.querySelector("figcaption").textContent = "⚠️ Сервис картинок занят — нажми ещё раз";
    };
  } catch (e) {
    fig.remove();
    toast(e.message, true);
  }
};

/* --- 🔄 Перегенерировать --- */
$("btn-regen").onclick = () => {
  if (!state.currentChar) return;
  haptic();
  runTurn({ character_id: state.currentChar.id, regenerate: true }, true);
};

/* --- 🎙 Озвучить прямую речь --- */
$("btn-voice").onclick = async () => {
  if (!state.currentChar) return;
  haptic();
  const btn = $("btn-voice");
  btn.disabled = true;
  try {
    const blob = await api("/api/voice", {
      method: "POST", body: { character_id: state.currentChar.id },
    });
    if (state.lastVoiceUrl) URL.revokeObjectURL(state.lastVoiceUrl);
    state.lastVoiceUrl = URL.createObjectURL(blob);
    addAudioPlayer(state.lastVoiceUrl);
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
  }
};

/* ============================================================
   НАСТРОЙКИ: модель, персона, сброс
   ============================================================ */

$("btn-settings").onclick = async () => {
  if (!state.currentChar) return;
  haptic("medium");
  openModal("modal-settings");
  try {
    const [models, persona] = await Promise.all([api("/api/model"), api("/api/persona")]);
    $("sel-model").innerHTML = models.available
      .map((m) => `<option value="${escapeHtml(m)}" ${m === models.current ? "selected" : ""}>${escapeHtml(m)}</option>`)
      .join("");
    $("p-name").value = persona.name || "";
    $("p-appearance").value = persona.appearance || "";
    $("p-personality").value = persona.personality || "";
  } catch (e) {
    toast(e.message, true);
  }
  /* Обложка меняется только у своих героев */
  const block = $("cover-settings-block");
  if (state.currentChar.is_custom) {
    block.classList.remove("hidden");
    try {
      await ensureCovers();
      buildCoverGrid("cover-grid-settings", state.currentChar.cover, changeCover);
    } catch (e) {
      toast(e.message, true);
    }
  } else {
    block.classList.add("hidden");
  }
};

async function changeCover(file) {
  if (!state.currentChar) return;
  try {
    const data = await api("/api/cover", {
      method: "POST",
      body: { character_id: state.currentChar.id, cover: file },
    });
    const updated = data.character;
    const idx = state.characters.findIndex((x) => x.id === updated.id);
    if (idx >= 0) state.characters[idx] = updated;
    state.currentChar = updated;
    applyCharVisual(updated);
    renderGrid();
    haptic("success");
    toast("🖼 Обложка обновлена");
  } catch (e) {
    haptic("error");
    toast(e.message, true);
  }
}

$("sel-model").onchange = async () => {
  try {
    await api("/api/model", { method: "POST", body: { model: $("sel-model").value } });
    haptic("success");
    toast("🧠 Модель обновлена");
  } catch (e) {
    toast(e.message, true);
  }
};

$("btn-save-persona").onclick = async () => {
  try {
    const body = {
      name: $("p-name").value.trim(),
      appearance: $("p-appearance").value.trim(),
      personality: $("p-personality").value.trim(),
    };
    await api("/api/persona", { method: "POST", body });
    haptic("success");
    toast("👤 Персона сохранена");
  } catch (e) {
    toast(e.message, true);
  }
};

$("btn-reset").onclick = async () => {
  if (!state.currentChar) return;
  if (!confirm("Сбросить диалог и сюжетную летопись с этим героем?")) return;
  try {
    await api("/api/reset", {
      method: "POST", body: { character_id: state.currentChar.id },
    });
    haptic("success");
    closeModal("modal-settings");
    toast("🗑 Чат сброшен");
    openChat(state.currentChar.id);
  } catch (e) {
    toast(e.message, true);
  }
};

/* закрытие модалок */
document.querySelectorAll("[data-close]").forEach((el) => {
  el.onclick = () => closeModal(el.dataset.close);
});
document.querySelectorAll(".modal").forEach((m) => {
  m.addEventListener("click", (ev) => {
    if (ev.target === m) m.classList.add("hidden");
  });
});

/* ---------- Старт ---------- */
showUserChip();
loadCatalog();
if (!initData()) {
  toast("Открой через Telegram-бота для полной версии (или включи DEV_MODE)", true);
}
