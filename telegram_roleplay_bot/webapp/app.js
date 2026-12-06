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

/* *действия* → курсив золотистым; прямая речь («…», "…", «— …» в начале
   строки) оборачивается в .speech — подсветка включается кнопкой ✏️ Реплики */
function formatRp(text) {
  let out = escapeHtml(text).replace(/\*(.+?)\*/g, '<em class="act">$1</em>');
  out = out
    .replace(/«([^»]+)»/g, '<span class="speech">«$1»</span>')
    .replace(/&quot;(.+?)&quot;/g, '<span class="speech">&quot;$1&quot;</span>');
  // Реплика после тире в начале строки (русская ролевая традиция)
  out = out.replace(/(^|\n)([—–])\s*([^\n<]+)/g,
    '$1<span class="speech dash">$2 $3</span>');
  return out;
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
  prefs: { voice_enabled: false },   // авто-озвучка (сервер)
  affinity: null,          // ❤️ близость с текущим героем
  lastAffinityLevel: undefined,      // для тоста «новый уровень»
};

/* ---------- Темы оформления (как «Тема» в Emochi) ---------- */

const THEMES = {
  neon:    { name: "Неон",     swatch: "linear-gradient(135deg,#a855f7,#ec4899)" },
  sunset:  { name: "Закат",    swatch: "linear-gradient(135deg,#f97316,#ec4899)" },
  ocean:   { name: "Океан",    swatch: "linear-gradient(135deg,#3b82f6,#22d3ee)" },
  emerald: { name: "Изумруд",  swatch: "linear-gradient(135deg,#10b981,#84cc16)" },
};
const THEME_KEY = "rp_theme";

function applyTheme(name) {
  if (!THEMES[name]) name = "neon";
  document.body.dataset.theme = name === "neon" ? "" : name;
  localStorage.setItem(THEME_KEY, name);
  document.querySelectorAll(".theme-swatch").forEach((el) => {
    el.classList.toggle("selected", el.dataset.theme === name);
  });
}

function buildThemeRow() {
  $("theme-row").innerHTML = Object.entries(THEMES).map(([key, t]) => `
    <div class="theme-swatch ${localStorage.getItem(THEME_KEY) === key ? "selected" : ""}"
         data-theme="${key}" title="${t.name}">
      <span class="sw" style="background:${t.swatch}"></span><small>${t.name}</small>
    </div>`).join("");
  $("theme-row").querySelectorAll(".theme-swatch").forEach((el) => {
    el.onclick = () => { haptic("medium"); applyTheme(el.dataset.theme); };
  });
}

/* ---------- Пул обложек (реальный арт из webapp/covers + свои загрузки) ---------- */

async function ensureCovers() {
  if (state.covers) return state.covers;
  const data = await api("/api/covers");
  state.covers = data.covers || [];
  return state.covers;
}

/* Контекст текущего пикера — куда вставить загруженную картинку */
let coverPickerCtx = null;

function buildCoverGrid(containerId, selectedFile, onPick) {
  coverPickerCtx = { containerId, selectedFile, onPick };
  const box = $(containerId);
  const tiles = state.covers.map((c) => `
    <div class="cover-item ${c.file === selectedFile ? "selected" : ""}" data-file="${escapeHtml(c.file)}">
      <img loading="lazy" src="${escapeHtml(c.url)}" alt="обложка">
    </div>`).join("");
  const upload = `
    <label class="cover-item upload" for="cover-upload" title="Загрузить свою картинку">
      <span class="up-ico">📷</span><span class="up-txt">Загрузить своё</span>
    </label>`;
  box.innerHTML = upload + (state.covers.length ? tiles
    : '<p class="hint" style="grid-column:1/-1">Других обложек пока нет — загрузи свою!</p>');
  box.querySelectorAll(".cover-item:not(.upload)").forEach((el) => {
    el.onclick = () => {
      haptic();
      box.querySelectorAll(".cover-item").forEach((x) => x.classList.remove("selected"));
      el.classList.add("selected");
      onPick(el.dataset.file);
    };
  });
}

/* Загрузка собственной картинки обложки: <label for> открывает выбор файла
   даже там, где программный .click() на скрытом input заблокирован WebView. */
$("cover-upload").onchange = async (ev) => {
  const file = ev.target.files && ev.target.files[0];
  ev.target.value = "";
  if (!file) return;
  if (!coverPickerCtx) return;
  const ctx = coverPickerCtx;
  if (file.size > 8 * 1024 * 1024) {
    haptic("error");
    toast("Слишком большая картинка — нужно до 8 МБ", true);
    return;
  }
  toast("⏳ Загружаю картинку…");
  try {
    const fd = new FormData();
    fd.append("file", file);
    const res = await fetch("/api/upload_cover", {
      method: "POST",
      headers: { "X-Telegram-Init-Data": initData() },
      body: fd,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `Ошибка ${res.status}`);
    state.covers = null;                       // пул обновился
    await ensureCovers();
    buildCoverGrid(ctx.containerId, data.file, ctx.onPick);
    const tile = $(ctx.containerId).querySelector(
      `.cover-item[data-file="${CSS.escape(data.file)}"]`
    );
    if (tile) tile.click();                    // сразу выбрать загруженную
    haptic("success");
    toast("✅ Твоя обложка загружена!");
  } catch (e) {
    haptic("error");
    toast(e.message, true);
  }
};

/* ---------- Подсветка реплик (кнопка ✏️) ---------- */

const SPEECH_KEY = "rp_speech_on";

function speechOn() {
  return localStorage.getItem(SPEECH_KEY) !== "0";  // по умолчанию ВКЛ
}

function applySpeechMode() {
  const on = speechOn();
  $("chat-messages").classList.toggle("speech-on", on);
  $("btn-speech").classList.toggle("on", on);
}

$("btn-speech").onclick = () => {
  haptic();
  localStorage.setItem(SPEECH_KEY, speechOn() ? "0" : "1");
  applySpeechMode();
  toast(speechOn()
    ? "✏️ Реплики подсвечены: речь героя — золотом, твоя — бирюзой"
    : "✏️ Подсветка реплик выключена");
};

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

/* ---------- 📜 «Продолжить истории»: последние чаты ---------- */

async function renderRecent() {
  const block = $("recent-block");
  try {
    const data = await api("/api/recent");
    const items = data.items || [];
    if (!items.length) {
      block.classList.add("hidden");
      return;
    }
    block.classList.remove("hidden");
    $("recent-row").innerHTML = items.map((it) => `
      <div class="recent-card" data-id="${it.character_id}">
        <img loading="lazy" src="${escapeHtml(it.avatar_url || "")}" alt="">
        <div class="rc-name">${escapeHtml(it.character_name)}</div>
        <div class="rc-snippet">${it.role === "user" ? "👤" : it.role === "scene" ? "🎬" : "🎭"} ${escapeHtml(it.snippet || "…")}</div>
      </div>`).join("");
    $("recent-row").querySelectorAll(".recent-card").forEach((el) => {
      el.onclick = () => { haptic(); openChat(Number(el.dataset.id)); };
    });
  } catch (e) { /* недавние — не критичны */ }
}

/* ============================================================
   ВКЛАДКИ «ГЕРОИ | АЛЬБОМ | СОХРАНЁННОЕ» (как в Emochi)
   ============================================================ */

function switchCatalogView(view) {
  $("view-heroes").classList.toggle("hidden", view !== "heroes");
  $("view-album").classList.toggle("hidden", view !== "album");
  $("view-favs").classList.toggle("hidden", view !== "favs");
  $("tab-heroes").classList.toggle("active", view === "heroes");
  $("tab-album").classList.toggle("active", view === "album");
  $("tab-favs").classList.toggle("active", view === "favs");
  $("btn-create").classList.toggle("hidden", view !== "heroes");
  if (view === "album") renderAlbum();
  if (view === "favs") renderFavs();
}

$("tab-heroes").onclick = () => { haptic(); switchCatalogView("heroes"); };
$("tab-album").onclick = () => { haptic(); switchCatalogView("album"); };
$("tab-favs").onclick = () => { haptic(); switchCatalogView("favs"); };

async function renderAlbum() {
  const grid = $("album-grid");
  try {
    const data = await api("/api/album");
    const items = data.images || [];
    $("album-count").textContent = items.length || "";
    if (!items.length) {
      grid.innerHTML = `
        <div class="album-empty">
          <div class="album-empty-ico">🖼</div>
          Пока пусто.<br>Открой чат и нажми «📸 Фото» — каждая сцена
          сохранится здесь, как в «Альбоме» Emochi.
        </div>`;
      return;
    }
    grid.innerHTML = items.map((it) => `
      <div class="album-tile" data-id="${it.id}">
        <img loading="lazy" src="${escapeHtml(it.url)}" alt="сцена">
        <div class="cap">🎭 ${escapeHtml(it.character_name)}</div>
      </div>`).join("");
    grid.querySelectorAll(".album-tile").forEach((el) => {
      el.onclick = () => {
        const it = items.find((x) => x.id === Number(el.dataset.id));
        openPhoto(it);
      };
    });
  } catch (e) {
    toast(e.message, true);
  }
}

/* Просмотр фото альбома */
let currentPhoto = null;

function openPhoto(it) {
  if (!it) return;
  currentPhoto = it;
  $("photo-full").src = it.url;
  $("photo-caption").textContent =
    `🎭 ${it.character_name} · ${String(it.created_at || "").slice(0, 16)}`;
  openModal("modal-photo");
}

$("btn-photo-del").onclick = async () => {
  if (!currentPhoto) return;
  try {
    await api(`/api/album?id=${currentPhoto.id}`, { method: "DELETE" });
    closeModal("modal-photo");
    haptic("success");
    toast("🗑 Фото удалено из альбома");
    renderAlbum();
  } catch (e) {
    toast(e.message, true);
  }
};

/* ---------- ⭐ Сохранённое (как «Сохранено» в Emochi) ---------- */

async function renderFavs() {
  const list = $("favs-list");
  try {
    const data = await api("/api/favorites");
    const items = data.items || [];
    $("favs-count").textContent = items.length || "";
    if (!items.length) {
      list.innerHTML = `
        <div class="album-empty">
          <div class="album-empty-ico">⭐</div>
          Пока ничего не сохранено.<br>Долгое нажатие на сообщение в чате
          откроет меню — жми «⭐ Сохранить».
        </div>`;
      return;
    }
    list.innerHTML = items.map((f) => `
      <div class="fav-card">
        <div class="fav-head">
          <span class="fav-who">${f.role === "user" ? "👤" : "🎭"} ${escapeHtml(f.character_name)}</span>
          <span class="fav-date">${escapeHtml(String(f.created_at || "").slice(0, 16))}</span>
        </div>
        <div class="fav-text">${formatRp(f.content)}</div>
        <button class="fav-del" data-id="${f.id}">🗑 Убрать</button>
      </div>`).join("");
    list.querySelectorAll(".fav-del").forEach((el) => {
      el.onclick = async () => {
        try {
          await api(`/api/favorite?id=${el.dataset.id}`, { method: "DELETE" });
          haptic("success");
          toast("🗑 Убрано из сохранённого");
          renderFavs();
        } catch (e) {
          toast(e.message, true);
        }
      };
    });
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

/* 📥 Импорт героя из карточки (JSON от «📤 Поделиться героем») */
$("btn-import-char").onclick = () => {
  const raw = window.prompt("Вставь код карточки героя:");
  if (!raw) return;
  try {
    const card = JSON.parse(raw.trim());
    if (card.name) $("c-name").value = String(card.name).slice(0, 64);
    if (card.fandom) $("c-fandom").value = String(card.fandom).slice(0, 64);
    if (card.prompt) $("c-prompt").value = String(card.prompt).slice(0, 4000);
    if (card.appearance) $("c-appearance").value = String(card.appearance).slice(0, 900);
    if (card.greeting) $("c-greeting").value = String(card.greeting).slice(0, 2000);
    const voice = $("c-voice");
    if (card.voice && [...voice.options].some((o) => o.value === card.voice)) {
      voice.value = card.voice;
    }
    haptic("success");
    toast("📥 Карточка распознана — проверь поля и сохрани");
  } catch (e) {
    haptic("error");
    toast("Не похоже на карточку героя (нужен JSON)", true);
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

function addBubble(role, content, msgId = null, reactions = null) {
  const div = document.createElement("div");
  div.className = `msg ${role}`;
  div.innerHTML = formatRp(rpVars(content));
  div.dataset.raw = content;                     // оригинал для ⭐/📋/🗑
  if (msgId) div.dataset.msgId = msgId;
  if (msgId) renderReacts(div, reactions);
  $("chat-messages").appendChild(div);
  scrollChat();
  return div;
}

/* ---------- 😍 реакции на сообщениях ---------- */

const REACTIONS = ["❤️", "🔥", "😂", "😮", "👍", "😢"];

function renderReacts(div, reacts) {
  let row = div.querySelector(".msg-reacts");
  const counts = (reacts && reacts.counts) || {};
  const mine = reacts && reacts.mine;
  const entries = Object.entries(counts);
  if (!entries.length) {
    if (row) row.remove();
    return;
  }
  if (!row) {
    row = document.createElement("div");
    row.className = "msg-reacts";
    div.appendChild(row);
  }
  row.innerHTML = entries.map(([e, n]) =>
    `<button class="react-chip ${mine === e ? "mine" : ""}" data-e="${e}">${e}${n > 1 ? " " + n : ""}</button>`
  ).join("");
}

async function sendReact(bubble, emoji) {
  const id = bubble && bubble.dataset.msgId;
  if (!id) return;
  haptic("medium");
  try {
    const data = await api("/api/react", {
      method: "POST", body: { message_id: Number(id), emoji },
    });
    renderReacts(bubble, data);
  } catch (e) {
    toast(e.message, true);
  }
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
  messages.forEach((m) => {
    const role = m.role === "user" ? "user" : m.role === "scene" ? "scene" : "char";
    addBubble(role, m.content, m.id, m.reactions);
  });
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
  state.affinity = null;
  state.lastAffinityLevel = undefined;
  haptic("medium");
  applyCharVisual(c);
  showScreen("screen-chat");
  renderHistory([]);
  addTyping();
  loadAffinity();
  /* черновик незаконченного хода (как «продолжить печатать» в Emochi) */
  $("chat-input").value = localStorage.getItem(DRAFT_KEY + characterId) || "";
  autoGrow($("chat-input"));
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

/* ---------- ❤️ Близость (Affinity, как шкала отношений в Emochi) ---------- */

async function loadAffinity() {
  if (!state.currentChar) return;
  try {
    const a = await api(`/api/affinity?character_id=${state.currentChar.id}`);
    state.affinity = a;
    $("affinity-badge").textContent = `❤️ ${a.points}`;
    if (state.lastAffinityLevel !== undefined && a.level !== state.lastAffinityLevel) {
      haptic("success");
      toast(`❤️ Новый уровень близости: ${a.level}!`);
    }
    state.lastAffinityLevel = a.level;
  } catch (e) { /* близость не критична */ }
}

function renderAffinityBlock(a) {
  $("affinity-line").textContent = `${a.level} — ❤️ ${a.points} очков`;
  $("affinity-fill").style.width = `${Math.max(4, Math.round(a.progress * 100))}%`;
  $("affinity-stats").textContent = a.next_at
    ? `До следующего уровня: ${a.next_at - a.points} очков (за каждый твой ход +2) · сообщений в чате: ${a.messages}`
    : `Максимальный уровень «${a.level}»! Сообщений в чате: ${a.messages}`;
}

/* ---------- 💡 Варианты хода (как подсказки в Emochi) ---------- */

function renderSuggestions(list) {
  const bar = $("suggestions");
  bar.innerHTML = "";
  if (!list || !list.length) {
    bar.classList.add("hidden");
    return;
  }
  /* первый чип — всегда 🎲 твист (сюжетный поворот от «режиссёра») */
  bar.innerHTML =
    '<button class="sug-chip twist">🎲 Твист</button>' +
    list.map((s) => `<button class="sug-chip">${escapeHtml(s)}</button>`).join("");
  bar.classList.remove("hidden");
  bar.querySelector(".twist").onclick = () => doTwist();
  bar.querySelectorAll(".sug-chip:not(.twist)").forEach((el) => {
    el.onclick = () => {
      haptic();
      $("chat-input").value = el.textContent;
      renderSuggestions([]);
      sendCurrentMessage();
    };
  });
}

async function sendCurrentMessage() {
  const input = $("chat-input");
  const text = input.value.trim();
  if (!text || !state.currentChar) return;
  input.value = "";
  autoGrow(input);
  saveDraft();
  renderSuggestions([]);
  const bubble = addBubble("user", text);
  await runTurn({ character_id: state.currentChar.id, message: text }, {
    userBubble: bubble,
  });
}

async function runTurn(body, opts = {}) {
  const typing = addTyping();
  setActionsDisabled(true);
  try {
    const data = await api("/api/chat", { method: "POST", body });
    typing.remove();
    if (opts.replaceLast) {
      const all = $("chat-messages").querySelectorAll(".msg.char:not(.typing)");
      if (all.length) all[all.length - 1].remove();
    }
    const bubble = addBubble("char", data.reply, data.reply_id);
    if (opts.userBubble && data.user_message_id) {
      opts.userBubble.dataset.msgId = data.user_message_id;
    }
    renderSuggestions(data.suggestions);
    loadAffinity();                    // ❤️ близость выросла?
    haptic("success");
    if (state.prefs.voice_enabled) autoVoice();   // 🎙 авто-озвучка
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
  ["btn-photo", "btn-regen", "btn-more", "btn-voice", "btn-book", "btn-send"].forEach(
    (id) => { $(id).disabled = disabled; }
  );
}

$("btn-send").onclick = () => { haptic(); sendCurrentMessage(); };

/* черновик ввода сохраняется на героя и возвращается после перезагрузки */
const DRAFT_KEY = "rp_draft_";

function saveDraft() {
  if (state.currentChar) {
    localStorage.setItem(DRAFT_KEY + state.currentChar.id, $("chat-input").value);
  }
}

const input = $("chat-input");
function autoGrow(el) {
  el.style.height = "auto";
  el.style.height = Math.min(el.scrollHeight, 110) + "px";
}
input.addEventListener("input", () => { autoGrow(input); saveDraft(); });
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
  renderSuggestions([]);
  runTurn({ character_id: state.currentChar.id, regenerate: true }, { replaceLast: true });
};

/* --- ⏩ Продолжить сцену без твоего хода --- */
$("btn-more").onclick = () => {
  if (!state.currentChar) return;
  haptic();
  renderSuggestions([]);
  runTurn({ character_id: state.currentChar.id, continue: true });
};

/* --- 🎲 Сюжетный твист: «режиссёр» вносит неожиданный поворот --- */
async function doTwist() {
  if (!state.currentChar) return;
  haptic("medium");
  renderSuggestions([]);
  const typing = addTyping();
  setActionsDisabled(true);
  try {
    const data = await api("/api/twist", {
      method: "POST", body: { character_id: state.currentChar.id },
    });
    typing.remove();
    addBubble("scene", data.text, data.id);
    toast("🎲 Сюжетный поворот!");
    haptic("success");
    await runTurn({ character_id: state.currentChar.id, continue: true });
  } catch (e) {
    typing.remove();
    toast(e.message, true);
  } finally {
    setActionsDisabled(false);
  }
}

/* --- 🎙 Озвучить последнее сообщение (целиком, с эмоциями) --- */
async function fetchVoiceBlob() {
  return await api("/api/voice", {
    method: "POST", body: { character_id: state.currentChar.id },
  });
}

function attachAudio(blob) {
  if (state.lastVoiceUrl) URL.revokeObjectURL(state.lastVoiceUrl);
  state.lastVoiceUrl = URL.createObjectURL(blob);
  return addAudioPlayer(state.lastVoiceUrl);
}

$("btn-voice").onclick = async () => {
  if (!state.currentChar) return;
  haptic();
  const btn = $("btn-voice");
  btn.disabled = true;
  try {
    attachAudio(await fetchVoiceBlob());
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
  }
};

/* 🎙 Автоозвучка: проигрывает ответ сразу после его появления */
async function autoVoice() {
  try {
    const blob = await fetchVoiceBlob();
    const player = attachAudio(blob);
    const audio = player.querySelector("audio");
    audio.play().catch(() => {});   // без жеста пользователя может быть запрет — тихо пропускаем
  } catch (e) { /* авто-озвучка не должна ронять чат */ }
}

/* ---------- 📖 Аудио-книга: весь диалог одним mp3 ----------
   Реплики героя читает его голос, твои — голос автора,
   сюжетные сцены — рассказчик. До 24 последних реплик. */
async function playBook() {
  if (!state.currentChar) return;
  haptic("medium");
  const status = $("book-status");
  const audio = $("book-audio");
  audio.pause();
  audio.removeAttribute("src");
  audio.classList.add("hidden");
  status.textContent = "⏳ Собираю аудио-книгу — читает герой и голос автора… Это занимает до полминуты.";
  openModal("modal-audio");
  try {
    const blob = await api(`/api/voice_book?character_id=${state.currentChar.id}`);
    if (state.bookUrl) URL.revokeObjectURL(state.bookUrl);
    state.bookUrl = URL.createObjectURL(blob);
    audio.src = state.bookUrl;
    audio.classList.remove("hidden");
    status.textContent =
      `📖 «${state.currentChar.name}»: ${state.currentChar.name} читает своим голосом, твои реплики — голос автора, 🎬-сцены — рассказчик`;
    audio.play().catch(() => {});
    haptic("success");
  } catch (e) {
    closeModal("modal-audio");
    toast(e.message, true);
  }
}

$("btn-book").onclick = playBook;

/* ============================================================
   МЕНЮ СООБЩЕНИЯ: долгое нажатие / правый клик по пузырю
   (⭐ Сохранить · 📋 Копировать · 🗑 Удалить)
   ============================================================ */

let msgMenuTarget = null;

function openMsgMenu(bubble) {
  if (!bubble || bubble.classList.contains("typing")) return;
  msgMenuTarget = bubble;
  const preview = bubble.dataset.raw || bubble.textContent || "";
  $("msg-preview").textContent = preview.slice(0, 160) + (preview.length > 160 ? "…" : "");
  $("btn-msg-del").disabled = !bubble.dataset.msgId;
  /* строка реакций: эмодзи с подсветкой своей текущей */
  const row = $("msg-react-row");
  const chips = row.querySelectorAll(".react-chip");
  const mine = bubble.querySelector(".react-chip.mine");
  chips.forEach((el) => {
    el.classList.toggle("selected", !!mine && mine.dataset.e === el.dataset.e);
    el.style.display = bubble.dataset.msgId ? "" : "none";
  });
  openModal("modal-msg");
}

/* реакции из меню сообщения */
$("msg-react-row").onclick = (ev) => {
  const chip = ev.target.closest(".react-chip");
  if (!chip || !msgMenuTarget) return;
  haptic();
  sendReact(msgMenuTarget, chip.dataset.e);
  closeModal("modal-msg");
};

function bindMessageMenu() {
  const box = $("chat-messages");
  let timer = null;
  let startX = 0, startY = 0;
  let lastTapBubble = null, lastTapTime = 0;
  box.addEventListener("pointerdown", (ev) => {
    const bubble = ev.target.closest(".msg");
    if (!bubble) return;
    startX = ev.clientX; startY = ev.clientY;
    clearTimeout(timer);
    timer = setTimeout(() => {
      haptic("medium");
      openMsgMenu(bubble);
      timer = null;
    }, 550);
  });
  const cancel = () => { clearTimeout(timer); timer = null; };
  box.addEventListener("pointerup", (ev) => {
    cancel();
    /* двойной тап по пузырю = ❤️ быстрое сердце */
    const bubble = ev.target.closest(".msg");
    const now = Date.now();
    if (bubble && lastTapBubble === bubble && now - lastTapTime < 350
        && !ev.target.closest(".react-chip") && bubble.dataset.msgId) {
      sendReact(bubble, "❤️");
      lastTapBubble = null;
    } else {
      lastTapBubble = bubble;
      lastTapTime = now;
    }
  });
  box.addEventListener("pointercancel", cancel);
  box.addEventListener("pointerleave", cancel);
  box.addEventListener("pointermove", (ev) => {
    if (timer && (Math.abs(ev.clientX - startX) > 12 || Math.abs(ev.clientY - startY) > 12)) {
      cancel();
    }
  });
  box.addEventListener("contextmenu", (ev) => {
    const bubble = ev.target.closest(".msg");
    if (!bubble) return;
    ev.preventDefault();
    haptic("medium");
    openMsgMenu(bubble);
  });
  /* клик по чипу реакции прямо в пузыре */
  box.addEventListener("click", (ev) => {
    const chip = ev.target.closest(".react-chip");
    if (chip) {
      const bubble = chip.closest(".msg");
      sendReact(bubble, chip.dataset.e);
    }
  });
}

$("btn-msg-fav").onclick = async () => {
  if (!msgMenuTarget || !state.currentChar) return;
  try {
    await api("/api/favorite", {
      method: "POST",
      body: {
        character_id: state.currentChar.id,
        role: msgMenuTarget.classList.contains("user") ? "user" : "assistant",
        content: msgMenuTarget.dataset.raw || msgMenuTarget.textContent,
      },
    });
    closeModal("modal-msg");
    haptic("success");
    toast("⭐ Сохранено — смотри вкладку «Сохранённое»");
  } catch (e) {
    toast(e.message, true);
  }
};

$("btn-msg-copy").onclick = async () => {
  if (!msgMenuTarget) return;
  const text = rpVars(msgMenuTarget.dataset.raw || "");
  try {
    await navigator.clipboard.writeText(text);
    toast("📋 Скопировано");
  } catch (e) {
    // запасной путь для WebView без clipboard-доступа
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); toast("📋 Скопировано"); }
    catch (e2) { toast("Не удалось скопировать", true); }
    ta.remove();
  }
  closeModal("modal-msg");
};

$("btn-msg-del").onclick = async () => {
  if (!msgMenuTarget) return;
  const id = msgMenuTarget.dataset.msgId;
  if (!id) return;
  try {
    await api(`/api/message?id=${id}`, { method: "DELETE" });
    msgMenuTarget.remove();
    closeModal("modal-msg");
    haptic("success");
    toast("🗑 Сообщение удалено");
  } catch (e) {
    toast(e.message, true);
  }
};

bindMessageMenu();

/* ============================================================
   НАСТРОЙКИ: модель, персона, тема, авто-озвучка, сброс
   ============================================================ */

async function loadPrefs() {
  try {
    state.prefs = await api("/api/prefs");
  } catch (e) { /* дефолт: авто-озвучка выключена */ }
}

$("btn-settings").onclick = async () => {
  if (!state.currentChar) return;
  haptic("medium");
  openModal("modal-settings");
  $("chk-autovoice").checked = !!state.prefs.voice_enabled;
  buildVoiceChips();
  if (state.affinity) renderAffinityBlock(state.affinity);
  try {
    const [models, persona, fresh, lore] = await Promise.all([
      api("/api/model"), api("/api/persona"),
      api(`/api/affinity?character_id=${state.currentChar.id}`),
      api(`/api/lore?character_id=${state.currentChar.id}`),
    ]);
    $("sel-model").innerHTML = models.available
      .map((m) => `<option value="${escapeHtml(m)}" ${m === models.current ? "selected" : ""}>${escapeHtml(m)}</option>`)
      .join("");
    $("p-name").value = persona.name || "";
    $("p-appearance").value = persona.appearance || "";
    $("p-personality").value = persona.personality || "";
    $("lore-text").value = lore.text || "";
    renderAffinityBlock(fresh);
  } catch (e) {
    toast(e.message, true);
  }
  /* Обложка и «Поделиться» — только у своих героев */
  const block = $("cover-settings-block");
  $("share-block").classList.toggle("hidden", !state.currentChar.is_custom);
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

/* ---------- 🎙 голос для ЛЮБОГО героя (только для тебя) ---------- */

const VOICE_LABELS = {
  male: "🧔 Мужской",
  female: "👩 Женский",
  deep: "🐉 Глубокий",
  bright: "✨ Звонкий",
};

async function buildVoiceChips() {
  const row = $("voice-chips");
  const cid = state.currentChar.id;
  try {
    const data = await api(`/api/voice_pref?character_id=${cid}`);
    const current = data.voice;
    row.innerHTML = Object.entries(VOICE_LABELS).map(([k, label]) =>
      `<button class="voice-chip ${k === current ? "selected" : ""}" data-v="${k}">${label}</button>`
    ).join("");
    row.querySelectorAll(".voice-chip").forEach((el) => {
      el.onclick = async () => {
        haptic("medium");
        try {
          await api("/api/voice_pref", {
            method: "POST",
            body: { character_id: cid, voice: el.dataset.v },
          });
          row.querySelectorAll(".voice-chip").forEach((x) =>
            x.classList.toggle("selected", x === el));
          toast("🎙 Голос обновлён — озвучка звучит по-новому");
        } catch (e) {
          toast(e.message, true);
        }
      };
    });
  } catch (e) {
    row.innerHTML = "";
  }
}

$("chk-autovoice").onchange = async () => {
  const on = $("chk-autovoice").checked;
  state.prefs.voice_enabled = on;
  try {
    await api("/api/prefs", { method: "POST", body: { voice_enabled: on } });
    haptic("success");
    toast(on ? "🎙 Авто-озвучка включена" : "🎙 Авто-озвучка выключена");
  } catch (e) {
    $("chk-autovoice").checked = !on;
    toast(e.message, true);
  }
};

/* ---------- 📌 заметки о сюжете (канон истории, читает LLM) ---------- */

$("btn-lore-save").onclick = async () => {
  if (!state.currentChar) return;
  haptic();
  try {
    await api("/api/lore", {
      method: "POST",
      body: { character_id: state.currentChar.id, text: $("lore-text").value.trim() },
    });
    haptic("success");
    toast("📌 Заметки сохранены — герой будет их учитывать");
  } catch (e) {
    toast(e.message, true);
  }
};

/* ---------- 🔤 размер текста чата (S / M / L) ---------- */

const FONT_KEY = "rp_font";
const FONT_SIZES = [
  { key: "s", label: "A−", title: "Мелкий" },
  { key: "m", label: "A",  title: "Обычный" },
  { key: "l", label: "A+", title: "Крупный" },
];

function buildFontRow() {
  $("font-row").innerHTML = FONT_SIZES.map((f) =>
    `<button class="font-chip f-${f.key}" data-s="${f.key}" title="${f.title}">${f.label}</button>`
  ).join("");
  $("font-row").querySelectorAll(".font-chip").forEach((el) => {
    el.onclick = () => {
      haptic("medium");
      localStorage.setItem(FONT_KEY, el.dataset.s);
      applyFontSize();
      toast("🔤 Размер текста: " + { s: "мелкий", m: "обычный", l: "крупный" }[el.dataset.s]);
    };
  });
}

function applyFontSize() {
  document.body.dataset.font = localStorage.getItem(FONT_KEY) || "m";
  $("font-row").querySelectorAll(".font-chip").forEach((el) =>
    el.classList.toggle("selected", el.dataset.s === document.body.dataset.font));
}

/* ---------- 🎁 ежедневный стрик ---------- */

function renderStreakChip(streak) {
  const chip = $("streak-chip");
  if (streak > 0) {
    chip.textContent = `🔥 ${streak}`;
    chip.classList.remove("hidden");
  } else {
    chip.classList.add("hidden");
  }
}

async function doCheckin() {
  try {
    const d = await api("/api/checkin", { method: "POST" });
    state.streak = d.streak;
    renderStreakChip(d.streak);
    const today = new Date().toISOString().slice(0, 10);
    if (d.new && !localStorage.getItem("rp_gift_" + today)) {
      localStorage.setItem("rp_gift_" + today, "1");
      $("gift-streak").textContent = d.streak;
      $("gift-text").textContent = d.streak === 1
        ? "Серия началась! Заходи каждый день — герои ждут продолжения истории."
        : `Ты в игре ${d.streak} день подряд! Герои рады, что история не брошена.`;
      openModal("modal-gift");
      haptic("success");
    }
  } catch (e) { /* стрик не критичен */ }
}

/* ---------- 📊 профиль игрока ---------- */

$("user-chip").onclick = async () => {
  haptic("medium");
  openModal("modal-profile");
  $("pf-top").innerHTML = "";
  try {
    const p = await api("/api/profile");
    $("pf-messages").textContent = p.messages;
    $("pf-chars").textContent = p.chars;
    $("pf-days").textContent = p.days;
    $("pf-streak").textContent = p.streak || 0;
    $("pf-aff").textContent = p.affinity_total;
    $("pf-media").textContent = (p.photos || 0) + (p.saved || 0);
    $("pf-top").innerHTML = p.top_char
      ? `<div class="pf-top-in">
           <img src="${escapeHtml(coverOrEmpty(p.top_char.cover))}" alt="">
           <div><b>${escapeHtml(p.top_char.name)}</b>
           <span>любимый герой · ${p.top_char.n} сообщений</span></div>
         </div>`
      : '<p class="hint">Напиши героям — и здесь появится любимчик.</p>';
  } catch (e) {
    closeModal("modal-profile");
    toast(e.message, true);
  }
};

function coverOrEmpty(cover) {
  return cover ? `/static/covers/${encodeURIComponent(cover)}` : "";
}

/* 📤 Поделиться героем: JSON-карточка в буфер обмена */
$("btn-share-char").onclick = async () => {
  const c = state.currentChar;
  if (!c) return;
  const card = {
    app: "rp-miniapp",
    name: c.name,
    fandom: c.fandom,
    prompt: c.raw_prompt || "",
    appearance: c.appearance_prompt || "",
    greeting: c.greeting || "",
    voice: c.voice || "male",
  };
  const json = JSON.stringify(card);
  try {
    await navigator.clipboard.writeText(json);
    haptic("success");
    toast("📤 Карточка скопирована — вставь её другу");
  } catch (e) {
    window.prompt("Скопируй карточку героя вручную:", json);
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

/* ---------- 🔍 Поиск по сообщениям диалога ---------- */

async function runSearch() {
  const q = $("search-input").value.trim();
  if (!state.currentChar) return;
  if (q.length < 2) {
    toast("Введи минимум 2 символа", true);
    return;
  }
  const box = $("search-results");
  box.innerHTML = '<p class="hint">⏳ Ищу…</p>';
  try {
    const data = await api(
      `/api/search?character_id=${state.currentChar.id}&q=${encodeURIComponent(q)}`
    );
    const items = data.items || [];
    if (!items.length) {
      box.innerHTML = `
        <div class="album-empty">
          <div class="album-empty-ico">🔍</div>
          В этом диалоге ничего не нашлось.
        </div>`;
      return;
    }
    box.innerHTML = items.map((m) => `
      <div class="search-hit">
        <div class="fav-head">
          <span class="fav-who">${m.role === "user" ? "👤 Ты" : m.role === "scene" ? "🎬 Сюжет" : "🎭 " + escapeHtml(state.currentChar.name)}</span>
          <span class="fav-date">${escapeHtml(String(m.created_at || "").slice(0, 16))}</span>
        </div>
        <div class="fav-text">${formatRp(m.content)}</div>
      </div>`).join("");
  } catch (e) {
    box.innerHTML = "";
    toast(e.message, true);
  }
}

$("btn-search-run").onclick = () => { haptic(); runSearch(); };
$("search-input").addEventListener("keydown", (ev) => {
  if (ev.key === "Enter") { ev.preventDefault(); runSearch(); }
});

/* ---------- 📤 Экспорт диалога в TXT ---------- */

$("btn-export-chat").onclick = async () => {
  if (!state.currentChar) return;
  haptic();
  try {
    const res = await fetch(`/api/export?character_id=${state.currentChar.id}`, {
      headers: { "X-Telegram-Init-Data": initData() },
    });
    if (!res.ok) throw new Error(`Ошибка ${res.status}`);
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `roleplay_${state.currentChar.name.replace(/[^\wа-яёА-ЯЁ-]+/g, "_")}.txt`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
    toast("💾 Диалог сохраняется в файл…");
  } catch (e) {
    toast(e.message, true);
  }
};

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
applySpeechMode();
buildThemeRow();
buildFontRow();
applyFontSize();
loadPrefs();
loadCatalog();
renderRecent();
doCheckin();
if (!initData()) {
  toast("Открой через Telegram-бота для полной версии (или включи DEV_MODE)", true);
}
