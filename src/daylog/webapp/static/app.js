// daylog web app: the one interface to the journal and the assistant.
// Plain ES module, no build step. Talks to the JSON API in docs/web-api.md.
// Server text is only ever inserted as text nodes (see md()), never as HTML.

const SLOW = 180_000;     // LLM calls: brief, chat, plan, ripple, review, log
const NORMAL = 30_000;
const WORLD = "https://cdn.jsdelivr.net/npm/world-atlas@2.0.2/countries-110m.json";
const NS = "http://www.w3.org/2000/svg";

const S = {
  today: null, tz: null,
  homeP: null, homeStale: false,
  open: [],                 // open cards from GET /api/cards
  cardEls: new Map(),       // card id -> Set of rendered elements
  logDate: null,            // null = today (the server applies the day cutoff)
};

// ---------------------------------------------------------------- helpers

const $ = (sel, el = document) => el.querySelector(sel);

function h(tag, attrs, ...kids) {
  const [name, ...cls] = tag.split(".");
  const el = document.createElement(name || "div");
  if (cls.length) el.className = cls.join(" ");
  if (attrs != null && (typeof attrs !== "object" || attrs instanceof Node || Array.isArray(attrs))) {
    kids.unshift(attrs);
    attrs = null;
  }
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (k === "class") el.classList.add(...String(v).split(" ").filter(Boolean));
    else if (k === "style" && typeof v === "object") {
      for (const [p, val] of Object.entries(v)) el.style.setProperty(p, val);
    } else if (k === "value") el.value = v;
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, String(v));
  }
  add(el, kids);
  return el;
}

function fill(el, ...kids) {
  el.replaceChildren();
  return add(el, kids);
}

function add(el, kids) {
  for (const k of kids.flat(Infinity)) {
    if (k == null || k === false || k === "") continue;
    el.append(k instanceof Node ? k : String(k));
  }
  return el;
}

const ICONS = {
  mic: '<rect x="9" y="3" width="6" height="11.5" rx="3"/><path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3"/>',
  stop: '<rect x="6.5" y="6.5" width="11" height="11" rx="2.5"/>',
  chat: '<path d="M4.5 5h15a1 1 0 0 1 1 1v9.5a1 1 0 0 1-1 1H10l-5.5 4v-4a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1z"/>',
  send: '<path d="M12 19V5M5.5 11.5 12 5l6.5 6.5"/>',
  check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  chev: '<path d="M9 6l6 6-6 6"/>',
  left: '<path d="M15 6l-6 6 6 6"/>',
  right: '<path d="M9 6l6 6-6 6"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  minus: '<path d="M5 12h14"/>',
  fit: '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',
  undo: '<path d="M9 14 4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11"/>',
  spark: '<path d="M12 3v4M12 17v4M3 12h4M17 12h4M6 6l2.5 2.5M15.5 15.5 18 18M6 18l2.5-2.5M15.5 8.5 18 6"/>',
};
function icon(name, cls) {
  const s = document.createElementNS(NS, "svg");
  if (cls) s.setAttribute("class", cls);
  s.setAttribute("viewBox", "0 0 24 24");
  s.setAttribute("aria-hidden", "true");
  s.innerHTML = ICONS[name]; // constant markup, never server text
  return s;
}

const pad = n => String(n).padStart(2, "0");
const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const WD = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
function parseD(s) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(s || ""));
  return m ? new Date(+m[1], +m[2] - 1, +m[3]) : null;
}
const iso = d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
function short(s) { const d = parseD(s); return d ? `${MON[d.getMonth()]} ${d.getDate()}` : String(s || ""); }
function weekday(s, len = 0) { const d = parseD(s); if (!d) return ""; const w = WD[d.getDay()]; return len ? w.slice(0, len) : w; }
function addDays(s, n) { const d = parseD(s); d.setDate(d.getDate() + n); return iso(d); }
function daysBetween(a, b) { return Math.round((parseD(b) - parseD(a)) / 86400000); }
const todayIso = () => S.today || iso(new Date());
const clock = x => { const m = Math.round(x * 60); return `${pad(Math.floor(m / 60) % 24)}:${pad(m % 60)}`; };
const num = (x, digits = 1) => x == null || Number.isNaN(+x) ? null
  : Math.abs(x) >= 100 ? Math.round(x).toLocaleString("en-US") : String(+(+x).toFixed(digits));
const words = s => String(s ?? "").replace(/_/g, " ");
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;

function announce(text) { const el = $("#announce"); el.textContent = ""; setTimeout(() => { el.textContent = text; }, 30); }

// --------------------------------------------------------- safe markdown

// Paragraphs (soft-wrapped lines join, as in markdown), # headings, - / 1.
// lists, **bold**, *italic* / _italic_, `code` and http(s) links. Everything
// lands as text nodes.
const INLINE = /(\*\*([^*\n]+)\*\*|`([^`\n]+)`|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>"']*[^\s<>"'.,;:!?)\]])|\*([^*\s][^*\n]*?)\*|(?<![\w])_([^_\s][^_\n]*?)_(?![\w]))/g;

function inline(el, text) {
  let last = 0;
  for (const m of text.matchAll(INLINE)) {
    if (m.index > last) el.append(text.slice(last, m.index));
    if (m[2]) el.append(h("strong", m[2]));
    else if (m[3]) el.append(h("code", m[3]));
    else if (m[4]) el.append(link(m[5], m[4]));
    else if (m[6]) el.append(link(m[6], m[6].replace(/^https?:\/\/(www\.)?/, "")));
    else if (m[7]) el.append(h("em", m[7]));
    else if (m[8]) el.append(h("em", m[8]));
    last = m.index + m[0].length;
  }
  if (last < text.length) el.append(text.slice(last));
  return el;
}
function link(href, text) {
  return /^https?:\/\//.test(href) ? h("a", { href, target: "_blank", rel: "noopener noreferrer" }, text) : document.createTextNode(text);
}

function md(text, cls = "") {
  const root = h("div.md" + (cls ? "." + cls : ""));
  if (text == null || text === "") return root;
  const lines = String(text).replace(/\r\n?/g, "\n").split("\n");
  let para = [], list = null;
  const flushPara = () => {
    if (!para.length) return;
    const p = h("p");
    inline(p, para.map(l => l.trim()).join(" "));
    root.append(p); para = [];
  };
  const flushList = () => { if (list) root.append(list); list = null; };
  let draft = null; // lines of an open ```draft block
  for (const raw of lines) {
    const line = raw.trimEnd();
    let m;
    if (draft) {
      if (/^\s*```\s*$/.test(line)) { root.append(draftCard(draft.channel, draft.lines)); draft = null; }
      else draft.lines.push(raw);
      continue;
    }
    if ((m = /^\s*```draft\b\s*([a-z]*)/i.exec(line))) {
      flushPara(); flushList();
      draft = { channel: m[1].toLowerCase(), lines: [] };
      continue;
    }
    if (!line.trim()) { flushPara(); flushList(); continue; }
    if ((m = /^\s{0,3}#{1,6}\s+(.*)$/.exec(line))) {
      flushPara(); flushList();
      const t = m[1].replace(/\s*#+$/, "");
      root.append(inline(/^\d{1,2}:\d{2}\b/.test(t) ? h("p.note-time") : h("h4"), t));
      continue;
    }
    if ((m = /^\s*(?:[-*•·]|(\d+)[.)])\s+(.*)$/.exec(line))) {
      flushPara();
      const ordered = !!m[1];
      if (!list || (list.tagName === "OL") !== ordered) { flushList(); list = h(ordered ? "ol" : "ul"); }
      list.append(inline(h("li"), m[2]));
      continue;
    }
    if (list && /^\s{2,}\S/.test(raw)) { const li = list.lastChild; li.append(" "); inline(li, line.trim()); continue; }
    flushList();
    para.push(line);
  }
  flushPara(); flushList();
  if (draft) root.append(draftCard(draft.channel, draft.lines));
  return root;
}

// A message for the user to send, written by chat or the brief as a block:
//   ```draft whatsapp        (or sms, imessage, email)
//   to: Sam
//   number: +1 512 555 0134  (or email: …; subject: … for email)
//
//   Hey Sam, …
//   ```
// Shown with the exact recipient and text, and buttons that open the user's
// own app with both filled in. daylog sends nothing: the user taps send there.
function draftCard(channel, lines) {
  const head = {}; let i = 0;
  for (; i < lines.length; i++) {
    const m = /^\s*(to|number|phone|email|subject)\s*:\s*(.*)$/i.exec(lines[i]);
    if (!m) break;
    head[m[1].toLowerCase()] = m[2].trim();
  }
  const text = lines.slice(i).join("\n").trim();
  const number = (head.number || head.phone || "").replace(/[^\d+]/g, "");
  const email = /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(head.email || "") ? head.email : "";
  const kind = channel || (email ? "email" : "whatsapp");
  const enc = encodeURIComponent;
  const links = [];
  if (kind === "email") {
    links.push(["Open in Mail", `mailto:${email}?subject=${enc(head.subject || "")}&body=${enc(text)}`]);
  } else {
    const wa = `https://wa.me/${number.replace(/^\+/, "")}?text=${enc(text)}`;
    const sms = `sms:${number}?&body=${enc(text)}`;
    if (kind === "sms" || kind === "imessage") links.push(["Open in Messages", sms], ["WhatsApp", wa]);
    else links.push(["Open in WhatsApp", wa], ["Messages", sms]);
  }
  const copy = h("button.btn.sm", { type: "button" }, "Copy");
  copy.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(text); copy.textContent = "Copied"; announce("Copied."); } catch { announce("Select the text to copy it."); }
  });
  const who = [head.to, number || email].filter(Boolean).join(" · ") || "Pick who in the app";
  return h("div.draft", { role: "group", "aria-label": `Draft message to ${head.to || "someone"}` },
    h("div.draft-head", h("span.draft-kind", { "data-kind": kind }, kind === "email" ? "Email" : kind === "whatsapp" ? "WhatsApp" : "Message"), h("span.draft-to", who)),
    head.subject ? h("div.draft-subject", head.subject) : null,
    h("div.draft-text", text),
    h("div.btns.draft-btns",
      links.map(([label, href], n) => h("a.btn.sm" + (n === 0 ? ".primary" : ""), { href, rel: "noopener" }, label)),
      copy),
    h("p.draft-note", "Opens your app with this filled in; nothing is sent until you send it there."));
}

// Report text (surf, fly, usage…) keeps its lines and spacing.
function pre(text) {
  const el = h("div.md.pre");
  return inline(el, String(text ?? ""));
}

// A long text, clamped with a "Read all" toggle.
function clamped(node, limit = 600) {
  const len = node.textContent.length;
  if (len < limit) return node;
  const wrap = h("div.clamp", node);
  const btn = h("button.btn.ghost", { type: "button", style: { "margin-left": "-12px" } }, "Read all");
  btn.addEventListener("click", () => {
    const open = wrap.classList.toggle("clamp");
    btn.textContent = open ? "Read all" : "Show less";
  });
  return h("div", wrap, btn);
}

// --------------------------------------------------------------- API client

class ApiError extends Error {
  constructor(status, code, message) { super(message); this.status = status; this.code = code; }
}

const STATUS_TEXT = {
  400: "The server didn't accept that.",
  403: "The server refused that request (security check). Reload the app and try again.",
  404: "Not found.",
  410: "This has expired.",
  413: "That's too large to send.",
  429: "Too many requests; wait a moment.",
};

async function api(path, { method = "GET", body, raw, type, timeout = NORMAL, key } = {}) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeout);
  const headers = { Accept: "application/json" };
  let payload;
  if (method !== "GET") {
    headers["X-Daylog"] = "1";
    // One key per note, reused by Retry, so a resend isn't logged twice.
    if (key) headers["Idempotency-Key"] = key;
    if (raw) { payload = raw; headers["Content-Type"] = type || "application/octet-stream"; }
    else { payload = JSON.stringify(body ?? {}); headers["Content-Type"] = "application/json"; }
  }
  let res;
  try {
    res = await fetch(path, { method, headers, body: payload, credentials: "same-origin", signal: ctrl.signal, cache: "no-store" });
  } catch {
    if (ctrl.signal.aborted) {
      throw new ApiError(0, "timeout", `No answer after ${Math.round(timeout / 1000)} s. It may still finish on the server; check before retrying.`);
    }
    throw new ApiError(0, "network", "Couldn't reach daylog. Check the connection.");
  } finally {
    clearTimeout(timer);
  }
  let data = null;
  try { data = await res.json(); } catch { /* not JSON */ }
  if (res.status === 401) { signedOut(); throw new ApiError(401, "signed_out", "You're signed out."); }
  if (!res.ok) {
    const msg = (data && data.message) || STATUS_TEXT[res.status] || `Server error (${res.status}).`;
    throw new ApiError(res.status, (data && data.error) || "http", msg);
  }
  if (data == null) throw new ApiError(res.status, "bad_json", "The server answered with something unreadable.");
  return data;
}
const post = (path, body, timeout = SLOW) => api(path, { method: "POST", body, timeout });

// ------------------------------------------------- loading / error / progress

function skeleton(kind = "lines") {
  if (kind === "block") return h("div", h("span.skel.block"));
  if (kind === "tiles") return h("div.tiles", [0, 1, 2, 3, 4, 5].map(() => h("div.tile", h("span.skel.h", { style: { width: "60%" } }), h("span.skel.w60"))));
  return h("div", { "aria-busy": "true", "aria-label": "Loading" }, h("span.skel.w80"), h("span.skel"), h("span.skel.w60"));
}

function errorBox(err, retry) {
  const box = h("div.error", { role: "alert" }, h("div", err && err.message ? err.message : "Something went wrong."));
  if (retry && !(err && err.status === 401)) box.append(h("button.btn", { type: "button", onclick: retry }, "Retry"));
  return box;
}

async function load(target, call, render, kind) {
  fill(target, skeleton(kind));
  try {
    const data = await call();
    fill(target);
    render(data, target);
  } catch (e) {
    fill(target, errorBox(e, () => load(target, call, render, kind)));
  }
}

function progressBox(label, hint) {
  const time = h("span.mono.num", "0:00");
  const sub = h("div.muted", { style: { "font-size": "13px", "margin-top": "4px" } }, hint || "");
  const el = h("div.progress", { role: "status" }, h("div.row", h("span", label), time), h("div.progress-bar"), sub);
  const t0 = Date.now();
  const iv = setInterval(() => {
    const s = Math.round((Date.now() - t0) / 1000);
    time.textContent = `${Math.floor(s / 60)}:${pad(s % 60)}`;
    if (s === 25 && !hint) sub.textContent = "Still working; these can take a minute.";
  }, 1000);
  return { el, stop: () => clearInterval(iv) };
}

// Runs a slow call with a visible timer; failures show inline with Retry.
function runSlow({ target, label, hint, call, render, button }) {
  const go = async () => {
    if (button) button.disabled = true;
    const p = progressBox(label, hint);
    fill(target, p.el);
    try {
      const r = await call();
      fill(target);
      render(r, target);
      return r;
    } catch (e) {
      fill(target, errorBox(e, go));
      return null;
    } finally {
      p.stop();
      if (button) button.disabled = false;
    }
  };
  return go();
}

function empty(title, text) { return h("div.empty", title ? h("b", title) : null, text || ""); }
function okMsg(text) { return h("div.ok-msg", icon("check"), h("span", text)); }

// ---------------------------------------------------------------- cards

const KIND = {
  goal_slip: "Goal date", itinerary: "Itinerary", correction: "Correction", chat_proposal: "Proposed change",
  discipline_fix: "Discipline", discipline_add: "New discipline", ripple: "Ripple", plan: "Plan",
  place: "Place", want: "Wishlist", research: "Research", rank: "Rank", booking: "Booking",
};

function cardView(card) {
  const btns = h("div.btns");
  const result = h("div.result");
  const el = h("article.dcard", { "data-card": card.id, "data-kind": card.kind },
    h("div.kind", KIND[card.kind] || "Needs you"),
    h("h3", card.title || "Confirm?"),
    card.detail ? md(card.detail) : null,
    btns, result);
  const actions = card.actions && card.actions.length ? card.actions
    : [{ id: "confirm", label: "Confirm", style: "primary" }, { id: "cancel", label: "Cancel" }];
  // A rank card's "Rank it" opens the head-to-head flow instead.
  const ranks = card.kind === "rank" && card.data && card.data.place;
  for (const a of actions) {
    const cls = a.style === "primary" ? ".primary" : a.style === "danger" ? ".danger" : "";
    const go = ranks && a.id !== "skip"
      ? () => rankFlow({ id: card.data.place, name: card.data.name, category: card.data.category }, { card })
      : e => answerCard(card, a, el, e.currentTarget);
    btns.append(h("button.btn" + cls, { type: "button", onclick: go }, a.label || a.id));
  }
  if (!S.cardEls.has(card.id)) S.cardEls.set(card.id, new Set());
  S.cardEls.get(card.id).add(el);
  return el;
}

// A card answered some other way (a rank card taken into the ranking flow).
function cardDone(card, message) {
  for (const c of S.cardEls.get(card.id) || []) {
    c.querySelector(".btns")?.remove();
    c.classList.add("done");
    c.querySelector(".result").replaceChildren(okMsg(message));
  }
  S.cardEls.delete(card.id);
  S.open = S.open.filter(c => c.id !== card.id);
  setBadge(S.open.length);
}

function cardList(cards) {
  return cards && cards.length ? h("div.cards-out", cards.map(cardView)) : null;
}

async function answerCard(card, action, el, btn) {
  const copies = [...(S.cardEls.get(card.id) || [el])].filter(c => c.isConnected || c === el);
  const all = copies.flatMap(c => [...c.querySelectorAll(".btns button")]);
  all.forEach(b => { b.disabled = true; });
  const label = btn.textContent;
  fill(btn, h("span.spin"), label);
  try {
    const r = await post(`/api/cards/${encodeURIComponent(card.id)}`, { action: action.id });
    for (const c of copies) {
      c.querySelector(".btns")?.remove();
      c.classList.add("done");
      c.querySelector(".result").replaceChildren(okMsg(r.message || "Done."));
    }
    const follow = cardList(r.cards);
    if (follow) el.querySelector(".result").append(follow);
    announce(r.message || "Done.");
    S.cardEls.delete(card.id);
    S.open = S.open.filter(c => c.id !== card.id);
    setBadge(S.open.length);
    const lbl = $("#home-cards .label");
    if (lbl) lbl.textContent = S.open.length ? `Waiting on you · ${S.open.length}` : "Waiting on you · all answered";
    S.homeStale = true;
    refreshOpenCards();
  } catch (e) {
    if (e.status === 410) {
      for (const c of copies) {
        c.querySelector(".btns")?.remove();
        c.classList.add("gone");
        c.querySelector(".result").replaceChildren(h("div.muted", "This card expired (cards last 24 h). Ask again if it still matters."));
      }
      S.open = S.open.filter(c => c.id !== card.id);
      setBadge(S.open.length);
    } else {
      btn.textContent = label;
      all.forEach(b => { b.disabled = false; });
      el.querySelector(".result").replaceChildren(errorBox(e));
    }
  }
}

function setBadge(n) {
  document.querySelectorAll('[data-badge="cards"]').forEach(b => {
    b.hidden = !n;
    b.textContent = n > 9 ? "9+" : String(n);
    b.setAttribute("aria-label", `${n} waiting`);
  });
}

async function refreshOpenCards(render = false) {
  try {
    const r = await api("/api/cards");
    S.open = Array.isArray(r) ? r : (r.cards || []);
    setBadge(S.open.length);
    if (render) renderCardStrip();
  } catch (e) {
    if (render) {
      const strip = $("#home-cards");
      if (strip) { strip.hidden = false; fill(strip, h("div.label", "Waiting on you"), errorBox(e, () => refreshOpenCards(true))); }
    }
  }
}

function renderCardStrip() {
  const strip = $("#home-cards");
  if (!strip) return;
  strip.hidden = !S.open.length;
  if (!S.open.length) return;
  const shown = S.open.slice(0, 3);
  const more = S.open.length - shown.length;
  const box = h("div", shown.map(cardView));
  fill(strip, 
    h("div.card-head", h("h2.label", `Waiting on you · ${S.open.length}`)),
    box,
    more > 0 ? h("button.btn.ghost", { type: "button", style: { "margin": "8px 0 -8px -12px" }, onclick: e => { fill(box, ...S.open.map(cardView)); e.currentTarget.remove(); } }, `Show ${more} more`) : null,
  );
}

// ---------------------------------------------------------------- sheet

const sheet = $("#sheet");
function openSheet(title, body) {
  $("#sheet-title").textContent = title;
  sheet.classList.remove("wide");
  const b = $("#sheet-body");
  fill(b, body);
  b.scrollTop = 0;
  if (!sheet.open) { sheet.showModal(); b.focus({ preventScroll: true }); }
  return b;
}
sheet.addEventListener("click", e => { if (e.target === sheet) sheet.close(); });

function confirmSheet(title, text, okLabel, danger = false) {
  return new Promise(resolve => {
    let answered = false;
    const done = v => { if (answered) return; answered = true; resolve(v); sheet.close(); };
    const body = h("div.stack-lg",
      md(text),
      h("div.btns",
        h("button.btn.primary" + (danger ? ".danger" : ""), { type: "button", onclick: () => done(true) }, okLabel),
        h("button.btn", { type: "button", onclick: () => done(false) }, "Cancel")));
    openSheet(title, body);
    sheet.addEventListener("close", () => { if (!answered) { answered = true; resolve(false); } }, { once: true });
  });
}

// ------------------------------------------------------------- sign in

function signedOut() {
  const box = $("#signin");
  if (!box.hidden) return;
  box.hidden = false;
  $("#app").inert = true;
  if (sheet.open) sheet.close();
  setTimeout(() => $("#pw").focus(), 50);
}

// ---------------------------------------------------------------- formatting

function actText(a) {
  if (a == null) return "";
  if (typeof a !== "object") return words(a);
  const name = words(a.type || a.label || a.kind || a.what || "?");
  const bits = [name];
  if (a.hours) bits.push(`${num(a.hours)} h`);
  else if (a.days) bits.push(plural(a.days, "day"));
  return bits.join(" · ");
}

function fmtAny(v) {
  if (v == null) return "";
  if (Array.isArray(v)) return v.map(fmtAny).filter(Boolean).join("; ");
  if (typeof v !== "object") return words(v);
  const head = v.what || v.items || v.name || v.text || v.label || v.type || v.title || v.note;
  const bits = [];
  if (head) bits.push(Array.isArray(head) ? head.join(", ") : String(head));
  for (const [k, val] of Object.entries(v)) {
    if (val == null || val === "" || [v.what, v.items, v.name, v.text, v.label, v.type, v.title, v.note].includes(val)) continue;
    if (k === "kcal") bits.push(`${num(val)} kcal`);
    else if (k === "protein_g") bits.push(`${num(val)} g protein`);
    else if (k.endsWith("_g") || k.endsWith("_id") || k === "lat" || k === "lon") continue;
    else if (typeof val === "number") bits.push(`${words(k)} ${num(val)}`);
    else if (typeof val === "string") bits.push(k === "where" || k === "place" ? `at ${val}` : val);
  }
  return bits.join(" · ");
}

function feltText(f) {
  if (f == null) return "";
  if (typeof f === "object" && !Array.isArray(f)) {
    const bits = [];
    for (const k of ["energy", "mood", "focus"]) if (f[k] != null) bits.push(`${k} ${f[k]}/5`);
    for (const [k, v] of Object.entries(f)) {
      if (["energy", "mood", "focus"].includes(k) || v == null || v === "") continue;
      bits.push(typeof v === "string" ? v : `${words(k)}: ${fmtAny(v)}`);
    }
    return bits.join(" · ");
  }
  return fmtAny(f);
}

function li(left, right, ...extra) {
  return h("li", h("div.li-main", h("span", left), right ? h("span.li-right", right) : null), ...extra);
}
const sub = text => text ? h("div.li-sub", text) : null;
function track(percent) {
  return h("div.track", { role: "progressbar", "aria-valuenow": percent, "aria-valuemin": 0, "aria-valuemax": 100 },
    h("i", { style: { width: `${Math.max(0, Math.min(100, percent))}%` } }));
}

function card(order, labelText, opts = {}) {
  const head = h("div.card-head", h("h2.label", labelText), opts.action || null);
  const body = h("div");
  const el = h("section.card" + (opts.cls ? "." + opts.cls : ""), { style: { order: String(order) }, id: opts.id }, head, body);
  el.head = head; el.body = body;
  return el;
}

function seg(options, current, onPick, label, wrap = false) {
  const el = h("div.seg" + (wrap ? ".wrap" : ""), { role: "group", "aria-label": label });
  const set = v => el.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.v === String(v))));
  for (const [v, text] of options) {
    el.append(h("button", { type: "button", "data-v": v, onclick: () => { set(v); onPick(v); } }, text));
  }
  set(current);
  return el;
}

// ---------------------------------------------------------------- data shared by tabs

function getHome(force = false) {
  if (force || !S.homeP) {
    S.homeP = api("/api/home");
    S.homeP.catch(() => { S.homeP = null; });
    S.homeStale = false;
  }
  return S.homeP;
}

// ================================================================ HOME

function initHome() {
  const root = $("#home");
  const hero = h("header.hero");
  const today = card(1, "Today");
  const strip = h("section.card", { id: "home-cards", style: { order: "2" }, hidden: true });
  const brief = card(3, "Morning brief");
  const cond = card(3, "Conditions");
  const stats = card(4, "Last 7 days");
  const cal = card(5, "Week");
  const goals = card(6, "Goals");
  const next = card(7, "Next");
  const where = card(2, "Where is this?");
  where.hidden = true;
  const miles = card(8, "Milestones");
  fill(root, hero, h("div.grid", h("div.col", today, cond, brief, cal), h("div.col", strip, where, stats, goals, next, miles)));
  Object.assign(S, { hWhere: where, hHero: hero, hToday: today, hBrief: brief, hStats: stats, hCal: cal, hGoals: goals, hNext: next, hMiles: miles });
  initConditions(cond);
  loadHome(false);
}

async function loadHome(force) {
  const parts = [S.hToday, S.hGoals, S.hNext, S.hMiles];
  fill(S.hHero, h("span.skel.w40"), h("span.skel.h", { style: { height: "40px", "margin-top": "14px" } }), h("span.skel.w60"));
  parts.forEach(p => fill(p.body, skeleton()));
  fill(S.hStats.body, skeleton("tiles"));
  loadCalendar(null);
  loadSpots();
  loadBrief();
  refreshOpenCards(true);
  try {
    const d = await getHome(force);
    if (d.today) S.today = d.today;
    renderHero(d);
    renderToday(d);
    renderStats(d.week);
    renderGoals(S.hGoals.body, d.goals, false);
    renderNext(S.hNext.body, d.next);
    renderMilestones(S.hMiles.body, d.milestones, 6);
  } catch (e) {
    const retry = () => loadHome(true);
    fill(S.hHero, h("div.eyebrow", `${weekday(todayIso())}, ${short(todayIso())}`), errorBox(e, retry));
    [...parts, S.hStats].forEach(p => fill(p.body, empty(null, "Couldn't load.")));
  }
}

function renderHero(d) {
  const w = d.where || {};
  const lede = [];
  if (w.since) lede.push(`Since ${short(w.since)}${w.day ? ` · day ${w.day}` : ""}`);
  const nx = (d.next || [])[0];
  let nextLine = null;
  if (nx) {
    const n = nx.date ? daysBetween(d.today || todayIso(), nx.date) : null;
    nextLine = h("p.lede", "Next: ", h("strong", nx.place), ` · ${nx.when || short(nx.date)}`,
      n != null && n >= 0 ? ` (${n === 0 ? "today" : n === 1 ? "tomorrow" : `in ${n} days`})` : "");
  }
  fill(S.hHero, 
    h("div.eyebrow", `${d.weekday || weekday(d.today)}, ${short(d.today)}`),
    h("h2", { title: w.path || null }, w.place || "Location unknown"),
    lede.length ? h("p.lede", lede.join(" · ")) : null,
    nextLine,
  );
}

function renderToday(d) {
  const t = d.today_entry;
  const body = S.hToday.body;
  fill(body);
  if (t && (t.summary || (t.activities || []).length)) {
    if (t.summary) body.append(clamped(md(t.summary), 420));
    if ((t.activities || []).length) body.append(h("div.chips.today-acts", t.activities.map(a => h("span.chip", actText(a)))));
  } else {
    body.append(empty("Nothing logged yet today.", "Say what you did, how you felt and what you ate; daylog turns it into the journal."));
  }
  body.append(h("div.quick",
    h("a.btn.primary", { href: "#/log" }, icon("mic"), "Log"),
    h("a.btn", { href: "#/chat" }, icon("chat"), "Ask")));
}

function tile(value, unit, label, meter) {
  return h("div.tile",
    h("b.num", value ?? "–", value != null && unit ? h("small", unit) : null),
    meter != null && value != null ? h("div.meter", { "aria-hidden": "true" }, [1, 2, 3, 4, 5].map(i => h("i", { class: i <= Math.round(meter) ? "on" : "" }))) : null,
    h("span", label));
}

function renderStats(w) {
  const body = S.hStats.body;
  if (!w) { fill(body, empty(null, "No stats yet.")); return; }
  const tiles = h("div.tiles",
    tile(w.days_logged ?? 0, `/${w.of || 7}`, "Days logged"),
    tile(num(w.energy), "/5", "Energy", w.energy),
    tile(num(w.mood), "/5", "Mood", w.mood),
    tile(num(w.focus), "/5", "Focus", w.focus),
    tile(num(w.kcal), null, "kcal / day"),
    tile(num(w.protein_g), "g", "Protein / day"));
  const acts = (w.activities || []).filter(a => a && a.label);
  const max = Math.max(w.of || 7, ...acts.map(a => a.days || 0));
  const bars = acts.length ? h("div.hbars", { role: "list", "aria-label": "Activities by days done" },
    acts.slice(0, 8).map(a => h("div.hbar", { role: "listitem", title: `${words(a.label)}: ${plural(a.days, "day")}${a.hours ? `, ${num(a.hours)} h` : ""}` },
      h("span.name", words(a.label)),
      h("span", h("span.hb", { style: { display: "block", width: `${100 * (a.days || 0) / max}%` } })),
      h("span.v", `${a.days} d${a.hours ? ` · ${num(a.hours)} h` : ""}`)))) : null;
  fill(body, tiles, bars, h("p.cal-key", "Food is a rough estimate per logged day."));
}

function goalRight(g) {
  if (g.progress != null && g.target) return `${num(g.progress)} / ${num(g.target)}`;
  if (g.progress != null) return `${num(g.progress)} ${words(g.metric || "")}`.trim();
  return g.when || "";
}

function renderGoals(body, goals, detail) {
  fill(body);
  if (!goals || !goals.length) { body.append(empty("No active goals.", "Ask the assistant to set one; it confirms before writing it.")); return; }
  body.append(h("ul.list", goals.map(g => {
    const right = goalRight(g);
    const meta = [g.progress != null && g.target ? words(g.metric) : "", g.when !== right ? g.when : "", g.slips ? `moved ${g.slips}×` : ""].filter(Boolean).join(" · ");
    if (!detail) return li(g.title, right, g.percent != null ? track(g.percent) : null, sub(meta));
    // You → Goals: the row and its bar show; the rest opens on a tap.
    const chips = [g.type === "hard" ? h("span.chip.warn", "hard date") : null,
      g.discipline ? h("span.chip.accent", words(g.discipline)) : null].filter(Boolean);
    const more = [sub(meta), chips.length ? h("div.chips", { style: { "margin-top": "8px" } }, ...chips) : null,
      g.notes ? md(g.notes) : null].filter(Boolean);
    const head = h("summary", h("div.li-main", h("span", g.title), right ? h("span.li-right", right) : null),
      g.percent != null ? track(g.percent) : null);
    if (!more.length) return li(g.title, right, g.percent != null ? track(g.percent) : null);
    return h("li", h("details.goal-fold", head, h("div.goal-more", ...more)));
  })));
}

function renderNext(body, next) {
  fill(body);
  if (!next || !next.length) { body.append(empty("Nothing dated on the itinerary.", "Mention a plan in a note or ask the assistant to add a leg.")); return; }
  body.append(h("ul.list", next.map(n => li(n.place, n.when || short(n.date),
    h("div.chips", { style: { "margin-top": "6px" } },
      n.status ? h("span.chip" + (n.status === "planned" ? ".accent" : ""), n.status) : null,
      n.type === "hard" ? h("span.chip.warn", "hard date") : null)))));
}

function renderMilestones(body, miles, limit) {
  fill(body);
  const list = [...(miles || [])].sort((a, b) => String(b.date).localeCompare(String(a.date)));
  if (!list.length) { body.append(empty("None yet.", "Firsts and bests you mention (a PB, a course passed) land here.")); return; }
  const ul = h("ul.list", list.slice(0, limit || list.length).map(m => li(m.what, short(m.date))));
  body.append(ul);
  if (limit && list.length > limit) {
    body.append(h("button.btn.ghost.more", { type: "button", onclick: e => { fill(ul, list.map(m => li(m.what, short(m.date)))); e.currentTarget.remove(); } }, `Show all ${list.length}`));
  }
}

// ---- brief

function loadBrief() {
  const body = S.hBrief.body;
  load(body, () => api("/api/brief"), d => renderBrief(d, body));
}
function renderBrief(d, body) {
  const isToday = d && d.text && d.date === todayIso();
  const out = h("div");
  const btn = h("button.btn" + (isToday ? "" : ".primary"), { type: "button" }, icon("spark"), isToday ? "Remake today's brief" : "Make today's brief");
  btn.addEventListener("click", () => runSlow({
    target: out, button: btn, label: "Writing today's brief…", hint: "Weather, surf, plans and goals; about a minute.",
    call: () => post("/api/brief"),
    render: r => { fill(body); renderBrief(r, body); },
  }));
  if (d && d.text) {
    if (!isToday) body.append(h("div.faint.mono", { style: { "font-size": "12px", "margin-bottom": "10px" } }, `From ${weekday(d.date)}, ${short(d.date)}`));
    body.append(clamped(md(d.text), 700));
  } else {
    body.append(empty("No brief yet today.", "The brief is written each morning; you can make one now."));
  }
  body.append(out, h("div.btns", { style: { "margin-top": "12px" } }, btn));
}

// ---- week calendar

function loadCalendar(week) {
  const c = S.hCal;
  fill(c.body, skeleton("block"));
  const q = week ? `?week=${encodeURIComponent(week)}` : "";
  api(`/api/calendar${q}`).then(renderCalendar, e => fill(c.body, errorBox(e, () => loadCalendar(week))));
}

// How sure a block's time is: measured by a device, said (exact), estimated (~),
// or placed by order (≈). Lanes for overlaps come from the server (timeline.py).
// Sleep is drawn full width under everything; screen time is a strip at the edge.
const MARK = { measured: "", booked: "", said: "", estimated: "~", guessed: "≈" };
const timeKind = b => b.time || (b.guess ? "guessed" : "estimated");
const blkClass = b => ({ measured: ".meas", booked: ".booked", said: "", estimated: ".est", guessed: ".guess" })[timeKind(b)]
  + (b.layer === "sleep" ? ".sleep" : b.layer === "screen" ? ".screen"
    : b.layer === "place" ? (b.label === "travel" ? ".place.travel" : ".place") : "");
const SCREEN_W = 14; // % of a day column kept for the screen-time strip (right edge)
const PLACE_W = 10;  // % kept for where the phone says you were (left edge)
const travelTime = m => m >= 60 ? `${Math.floor(m / 60)} h ${pad(m % 60)}` : `${m} min`;
const blkName = b => b.layer === "place" && b.label === "travel" ? `On the move ${travelTime(b.facts?.minutes || 0)} ${b.detail}`
  : b.layer === "place" ? `📍 ${b.detail || (b.facts?.map ? `maybe ${b.facts.map}` : "somewhere unnamed")}${b.facts?.guess ? "?" : ""}`
  : b.layer === "screen" ? `${b.source === "iphone" ? "iPhone" : "Mac"}: ${b.detail}`
  : b.layer === "sleep" && b.facts?.part === "wake" && b.facts.asleep_h != null ? `Slept ${num(b.facts.asleep_h)} h`
  : words(b.label) + (b.facts?.training ? ` · ${b.facts.training}` : "") + (b.session ? ` ${b.session}` : "");
const blkEnd = b => b.end ?? b.start + (b.hours || 1);
// A night split at the 4am line: the morning piece says when you woke, the
// evening piece when you went to bed (not "04:00").
const blkWhen = b => b.layer === "sleep" && b.facts?.part === "wake" ? `woke ${b.facts.to}`
  : b.layer === "sleep" && b.facts?.part === "bed" ? `bed ${b.facts.from}`
  : `${MARK[timeKind(b)]}${clock(b.start)}–${clock(blkEnd(b))}`;

// The whole hours some blocks need, on the day's axis (past 24 is after midnight).
function hourSpan(blocks, lo = 7, hi = 22) {
  return [Math.floor(Math.min(lo, ...blocks.map(b => b.start))),
    Math.min(28, Math.ceil(Math.max(hi, ...blocks.map(blkEnd))))];
}

function hourGutter(lo, hi, step) {
  const gutter = h("div.cal-gutter", { "aria-hidden": "true" });
  for (let t = Math.ceil(lo / step) * step; t < hi; t += step) {
    gutter.append(h("span", { style: { top: `calc(${t - lo} * var(--hour))` } }, pad(t % 24)));
  }
  return gutter;
}

// What a measured block's device said: "128 bpm avg · 500 kcal", "deep 1.1 h".
function blkFacts(b) {
  const f = b.facts || {};
  if (b.layer === "sleep" && f.part === "bed") return "tonight's sleep: its hours are on tomorrow";
  if (b.layer === "sleep") return [f.asleep_h != null ? `${num(f.asleep_h)} h asleep` : "", f.part === "wake" && f.from ? `${f.from}–${f.to}` : "", f.deep_h ? `deep ${num(f.deep_h)}` : "", f.rem_h ? `REM ${num(f.rem_h)}` : ""].filter(Boolean).join(" · ");
  if (b.layer === "screen") return Object.entries(f.apps || {}).map(([a, m]) => `${a} ${m} min`).join(" · ");
  if (b.layer === "place" && b.label === "travel") return f.km != null ? `${num(f.km)} km straight-line` : "";
  if (b.layer === "place") return f.guess ? "matched to your note; not saved yet"
    : b.detail ? "where your phone was" : f.map ? "what the map has here; not saved yet" : (f.lat != null ? `near ${num(f.lat, 3)}, ${num(f.lon, 3)}` : "");
  if (b.time === "booked") return ["booked", f.title && f.title !== b.detail ? f.title : "", f.place || "", f.source || ""].filter(Boolean).join(" · ");
  if (b.time !== "measured") return "";
  if (b.source === "phone") return ["timed by your phone", f.name ? `at ${f.name}` : "", f.stay ? `there ${f.stay}` : ""].filter(Boolean).join(" · ");
  return [f.kind && words(f.kind).toLowerCase() !== words(b.label).toLowerCase() ? `watch: ${f.kind}` : "watch",
    f.hr_avg ? `${f.hr_avg} bpm avg` : "", f.hr_max ? `max ${f.hr_max}` : "",
    f.kcal ? `${f.kcal} kcal` : "", f.distance_km ? `${num(f.distance_km)} km` : ""].filter(Boolean).join(" · ");
}

function blockEl(b, lo, inner, screen = false, place = false) {
  const hours = blkEnd(b) - b.start;
  // Activities share the column between the place strip (left) and the screen strip (right).
  const start = place ? PLACE_W : 0;
  const room = 100 - start - (screen ? SCREEN_W : 0);
  const box = b.layer === "sleep" ? { left: "0%", width: "100%" }
    : b.layer === "screen" ? { left: `${100 - SCREEN_W}%`, width: `${SCREEN_W}%` }
    : b.layer === "place" ? { left: "0%", width: `${PLACE_W}%` }
    : { left: `${(start + room * (b.lane || 0) / (b.lanes || 1)).toFixed(2)}%`, width: `${(room / (b.lanes || 1)).toFixed(2)}%` };
  const facts = blkFacts(b);
  return h("span.blk" + blkClass(b) + (b.facts?.training ? ".train" : ""), {
    title: `${blkWhen(b)} ${blkName(b)}${b.detail && b.layer !== "screen" ? ` · ${b.detail}` : ""}${facts ? ` · ${facts}` : ""}`,
    style: {
      "--h": String(b.layer === "sleep" ? 250 : b.layer === "place" ? 150 : b.layer === "screen" ? (b.source === "iphone" ? 330 : 25) : b.hue ?? 210),
      top: `calc(${b.start - lo} * var(--hour))`,
      height: `calc(${hours} * var(--hour) - 2px)`,
      ...box,
    },
  }, b.layer === "screen" || b.layer === "place" ? null : inner(hours));
}

function renderCalendar(d) {
  const c = S.hCal;
  const days = (d.days || []).map(x => ({ ...x, blocks: x.blocks || [] }));
  const [lo, hi] = hourSpan(days.flatMap(x => x.blocks));
  const first = d.week_of || (days[0] && days[0].date);
  const last = first ? addDays(first, 6) : "";
  const nav = h("div.cal-nav",
    h("button.icon-btn", { type: "button", "aria-label": "Previous week", disabled: !d.prev, onclick: () => loadCalendar(d.prev) }, icon("left")),
    h("span", first ? `${short(first)} – ${short(last)}` : ""),
    h("button.icon-btn", { type: "button", "aria-label": "Next week", disabled: !d.next, onclick: () => loadCalendar(d.next) }, icon("right")));
  fill(c.head, h("h2.label", "Week"), nav);

  const grid = h("div.cal", { style: { "--span": String(hi - lo) } }, hourGutter(lo, hi, 2));
  const today = todayIso();
  for (const day of days) {
    const head = h("span.cal-head", weekday(day.date, 3), h("b", String(parseD(day.date)?.getDate() ?? "")), scoreBadges(day));
    const screen = day.blocks.some(b => b.layer === "screen");
    const place = day.blocks.some(b => b.layer === "place");
    const bodyEl = h("span.cal-body", day.blocks.map(b => blockEl(b, lo, hours => [
      h("span.blk-name", blkName(b)),
      hours >= 0.9 ? h("span.blk-time", b.layer === "sleep" && b.facts?.part ? blkWhen(b) : `${MARK[timeKind(b)]}${clock(b.start)}`) : null,
    ], screen, place)));
    const has = day.summary || day.blocks.length || Object.keys(day.measured || {}).length;
    const cls = (has ? "" : ".empty") + (day.date === today ? ".today" : "");
    grid.append(has
      ? h("button.cal-day" + cls, { type: "button", "aria-label": `${weekday(day.date)} ${short(day.date)}`, onclick: () => daySheet(day) }, head, bodyEl)
      : h("div.cal-day" + cls, { "aria-label": `${weekday(day.date)} ${short(day.date)}: nothing logged` }, head, bodyEl));
  }
  const avg = d.averages || {};
  const avgText = [avg.rating != null ? `you ${avg.rating}` : "", avg.assessment != null ? `assistant ${avg.assessment}` : ""].filter(Boolean).join(" · ");
  fill(c.body, grid,
    h("p.cal-key",
      h("span.key.meas", "Measured"), " by your watch, ",
      h("span.key.booked", "booked"), " from a confirmation email, ",
      h("span.key.sleep", "sleep"), " (labelled when you woke and went to bed) and ", h("span.key.screen", "screen time"), " (right edge) from your devices; ",
      h("span.key", "solid"), " where you said the time, ",
      h("span.key.est", "~ estimated"), " from what you said, ",
      h("span.key.guess", "≈ placed"), " by the order you told it. Tap a day for its times."),
    h("p.cal-key", h("span.key.place", "Green strip"), " down the left of each day: where your phone was. Each block is a place you stayed, the gaps are the trips between. Tap a day to see them by name, and name the ones it doesn't know."),
    h("p.cal-key", h("span.score.you", "7"), " your rating, when you give one · ", h("span.score.ai", "6"), " the assistant's, for how the day's time went toward your goals",
      avgText ? ` · Week average: ${avgText}` : ""));
}

// A day's two 1–10 scores: the user's own (filled) and the assistant's (outlined).
function scoreBadges(day) {
  const r = day.rating, a = day.assessment;
  if (!r && !a) return null;
  return h("span.cal-scores",
    r ? h("span.score.you", { title: `Your rating: ${r.score}/10${r.note ? ` (${r.note})` : ""}` }, String(r.score)) : null,
    a ? h("span.score.ai", { title: `Assistant: ${a.score}/10 (${a.why || ""})` }, String(a.score)) : null);
}

function scoreRows(day) {
  const r = day.rating, a = day.assessment;
  if (!r && !a) return null;
  return h("dl.kv.scores",
    r ? h("dt", h("span.score.you", String(r.score)), " You") : null,
    r ? h("dd", r.note || "Your rating for the day.") : null,
    a ? h("dt", h("span.score.ai", String(a.score)), " Assistant") : null,
    a ? h("dd", a.why || "") : null);
}

// One day on a taller clock: every hour marked, each block with its times.
function dayTimeline(blocks) {
  const [lo, hi] = hourSpan(blocks, Math.min(...blocks.map(b => b.start)), Math.max(...blocks.map(blkEnd)));
  const screen = blocks.some(b => b.layer === "screen");
  const place = blocks.some(b => b.layer === "place");
  return h("div.day-clock", { style: { "--span": String(hi - lo) }, "aria-hidden": "true" },
    hourGutter(lo, hi, 1),
    h("span.cal-body", blocks.map(b => blockEl(b, lo, hours => [
      h("span.blk-time", blkWhen(b)), " ",
      h("span.blk-name", blkName(b)),
      b.detail && hours >= 0.9 ? h("span.blk-detail", b.detail) : null,
      hours >= 1.2 && blkFacts(b) ? h("span.blk-detail", blkFacts(b)) : null,
    ], screen, place))));
}

// The day's numbers from the watch, phone and computer, when any came in.
function measuredRows(m) {
  if (!m || !Object.keys(m).length) return null;
  const mins = x => x >= 60 ? `${Math.floor(x / 60)} h ${pad(Math.round(x % 60))}` : `${Math.round(x)} min`;
  const rows = [
    m.sleep_h != null ? ["Sleep", `${num(m.sleep_h)} h${m.bed ? ` · ${m.bed}–${m.wake}` : ""}${m.sleep_deep_h ? ` · deep ${num(m.sleep_deep_h)}` : ""}${m.sleep_rem_h ? ` · REM ${num(m.sleep_rem_h)}` : ""}`] : null,
    m.resting_hr != null ? ["Resting HR", `${Math.round(m.resting_hr)} bpm`] : null,
    m.hrv != null ? ["HRV", `${Math.round(m.hrv)} ms`] : null,
    m.steps != null ? ["Steps", Math.round(m.steps).toLocaleString()] : null,
    m.active_kcal != null ? ["Active energy", `${Math.round(m.active_kcal)} kcal`] : null,
    m.exercise_min != null ? ["Exercise", mins(m.exercise_min)] : null,
    m.workout_min != null ? ["Workouts", `${m.workouts} · ${mins(m.workout_min)}`] : null,
    m.screen_mac_min != null ? ["Mac screen", mins(m.screen_mac_min)] : null,
    m.screen_iphone_min != null ? ["iPhone screen", mins(m.screen_iphone_min)] : null,
  ].filter(Boolean);
  return rows.length ? h("dl.kv.measured", rows.flatMap(([k, v]) => [h("dt", k), h("dd", v)])) : null;
}

// A day opened from the calendar: across (lanes left to right, what happened
// in order, the numbers) or down (the tall clock). The choice is remembered.
const DAY_VIEW_KEY = "daylog.dayView";
function daySheet(day) {
  let mode = "across";
  try { mode = localStorage.getItem(DAY_VIEW_KEY) || mode; } catch { /* private mode */ }
  const blocks = [...day.blocks].sort((a, b) => a.start - b.start);
  const times = blocks.map(b => h("li", `${blkWhen(b)} ${blkName(b)}${blkFacts(b) ? ` (${blkFacts(b)})` : ""}`));
  const more = h("div");
  const btn = h("button.btn", { type: "button", onclick: () => { btn.remove(); load(more, () => api(`/api/journal/${day.date}`), j => more.append(dayDetail(j, { summary: false, scores: false }))); } }, "Details & transcript");
  const pick = h("div.seg", { role: "group", "aria-label": "Day layout" }, [["across", "Across"], ["down", "Down"]].map(([id, t]) =>
    h("button", { type: "button", "aria-pressed": String(id === mode), onclick: () => { try { localStorage.setItem(DAY_VIEW_KEY, id); } catch { /* private mode */ } daySheet(day); } }, t)));
  const across = mode === "across";
  openSheet(`${weekday(day.date)}, ${short(day.date)}`, h("div.stack-lg",
    h("div.row.between", scoreRows(day) || h("span"), blocks.length ? pick : null),
    day.summary ? md(day.summary.replace(/^#{1,4}\s*\d{1,2}:\d{2}\s*$/gm, "").trim()) : empty(null, "No summary."),
    across && (blocks.length || day.heart?.length) ? dayLanes(day, blocks) : null,
    across ? h("div.day-split", blocks.length ? h("div", h("h3.label", "What happened, in order"), dayStory(blocks)) : null,
      h("div", h("h3.label", "The day in numbers"), dayNumbers(day))) : null,
    !across ? measuredRows(day.measured) : null,
    !across && blocks.length ? dayTimeline(blocks) : null,
    times.length ? h("ul.times.sr-only", times) : null,
    whereYouWere(day.date, blocks),
    h("div", btn, more)));
  sheet.classList.toggle("wide", across);
}

// Lanes left to right: sleep, activities, heart, where, screen. Tapping or
// hovering anything says what it is on the line under them.
function dayLanes(day, blocks) {
  const heart = day.heart || [];
  // The axis runs from the first thing that happened to the last; the heart
  // line overnight is cut to it (the series covers it when nothing else does).
  const done = blocks.filter(b => b.layer !== "sleep").flatMap(b => [b.start, blkEnd(b)]);
  const ends = done.length ? done : heart.map(p => p[0]);
  const wake = blocks.find(b => b.facts?.part === "wake"), bed = blocks.find(b => b.facts?.part === "bed");
  if (wake) ends.push(wake.end - 0.75); if (bed) ends.push(bed.start + 0.75);
  const lo = Math.max(4, Math.floor(Math.min(...ends, 8))), hi = Math.min(28, Math.ceil(Math.max(...ends, 20)));
  const W = hi - lo, x = t => (Math.max(lo, Math.min(hi, t)) - lo) / W * 100;
  const readout = h("div.lane-readout", { "aria-live": "polite" }, "Tap or hover anything for details.");
  const say = text => () => { readout.textContent = text; };
  const grid = () => { const g = []; for (let t = Math.ceil(lo); t <= hi; t += W > 14 ? 2 : 1) g.push(h("i.lane-grid", { style: { left: `${x(t)}%` } })); return g; };
  // Roughly how much of a lane (%) a character of label takes: lanes are at
  // least 40px an hour (they scroll on a phone), ~900px on a wide screen.
  const charPct = 6.6 / Math.max(W * 40, 900) * 100;
  const fits = (b, text) => x(blkEnd(b)) - x(b.start) >= text.length * charPct + 2;
  const short = b => b.layer === "sleep" ? blkWhen(b) + (b.facts?.part === "wake" && b.facts.asleep_h != null ? ` · ${num(b.facts.asleep_h)} h` : "")
    : b.layer === "screen" ? (b.source === "iphone" ? "iPhone" : "Mac") : b.layer === "place" ? (b.detail || "") : blkName(b);
  const tell = b => `${blkWhen(b)} · ${blkName(b)}${b.layer === "activity" && b.detail ? ` — ${b.detail}` : ""}${blkFacts(b) ? ` · ${blkFacts(b)}` : ""}`;
  const quiet = b => b.label === "travel" && b.facts?.minutes >= 30 && (b.facts.km || 0) / (b.facts.minutes / 60) < 4;
  function lane(label, items, cls = "") {
    let free = -1; // how far right the last outside label reaches (%)
    const els = [];
    for (const b of items) {
      const left = x(b.start), width = Math.max(0.6, x(blkEnd(b)) - left), text = short(b);
      const travel = b.layer === "place" && b.label === "travel";
      const inside = !travel && text && fits(b, text);
      const kind = b.layer === "sleep" ? ".sleep" : b.layer === "screen" ? ".screen" : b.layer === "place" ? (travel ? (quiet(b) ? ".travel.quiet" : ".travel") : ".place") : "";
      const mark = ({ estimated: ".est", guessed: ".guess", booked: ".booked" })[timeKind(b)] || "";
      const hue = b.layer === "sleep" ? 250 : b.layer === "place" ? 150 : b.layer === "screen" ? (b.source === "iphone" ? 330 : 25) : b.hue ?? 210;
      els.push(h(`button.lb${kind}${mark}${b.facts?.training ? ".train" : ""}`, { type: "button", style: { left: `${left}%`, width: `${width}%`, "--h": String(hue) },
        title: tell(b), onmouseenter: say(tell(b)), onfocus: say(tell(b)), onclick: say(tell(b)) }, inside ? text : ""));
      if (!inside && text && !travel) {
        const need = text.length * charPct + 1;
        const at = b.facts?.part === "bed" ? left - need - 0.5 : left + width + 0.5;
        const clear = !items.some(o => o !== b && x(o.start) < at + need && x(blkEnd(o)) > at);
        if (clear && at > free && at >= 0 && at + need <= 100) { els.push(h("span.lb-out", { style: { left: `${at}%` } }, text)); free = at + need; }
      }
    }
    return [h("span.lane-name", label), h(`div.lane${cls}`, grid(), els)];
  }
  // Activities that overlap go on rows of their own.
  const rows = [];
  for (const b of blocks.filter(b => b.layer === "activity")) {
    const row = rows.find(r => blkEnd(r.at(-1)) <= b.start + 0.01);
    row ? row.push(b) : rows.push([b]);
  }
  const axis = [];
  for (let t = Math.ceil(lo); t <= hi; t += W > 14 ? 2 : 1) axis.push(h("span", { style: { left: `${x(t)}%` } }, pad(t % 24)));
  const lanes = h("div.lanes", { style: { "--hours": String(W) } },
    h("span"), h("div.lane-axis", axis),
    lane("Sleep", blocks.filter(b => b.layer === "sleep")),
    ...(rows.length ? rows : [[]]).flatMap((r, i) => lane(i ? "" : "Activities", r)),
    heartLane(heart.filter(p => p[0] >= lo && p[0] <= hi), blocks.filter(b => b.layer === "activity" && b.source === "watch"), x, lo, hi, grid, say),
    blocks.some(b => b.layer === "place") ? lane("Where", blocks.filter(b => b.layer === "place")) : null,
    blocks.some(b => b.layer === "screen") ? lane("Screen", blocks.filter(b => b.layer === "screen"), ".thin") : null);
  const scroll = h("div.lanes-scroll", lanes);
  // On a narrow screen the lanes scroll: start at the morning.
  if (wake) requestAnimationFrame(() => { scroll.scrollLeft = Math.max(0, (x(wake.end - 0.5) / 100) * (scroll.scrollWidth - 70)); });
  return h("div.stack", scroll, readout);
}

// Heart rate through the day as a line (per 5 minutes, the band is each slot's
// low to high), workouts shaded under it. Without the series, each workout's
// average and peak.
function heartLane(points, workouts, x, lo, hi, grid, say) {
  const shade = workouts.map(b => h("i.lane-shade", { style: { left: `${x(b.start)}%`, width: `${x(blkEnd(b)) - x(b.start)}%` } }));
  if (!points.length) {
    const marks = workouts.filter(b => b.facts?.hr_avg).map(b => h("button.hr-mark", { type: "button", style: { left: `${x((b.start + blkEnd(b)) / 2)}%` },
      onclick: say(`${blkName(b)}: ${b.facts.hr_avg} bpm average, ${b.facts.hr_max} peak`), onmouseenter: say(`${blkName(b)}: ${b.facts.hr_avg} bpm average, ${b.facts.hr_max} peak`) },
      `♥ ${b.facts.hr_avg}·${b.facts.hr_max}`));
    return [h("span.lane-name", "Heart"), h("div.lane.heart.none", grid(), shade, marks,
      h("span.lane-hint", marks.length ? "" : "Heart rate through the day isn't coming in yet (see Settings → Health setup)."))];
  }
  const top = Math.max(130, ...points.map(p => p[3])), bottom = Math.min(50, ...points.map(p => p[2]));
  const y = v => ((top - v) / (top - bottom) * 100).toFixed(2);
  const X = t => (x(t) * 10).toFixed(1);
  // Break the line where the watch was off for more than 20 minutes.
  const runs = [];
  for (const p of points) { const r = runs.at(-1); r && p[0] - r.at(-1)[0] <= 1 / 3 ? r.push(p) : runs.push([p]); }
  const line = runs.map(r => `M${r.map(p => `${X(p[0])},${y(p[1])}`).join("L")}`).join("");
  const band = runs.map(r => `M${r.map(p => `${X(p[0])},${y(p[3])}`).join("L")}L${[...r].reverse().map(p => `${X(p[0])},${y(p[2])}`).join("L")}Z`).join("");
  const peak = points.reduce((a, p) => p[3] > a[3] ? p : a);
  const svg = h("span.heart-svg");
  svg.innerHTML = `<svg viewBox="0 0 1000 100" preserveAspectRatio="none" aria-hidden="true">
    ${[60, 100, 140].filter(v => v > bottom && v < top).map(v => `<line x1="0" x2="1000" y1="${y(v)}" y2="${y(v)}" class="hr-grid"/>`).join("")}
    <path d="${band}" class="hr-band"/><path d="${line}" class="hr-line"/></svg>`;
  const ticks = [60, 100, 140].filter(v => v > bottom && v < top).map(v => h("span.hr-tick", { style: { top: `${y(v)}%` } }, String(v)));
  const cross = h("i.hr-cross", { hidden: true });
  const lane = h("div.lane.heart", grid(), shade, svg, ticks, cross,
    h("span.hr-peak", { style: { left: `${x(peak[0])}%`, top: `${y(peak[3])}%` } }, `${peak[3]}`));
  const show = e => {
    const r = lane.getBoundingClientRect();
    const t = lo + (e.clientX - r.left) / r.width * (hi - lo);
    const p = points.reduce((a, q) => Math.abs(q[0] - t) < Math.abs(a[0] - t) ? q : a);
    if (Math.abs(p[0] - t) > 0.25) return;
    cross.hidden = false; cross.style.left = `${x(p[0])}%`;
    say(`${clock(p[0])} · heart ${p[1]} bpm (${p[2]}–${p[3]})`)();
  };
  lane.addEventListener("pointermove", show);
  lane.addEventListener("pointerdown", show);
  lane.addEventListener("pointerleave", () => { cross.hidden = true; });
  return [h("span.lane-name", "Heart"), lane];
}

// What happened, in order: woke, each session, the places and trips the
// phone saw, bed. A stay an activity was timed from isn't said twice.
function dayStory(blocks) {
  const items = [];
  const timedFrom = blocks.filter(b => b.layer === "activity" && b.source === "phone");
  for (const b of blocks) {
    const end = blkEnd(b);
    if (b.layer === "sleep") {
      if (b.facts?.part === "wake") items.push({ t: b.end, hue: 250, what: "Woke up", more: blkFacts(b), tag: "watch" });
      else if (b.facts?.part === "bed") items.push({ t: b.start, hue: 250, what: "Went to bed", tag: "watch" });
    } else if (b.layer === "activity") {
      const facts = blkFacts(b);
      items.push({ t: b.start, end, hue: b.hue ?? 210, what: blkName(b), kind: timeKind(b),
        more: [b.detail, facts.replace(/^(watch|timed by your phone)( · )?/, "")].filter(Boolean).join(" · "),
        tag: b.source === "watch" ? "watch" : b.source === "phone" ? "phone" : b.time === "booked" ? "booked" : "" });
    } else if (b.layer === "place" && b.label === "travel") {
      if ((b.facts?.minutes || 0) < 15) continue;
      const slow = (b.facts.km || 0) / (b.facts.minutes / 60) < 4 && b.facts.minutes >= 30;
      items.push(slow ? { t: b.start, end, hue: 0, what: "Phone quiet", more: "no stays recorded here; not a drive" }
        : { t: b.start, end, hue: 40, what: `On the move, ${travelTime(b.facts.minutes)}`, more: `${b.detail} · ${num(b.facts.km)} km`, tag: "phone" });
    } else if (b.layer === "place") {
      if (end - b.start < 1 / 3 || end >= 27.9 || timedFrom.some(a => Math.abs(a.start - b.start) < 0.03)) continue;
      items.push({ t: b.start, end, hue: 150, what: b.detail ? `At ${b.detail}${b.facts?.guess ? "?" : ""}` : b.facts?.map ? `Maybe ${b.facts.map}` : "Somewhere without a name",
        more: b.facts?.guess ? "named from your note" : b.detail ? "" : "name it below", tag: "phone" });
    }
  }
  items.sort((a, b) => a.t - b.t);
  return h("ol.story", items.map(i => h("li",
    h("span.story-t", `${MARK[i.kind] || ""}${clock(i.t)}${i.end ? `–${clock(i.end)}` : ""}`),
    h("i.story-dot", { style: { "--h": String(i.hue) } }),
    h("span", h("b", i.what.charAt(0).toUpperCase() + i.what.slice(1)), i.tag ? h(`span.story-tag.${i.tag}`, i.tag) : null,
      i.kind === "estimated" || i.kind === "guessed" ? h("span.story-tag", "estimated") : null,
      i.more ? h("span.story-more", i.more) : null))));
}

// The day's numbers as tiles: last night's sleep, heart, movement, screen.
function dayNumbers(day) {
  const m = day.measured || {}, r = day.heart_range || {};
  const mins = x => x >= 60 ? `${Math.floor(x / 60)} h ${pad(Math.round(x % 60))}` : `${Math.round(x)} min`;
  const tile = (k, v, unit, d, extra) => h("div.dtile", h("span.dtile-k", k), h("span.dtile-v", v, unit ? h("small", ` ${unit}`) : null), extra || null, d ? h("span.dtile-d", d) : null);
  const range = r.min != null && r.max != null ? h("span.hr-range", { "aria-hidden": "true" },
    h("i", { style: { left: `${(r.min - 40) / 1.4}%`, width: `${(r.max - r.min) / 1.4}%` } }),
    r.avg != null ? h("b", { style: { left: `${(r.avg - 40) / 1.4}%` } }) : null) : null;
  const tiles = [
    m.sleep_h != null ? tile("Sleep (last night)", num(m.sleep_h), "h", [m.bed ? `${m.bed}–${m.wake}` : "", m.sleep_deep_h ? `deep ${num(m.sleep_deep_h)}` : "", m.sleep_rem_h ? `REM ${num(m.sleep_rem_h)}` : ""].filter(Boolean).join(" · ")) : null,
    m.resting_hr != null || r.avg != null ? tile("Heart", m.resting_hr != null ? String(Math.round(m.resting_hr)) : String(r.avg), m.resting_hr != null ? "resting" : "avg",
      [r.min != null ? `${r.min} low · ${r.avg} avg · ${r.max} high` : "", m.hrv != null ? `HRV ${Math.round(m.hrv)} ms` : ""].filter(Boolean).join(" · "), range) : null,
    m.steps != null ? tile("Movement", Math.round(m.steps).toLocaleString(), "steps", [m.active_kcal != null ? `${Math.round(m.active_kcal)} active kcal` : "", m.exercise_min != null ? `${mins(m.exercise_min)} exercise` : "", m.workout_min != null ? `${m.workouts} workout${m.workouts === 1 ? "" : "s"}, ${mins(m.workout_min)}` : ""].filter(Boolean).join(" · ")) : null,
    m.screen_min != null ? tile("Screen", mins(m.screen_min), "", [m.screen_iphone_min != null ? `iPhone ${mins(m.screen_iphone_min)}` : "", m.screen_mac_min != null ? `Mac ${mins(m.screen_mac_min)}` : ""].filter(Boolean).join(" · ")) : null,
  ].filter(Boolean);
  return tiles.length ? h("div.dtiles", tiles) : empty(null, "Nothing measured that day.");
}

// Where the phone says you were that day (the green strip), each stay by
// name; one at no known place (half an hour or more) can be named (POST
// /api/places/from-stay): it joins the places tree and every stay there takes
// the name, so activities and travel times can use it.
const STAY_KINDS = [["food", "Food / café"], ["stay", "Where I sleep"], ["venue", "Venue / school / gym"],
  ["fly_site", "Fly site"], ["surf_spot", "Surf spot"], ["wave_pool", "Wave pool"], ["wind_spot", "Kite / wind spot"],
  ["dive_site", "Dive site / cenote"], ["beach", "Beach"], ["viewpoint", "Viewpoint"], ["hike", "Hike / trail"],
  ["transit", "Transit"], ["other", "Other"]];
function whereYouWere(date, blocks) {
  const stays = blocks.filter(b => b.layer === "place" && b.label !== "travel");
  if (!stays.length) return null;
  const unnamed = stays.some(b => !b.detail && b.facts?.lat != null && blkEnd(b) - b.start >= 0.25);
  const all = h("div");
  const allBtn = unnamed ? h("button.btn.sm", { type: "button", onclick: () => {
    allBtn.remove();
    load(all, () => api(`/api/places/day-card?date=${date}`), d => all.append(d.card ? dayPlacesCard(d.card, () => { S.homeStale = true; })
      : empty(null, d.looking ? "Still looking these up on the map; try again in a few minutes." : "Nothing here left to name.")));
  } }, "Name them all") : null;
  return h("div.stack", h("div.row.between", h("div.faint", { style: { "font-size": "12.5px" } }, "Where you were (the green strip)"), allBtn), all, stays.map(b => {
    const label = b.detail ? `${b.detail}${b.facts?.guess ? " (from your note)" : ""}` : b.facts?.map ? `maybe ${b.facts.map}` : `somewhere unnamed, near ${num(b.facts?.lat, 3)}, ${num(b.facts?.lon, 3)}`;
    const line = h("span", `${clock(b.start)}–${clock(blkEnd(b))} · ${label}`);
    if (b.detail || !b.facts || b.facts.lat == null || blkEnd(b) - b.start < 0.5) return h("div", line);
    const res = h("div");
    const name = h("input.input", { placeholder: "What is it? e.g. the climbing gym", "aria-label": "Place name", maxlength: 80 });
    const kind = h("select.input", { "aria-label": "Kind of place" }, STAY_KINDS.map(([v, t]) => h("option", { value: v }, t)));
    const save = h("button.btn.primary", { type: "button" }, "Save");
    const form = h("div.stack", { hidden: true }, name, h("div.btns", kind, save));
    const open = h("button.btn.ghost", { type: "button", onclick: () => {
      form.hidden = !form.hidden;
      if (!form.hidden) { if (!form.dataset.map) { form.dataset.map = "1"; form.prepend(spotMap(b.facts.lat, b.facts.lon)); } name.focus(); }
    } }, "Name it");
    save.addEventListener("click", () => {
      if (!name.value.trim()) { name.focus(); return; }
      runSlow({
        target: res, button: save, label: "Saving the place…",
        call: () => post("/api/places/from-stay", { date, lat: b.facts.lat, lon: b.facts.lon, name: name.value.trim(), kind: kind.value }),
        render: r => { form.hidden = true; open.hidden = true; res.append(okMsg(r.message || "Saved.")); S.homeStale = true; },
      });
    });
    return h("div", h("div.row.between", line, open), form, res);
  }));
}

// A spot on a map: satellite by default (what's actually there), or the
// street map; a dot where the phone was and a ring of about 50 m around it. Tiles
// come from Esri (imagery) and OpenStreetMap, loaded by this browser only
// when a spot is shown. Street View and Apple Maps open in their own apps.
const MAP_TILES = {
  sat: (z, x, y) => `https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/${z}/${y}/${x}`,
  map: (z, x, y) => `https://tile.openstreetmap.org/${z}/${x}/${y}.png`,
};
function spotMap(lat, lon) {
  let z = 17, layer = "sat";
  const view = h("div.spot-map", { role: "img", "aria-label": `Map around ${lat.toFixed(4)}, ${lon.toFixed(4)}` });
  const credit = h("span.spot-credit");
  function draw() {
    const n = 2 ** z, r = lat * Math.PI / 180;
    const fx = (lon + 180) / 360 * n, fy = (1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2 * n;
    const tx = Math.floor(fx), ty = Math.floor(fy);
    const tiles = h("div.spot-tiles", { style: { left: `calc(50% - ${((fx - tx + 2) * 256).toFixed(1)}px)`, top: `calc(50% - ${((fy - ty + 1) * 256).toFixed(1)}px)` } });
    for (let dy = -1; dy <= 1; dy++) for (let dx = -2; dx <= 2; dx++) {
      tiles.append(h("img", { src: MAP_TILES[layer](z, (tx + dx + n) % n, ty + dy), alt: "", loading: "lazy", draggable: "false",
        style: { left: `${(dx + 2) * 256}px`, top: `${(dy + 1) * 256}px` } }));
    }
    const metresPerPx = 156543.03 * Math.cos(r) / n;
    const ring = Math.max(14, 2 * 50 / metresPerPx); // about how sure a phone fix is
    fill(view, tiles, h("i.spot-ring", { style: { width: `${ring}px`, height: `${ring}px` } }), h("i.spot-dot"));
    credit.textContent = layer === "sat" ? "Imagery © Esri" : "© OpenStreetMap";
  }
  draw();
  const zoom = d => h("button.btn.ghost.sm", { type: "button", "aria-label": d > 0 ? "Zoom in" : "Zoom out", onclick: () => { z = Math.min(19, Math.max(13, z + d)); draw(); } }, d > 0 ? "+" : "−");
  const ll = `${lat.toFixed(6)},${lon.toFixed(6)}`;
  return h("div.stack.spot",
    view,
    h("div.row.between.wrap",
      h("div.row", seg([["sat", "Satellite"], ["map", "Map"]], layer, v => { layer = v; draw(); }, "Map style"), zoom(-1), zoom(1)),
      h("div.row",
        h("a.btn.ghost.sm", { href: `https://www.google.com/maps/@?api=1&map_action=pano&viewpoint=${ll}`, target: "_blank", rel: "noopener" }, "Street View"),
        h("a.btn.ghost.sm", { href: `https://maps.apple.com/?ll=${ll}&q=${encodeURIComponent("This spot")}&t=k`, target: "_blank", rel: "noopener" }, "Open in Maps"))),
    credit);
}

// "Where is this?" on Home: one spot at a time that the phone kept stopping
// at and that has no name (GET /api/places/unnamed), with a map to jog the
// memory. Name it, say it isn't worth naming, or Later (three days).
const SPOT_LATER_KEY = "daylog.spotsLater";
async function loadSpots() {
  const c = S.hWhere;
  if (!c) return;
  let later = 0;
  try { later = +(localStorage.getItem(SPOT_LATER_KEY) || 0); } catch { /* private mode */ }
  if (Date.now() < later) { c.hidden = true; return; }
  try {
    const d = await api("/api/places/day-card");
    if (d.card) { drawDayCard(d.card); return; }
    const u = await api("/api/places/unnamed");
    S.spots = u.spots || []; S.spotAt = 0;
    drawSpot();
  } catch { c.hidden = true; }
}

// Home's card for the latest recent day with places to name: every stop's
// guess filled in, one Save. While the map is still being asked (slow public
// servers, in the background), it checks again for a few minutes.
function drawDayCard(card, tries = 0) {
  const c = S.hWhere;
  c.hidden = false;
  c.head.querySelector("h2").textContent = `Name ${weekday(card.date)}'s places`;
  fill(c.body, dayPlacesCard(card, () => { setTimeout(loadSpots, 1200); }));
  if (card.looking && tries < 8) {
    clearTimeout(S.dayCardPoll);
    S.dayCardPoll = setTimeout(async () => {
      if (c.hidden || c.querySelector("input:focus, select:focus")) return;
      try {
        const d = await api(`/api/places/day-card?date=${card.date}`);
        if (d.card) drawDayCard(d.card, tries + 1);
      } catch { /* try again on the next visit */ }
    }, 45000);
  }
}

// A day's stops with their guesses: tick to save with the name and kind
// shown (edit either), untick to never be asked about that spot again.
function dayPlacesCard(card, done) {
  const res = h("div");
  const rows = card.rows.map(r => {
    const tick = h("input", { type: "checkbox", "aria-label": "Save this place", checked: !!r.name });
    const name = h("input.input", { value: r.name, placeholder: "What is it?", "aria-label": "Place name", maxlength: 80,
      oninput: () => { tick.checked = !!name.value.trim(); } });
    const kind = h("select.input", { "aria-label": "Kind of place" }, STAY_KINDS.map(([v, t]) => h("option", { value: v, selected: v === (STAY_KINDS.some(([k]) => k === r.kind) ? r.kind : "other") }, t)));
    const mapBox = h("div");
    const mapBtn = h("button.btn.ghost.sm", { type: "button", onclick: () => {
      if (!mapBox.childElementCount) mapBox.append(spotMap(r.lat, r.lon)); else mapBox.replaceChildren();
    } }, "Map");
    const hours = r.hours >= 1 ? `${num(r.hours)} h` : `${Math.round(r.hours * 60)} min`;
    const el = h("div.place-row",
      h("label.place-when", tick, h("span", `${r.times.join(", ")} · ${hours}`)),
      h("div.place-edit", name, kind, mapBtn),
      r.why ? h("div.place-why", r.sure ? r.why : `${r.why}? check it`) : h("div.place-why", "No guess: name it, or untick to skip it."),
      mapBox);
    return { r, tick, name, kind, el };
  });
  const save = h("button.btn.primary", { type: "button" }, "Save");
  save.addEventListener("click", () => {
    const blank = rows.find(x => x.tick.checked && !x.name.value.trim());
    if (blank) { blank.name.focus(); return; }
    const named = rows.filter(x => x.tick.checked).map(x => ({ lat: x.r.lat, lon: x.r.lon, also: x.r.also || [], name: x.name.value.trim(), kind: x.kind.value }));
    const skip = rows.filter(x => !x.tick.checked).flatMap(x => [{ lat: x.r.lat, lon: x.r.lon }, ...(x.r.also || []).map(([lat, lon]) => ({ lat, lon }))]);
    runSlow({
      target: res, button: save, label: "Saving the places…",
      call: () => post("/api/places/day-card", { date: card.date, named, skip }),
      render: d => { res.append(okMsg(d.message || "Saved.")); S.homeStale = true; save.disabled = true; setTimeout(done, 1200); },
    });
  });
  const later = h("button.btn.ghost", { type: "button", onclick: () => {
    try { localStorage.setItem(SPOT_LATER_KEY, String(Date.now() + 3 * 864e5)); } catch { /* private mode */ }
    if (S.hWhere) S.hWhere.hidden = true;
  } }, "Later");
  const extra = [card.folded ? `${card.folded} quick stop${card.folded === 1 ? "" : "s"} counted as part of a trip` : "",
    card.minor ? `${card.minor} short stop${card.minor === 1 ? "" : "s"} not worth asking about` : ""].filter(Boolean).join(" · ");
  return h("div.stack",
    h("p.muted", `${weekday(card.date)} ${short(card.date)}: ${card.rows.length} place${card.rows.length === 1 ? "" : "s"} your phone stopped at. Guesses are filled in; untick any you don't want named and it won't ask again.`),
    extra ? h("p.faint", { style: { "font-size": "12.5px" } }, extra) : null,
    card.looking ? h("p.faint", { style: { "font-size": "12.5px" } }, `Still asking the map about ${card.looking} of them; guesses fill in as they arrive.`) : null,
    rows.map(x => x.el),
    h("div.btns", save, later), res);
}
function drawSpot() {
  const c = S.hWhere, sp = (S.spots || [])[S.spotAt];
  if (!sp) { c.hidden = true; return; }
  c.hidden = false;
  c.head.querySelector("h2").textContent = "Where is this?";
  const done = () => { S.spots.splice(S.spotAt, 1); S.spotAt = 0; drawSpot(); };
  fill(c.body, spotAsk(sp, done, S.spots.length > 1 ? () => { S.spotAt = (S.spotAt + 1) % S.spots.length; drawSpot(); } : null));
}
function spotAsk(sp, done, another) {
  const last = sp.stays[sp.stays.length - 1];
  const hours = sp.hours >= 1 ? `${num(sp.hours)} h` : `${Math.round(sp.hours * 60)} min`;
  const lede = `Your phone stopped here on ${sp.days.length} day${sp.days.length === 1 ? "" : "s"}, ${hours} in all. What is it?`;
  const stays = h("ul.spot-stays", sp.stays.slice(-3).reverse().map(st => h("li", `${weekday(st.date, 3)} ${short(st.date)} · ${st.from}–${st.to}`)));
  const res = h("div");
  const name = h("input.input", { placeholder: "e.g. the flight school, my Airbnb", "aria-label": "Place name", maxlength: 80 });
  const kind = h("select.input", { "aria-label": "Kind of place" }, STAY_KINDS.map(([v, t]) => h("option", { value: v }, t)));
  const save = h("button.btn.primary", { type: "button" }, "Save");
  save.addEventListener("click", () => {
    if (!name.value.trim()) { name.focus(); return; }
    runSlow({
      target: res, button: save, label: "Saving the place…",
      call: () => post("/api/places/from-stay", { date: last.date, lat: sp.lat, lon: sp.lon, name: name.value.trim(), kind: kind.value }),
      render: r => { res.append(okMsg(r.message || "Saved.")); S.homeStale = true; setTimeout(done, 1400); },
    });
  });
  const skip = h("button.btn.ghost", { type: "button", onclick: () => runSlow({
    target: res, button: skip, label: "…",
    call: () => post("/api/places/skip-spot", { lat: sp.lat, lon: sp.lon }),
    render: () => done(),
  }) }, "Not worth naming");
  const later = h("button.btn.ghost", { type: "button", onclick: () => {
    try { localStorage.setItem(SPOT_LATER_KEY, String(Date.now() + 3 * 864e5)); } catch { /* private mode */ }
    S.hWhere.hidden = true;
  } }, "Later");
  return h("div.stack", h("p.muted", lede), spotMap(sp.lat, sp.lon), stays,
    name, h("div.btns", kind, save), h("div.btns", skip, another ? h("button.btn.ghost", { type: "button", onclick: another }, "Another") : null, later), res);
}

// ================================================================ LOG

let rec = null; // { recorder, stream, chunks, t0, iv, mime }

function initLog() {
  const root = $("#log");
  const note = card(1, "New note");
  const result = h("section.card", { id: "log-result", style: { order: "2" }, hidden: true, "aria-live": "polite" });
  const recent = card(3, "Recent days");
  fill(root, h("div.grid", h("div.col", note, result), h("div.col", recent)));

  // day picker
  const picker = h("div.scroller", { role: "group", "aria-label": "Which day this note is for" });
  const hint = h("p.muted", { style: { "font-size": "13px", "margin-top": "8px", "min-height": "20px" } });
  const t = todayIso();
  const pick = v => {
    S.logDate = v;
    picker.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.v === (v || ""))));
    hint.textContent = v ? `Backdating: this note goes to ${weekday(v)}, ${short(v)}.` : "Goes to today (before the day cutoff, the night before).";
  };
  for (let i = 0; i < 7; i++) {
    const d = addDays(t, -i);
    const v = i === 0 ? "" : d;
    picker.append(h("button.daychip", { type: "button", "data-v": v, onclick: () => pick(v || null) },
      h("b", i === 0 ? "Today" : i === 1 ? "Yesterday" : weekday(d, 3)), h("span", short(d))));
  }
  pick(null);

  // recorder
  const recBtn = h("button.rec-btn", { type: "button", "aria-label": "Record a voice note" }, icon("mic"));
  const time = h("div.rec-time.num", { "aria-hidden": "true" });
  const recHint = h("div.rec-hint", "Tap to record. Tap again to stop and log it.");
  const cancel = h("button.btn.ghost", { type: "button", hidden: true }, "Discard");
  recBtn.addEventListener("click", () => (rec ? stopRec(true) : startRec()));
  cancel.addEventListener("click", () => stopRec(false));
  const canRecord = !!(navigator.mediaDevices && window.MediaRecorder);
  if (!canRecord) { recBtn.disabled = true; recHint.textContent = "This browser can't record audio here. Type the note below."; }

  // text
  const ta = h("textarea.textarea", { id: "log-text", rows: 3, placeholder: "Surfed Uluwatu at dawn, 2 hours, shoulder-high. Nasi campur for lunch…", "aria-label": "Note text" });
  const logBtn = h("button.btn.primary", { type: "submit" }, "Log it");
  const form = h("form", { onsubmit: e => { e.preventDefault(); logText(ta, logBtn); } }, ta,
    h("div.compose-row", h("span.faint", { style: { "font-size": "12.5px" } }, "Same pipeline as a voice note."), logBtn));
  ta.addEventListener("keydown", e => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); logText(ta, logBtn); } });

  note.body.append(picker, hint, h("div.recorder", recBtn, time, recHint, cancel), h("div.or", "or type it"), form);
  Object.assign(S, { lRecBtn: recBtn, lTime: time, lRecHint: recHint, lCancel: cancel, lResult: result, lRecent: recent });
  loadRecent();
  catchUpNotes();
}

function pickMime() {
  const types = ["audio/webm;codecs=opus", "audio/mp4", "audio/webm", "audio/ogg;codecs=opus", "audio/ogg"];
  return types.find(t => MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(t)) || "";
}

async function startRec() {
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (e) {
    S.lRecHint.textContent = e && e.name === "NotAllowedError"
      ? "Microphone access was blocked. Allow it in Settings, or type the note."
      : "Couldn't start the microphone. Type the note instead.";
    return;
  }
  const mime = pickMime();
  let recorder;
  try { recorder = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined); }
  catch { recorder = new MediaRecorder(stream); }
  // The recorder's last block arrives during stop(), after stopRec has cleared
  // `rec`; pushing to this array (not rec.chunks) keeps it. iPhone Safari hands
  // over audio in large blocks, so dropping the last one lost most of a note
  // (2026-10-20: only the first 59 s arrived).
  const chunks = [];
  rec = { recorder, stream, chunks, t0: Date.now(), mime };
  recorder.ondataavailable = e => { if (e.data && e.data.size) chunks.push(e.data); };
  recorder.start(1000);
  S.lRecBtn.classList.add("on");
  fill(S.lRecBtn, icon("stop"));
  S.lRecBtn.setAttribute("aria-label", "Stop and log");
  S.lCancel.hidden = false;
  // iOS pauses the microphone when the app leaves the screen.
  S.lRecHint.textContent = S.logDate
    ? `Recording for ${weekday(S.logDate)}, ${short(S.logDate)}. Keep the app open; tap to stop.`
    : "Recording. Keep the app open; tap to stop.";
  const tick = () => {
    const s = Math.floor((Date.now() - rec.t0) / 1000);
    S.lTime.textContent = `${Math.floor(s / 60)}:${pad(s % 60)}`;
    if (s >= 15 * 60) stopRec(true); // stays well under the 20 MB limit
  };
  tick();
  rec.iv = setInterval(tick, 500);
}

function stopRec(send) {
  if (!rec) return;
  const r = rec;
  rec = null;
  clearInterval(r.iv);
  S.lRecBtn.classList.remove("on");
  fill(S.lRecBtn, icon("mic"));
  S.lRecBtn.setAttribute("aria-label", "Record a voice note");
  S.lCancel.hidden = true;
  S.lTime.textContent = "";
  S.lRecHint.textContent = "Tap to record. Tap again to stop and log it.";
  r.recorder.onstop = () => {
    r.stream.getTracks().forEach(t => t.stop());
    if (!send) { announce("Recording discarded."); return; }
    const type = (r.recorder.mimeType || r.mime || "audio/mp4").split(";")[0];
    const blob = new Blob(r.chunks, { type });
    if (!blob.size) { S.lRecHint.textContent = "Nothing was recorded. Try again."; return; }
    const q = S.logDate ? `?date=${S.logDate}` : "";
    const key = noteKey();
    sendNote(() => api(`/api/voice${q}`, { method: "POST", raw: blob, type, timeout: SLOW, key }), S.lRecBtn);
  };
  r.recorder.stop();
}

function noteKey() {
  return (crypto.randomUUID && crypto.randomUUID()) || `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

function logText(ta, btn) {
  const text = ta.value.trim();
  if (!text) { ta.focus(); return; }
  const key = noteKey();
  sendNote(() => api("/api/log", { method: "POST", body: { text, date: S.logDate }, timeout: SLOW, key }), btn)
    .then(r => { if (r) ta.value = ""; });
}

// Notes log in the background (see webapp/jobs.py): only the upload needs the
// app open. Closing it while a note is "logging" used to cut the request, show
// a failure for a note the server went on to log, and Retry logged it again.
const PENDING_KEY = "daylog.pendingNotes";
function pendingNotes() {
  try { return JSON.parse(localStorage.getItem(PENDING_KEY) || "[]"); } catch { return []; }
}
function setPending(ids) {
  try { localStorage.setItem(PENDING_KEY, JSON.stringify(ids)); } catch { /* private mode */ }
}

function sendNote(upload, button) {
  const box = S.lResult;
  box.hidden = false;
  box.scrollIntoView({ behavior: "smooth", block: "nearest" });
  return runSlow({
    target: box, label: "Uploading…", call: upload, button,
    render: r => {
      setPending([...new Set([...pendingNotes(), r.job])]);
      watchNote(r.job);
    },
  });
}

function showLogging(box) {
  fill(box, h("div.progress", { role: "status" },
    h("div.row", h("span", "Logging… you can close the app.")),
    h("div.progress-bar")));
}

async function watchNote(id) {
  const box = S.lResult;
  box.hidden = false;
  showLogging(box);
  for (let tries = 0; tries < 200; tries++) {
    if (document.visibilityState !== "visible") return; // resumes on return (catchUpNotes)
    let job;
    try { job = await api(`/api/jobs/${id}`); } catch (e) {
      if (e.status === 404) { finishNote(id, null, "Not saved — please send it again."); return; }
      await sleep(4000);
      continue;
    }
    if (job.status === "done") { finishNote(id, job.result); return; }
    if (job.status === "failed") {
      const said = job.result && (job.result.transcript || job.result.text);
      finishNote(id, null, (job.result && job.result.message) || "Not saved — please send it again.", said);
      return;
    }
    await sleep(3000);
  }
}

const sleep = ms => new Promise(r => setTimeout(r, ms));

function finishNote(id, r, error, said) {
  setPending(pendingNotes().filter(x => x !== id));
  const box = S.lResult;
  box.hidden = false;
  fill(box);
  if (error) {
    box.append(errorBox(new ApiError(0, "failed", error)));
    // The recording was heard even if logging failed: keep the words.
    if (said) {
      const key = noteKey();
      box.append(h("blockquote", said), h("button.btn", {
        type: "button",
        onclick: () => sendNote(() => api("/api/log", { method: "POST", body: { text: said, date: S.logDate }, timeout: SLOW, key })),
      }, "Try again"));
    }
    loadRecent();
    return;
  }
  box.append(
    h("div.card-head", h("h2.label", `Logged · ${weekday(r.date)}, ${short(r.date)}`)),
    h("div.stack",
      r.transcript ? h("details.transcript", { style: { "margin-top": "0" } }, h("summary", "What you said"), h("blockquote", r.transcript)) : null,
      r.summary ? md(r.summary) : null,
      (r.notes || []).length ? h("ul.notes-list", r.notes.map(n => h("li", n))) : null,
      cardList(r.cards)));
  announce("Logged.");
  S.homeStale = true;
  if (r.cards && r.cards.length) refreshOpenCards();
  loadRecent();
}

// Back in the app: pick up notes that finished (or failed) while it was closed.
function catchUpNotes() {
  for (const id of pendingNotes()) watchNote(id);
}
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && S.lResult) catchUpNotes();
});

function loadRecent() {
  const body = S.lRecent.body;
  load(body, () => api("/api/journal"), d => {
    const days = d.days || [];
    if (!days.length) { body.append(empty("No days logged yet.", "Record or type your first note above.")); return; }
    body.append(h("div", days.map(dayRow)));
  });
}

function dayRow(d) {
  const meta = [d.location, d.notes ? plural(d.notes, "note") : ""].filter(Boolean).join(" · ");
  const body = h("div.day-body");
  const det = h("details.day",
    h("summary", icon("chev", "chev"), h("div", { style: { "min-width": "0", flex: "1" } },
      h("div.row.between", h("span.day-date", `${weekday(d.date, 3)}, ${short(d.date)}`), h("span.li-right", meta)),
      d.summary ? h("div.day-line", d.summary.replace(/^#+\s*\d{1,2}:\d{2}\s*/gm, "").replace(/\s+/g, " ").trim()) : null)),
    body);
  det.addEventListener("toggle", () => {
    if (det.open && !body.dataset.loaded) {
      body.dataset.loaded = "1";
      load(body, () => api(`/api/journal/${d.date}`), j => body.append(dayDetail(j, { summary: true })));
    }
  });
  return det;
}

function dayDetail(j, { summary, scores = true }) {
  const kv = h("dl.kv");
  const row = (k, v) => { if (v) kv.append(h("dt", k), h("dd", v)); };
  row("Where", typeof j.location === "object" ? fmtAny(j.location) : j.location);
  row("Felt", feltText(j.felt));
  row("Meals", (j.meals || []).length ? h("ul.notes-list", j.meals.map(m => h("li", fmtAny(m)))) : null);
  row("Wins", (j.milestones || []).map(m => (typeof m === "object" ? m.what : m)).join("; "));
  const out = h("div.stack");
  const recon = h("div");
  const rbtn = h("button.btn", { type: "button" }, "Rebuild from its notes");
  rbtn.addEventListener("click", () => runSlow({
    target: recon, button: rbtn, label: "Rebuilding the day from all its notes…",
    call: () => post("/api/reconcile", { date: j.date }),
    render: r => { recon.append(okMsg(r.message || "Rebuilt.")); S.homeStale = true; },
  }));
  add(out, [
    scores ? scoreRows(j) : null,
    (j.activities || []).length ? h("div.chips", j.activities.map(a => h("span.chip", actText(a)))) : null,
    kv.childNodes.length ? kv : null,
    summary && j.summary ? md(j.summary) : null,
    (j.told || []).length ? h("details.transcript", h("summary", "Transcript"), j.told.map(n => toldNote(j.date, n)))
      : j.transcript ? h("details.transcript", h("summary", "Transcript"), h("blockquote", j.transcript)) : null,
    h("div.btns", rbtn), recon,
  ]);
  return out;
}

// One note of a day, with a way to move it to the day it was really about
// (POST /api/journal/<date>/move): its words move and both days are rebuilt.
function toldNote(day, n) {
  const res = h("div");
  const when = h("input.input", { type: "date", max: todayIso(), value: day, "aria-label": "Day this note belongs to", style: { "max-width": "11em" } });
  const go = h("button.btn.primary", { type: "button" }, "Move");
  const form = h("div.btns", { hidden: true }, when, go);
  const open = h("button.btn.ghost", { type: "button", onclick: () => { form.hidden = !form.hidden; } }, "Move to another day");
  go.addEventListener("click", () => {
    const to = when.value;
    if (!to || to === day) { fill(res, h("p.muted", "Pick the day this note was about.")); return; }
    const what = n.heading ? `the ${n.heading} note` : "this note";
    if (!confirm(`Move ${what} from ${weekday(day, 3)} ${short(day)} to ${weekday(to, 3)} ${short(to)}? Both days are rebuilt from their notes.`)) return;
    runSlow({
      target: res, button: go, label: "Moving the note and rebuilding both days…",
      call: () => post(`/api/journal/${day}/move`, { index: n.index, heading: n.heading, to }),
      render: r => {
        form.hidden = true; open.hidden = true;
        res.append(okMsg(r.message || "Moved."));
        S.homeStale = true;
        if (S.lRecent) setTimeout(loadRecent, 2500);
      },
    });
  });
  return h("div", { style: { "margin-top": "8px" } },
    n.heading ? h("div.faint.num", { style: { "font-size": "12.5px" } }, n.heading) : null,
    h("blockquote", n.text), h("div.btns", open), form, res);
}

// ================================================================ CHAT

let chatBusy = false;

function initChat() {
  const root = $("#chat");
  const list = h("div.msgs", { role: "log", "aria-live": "polite", "aria-label": "Conversation" });
  const ta = h("textarea", { rows: 1, placeholder: "Ask anything", "aria-label": "Message", enterkeyhint: "send" });
  const send = h("button.send", { type: "submit", "aria-label": "Send", disabled: true }, icon("send"));
  const form = h("form", { onsubmit: e => { e.preventDefault(); sendChat(ta.value); } }, ta, send);
  const fit = () => { ta.style.height = "auto"; ta.style.height = `${Math.min(ta.scrollHeight, 200)}px`; send.disabled = chatBusy || !ta.value.trim(); };
  ta.addEventListener("input", fit);
  ta.addEventListener("keydown", e => {
    if (e.key === "Enter" && !e.shiftKey && !matchMedia("(pointer: coarse)").matches) { e.preventDefault(); sendChat(ta.value); }
  });
  fill(root, list, h("div.composer", form));
  Object.assign(S, { cList: list, cTa: ta, cSend: send, cFit: fit });
  loadChat();
}

function loadChat() {
  const list = S.cList;
  fill(list, h("div", { style: { padding: "16px 0" } }, skeleton()));
  api("/api/chat").then(d => {
    fill(list);
    const msgs = d.messages || [];
    if (!msgs.length) chatEmpty();
    else msgs.forEach(m => list.append(msgView(m)));
    scrollChat(false);
  }, e => fill(list, h("div", { style: { padding: "16px 0" } }, errorBox(e, loadChat))));
}

function chatEmpty() {
  const ideas = ["What should I do this afternoon?", "How did my week go?", "Find a freediving coach near me", "Move Austin back a week"];
  fill(S.cList, h("div.chat-empty",
    h("h2", "Ask the assistant"),
    h("p.muted", "It reads your journal, goals, itinerary and places, and can search the web. Anything it wants to change comes back as a card for you to confirm. Type /help for shortcuts."),
    h("div.suggest", ideas.map(q => h("button.btn", { type: "button", onclick: () => sendChat(q) }, q)))));
}

function timeLabel(at) {
  if (!at) return "";
  const d = new Date(at);
  if (Number.isNaN(+d)) return "";
  const t = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  return iso(d) === todayIso() ? t : `${short(iso(d))}, ${t}`;
}

function msgView(m, extra = {}) {
  const user = m.role === "user";
  const bubble = h("div.bubble", user ? m.text : md(m.text));
  const meta = [timeLabel(m.at), extra.cost ? `$${(+extra.cost).toFixed(3)}` : ""].filter(Boolean).join(" · ");
  return h("div.msg." + (user ? "user" : "assistant"), bubble, meta ? h("div.meta", meta) : null, user ? null : cardList(extra.cards));
}

function scrollChat(smooth) {
  if (location.hash !== "#/chat") return;
  requestAnimationFrame(() => scroller.scrollTo({ top: scroller.scrollHeight, behavior: smooth ? "smooth" : "auto" }));
}

function sendChat(raw) {
  const text = String(raw || "").trim();
  if (!text || chatBusy) return;
  if (S.cList.querySelector(".chat-empty")) fill(S.cList);
  S.cList.append(msgView({ role: "user", text, at: new Date().toISOString() }));
  S.cTa.value = "";
  S.cFit();
  askChat(text);
}

// Slash commands run here, not through the assistant: no model call, no cost
// beyond what the action itself does.
const CHAT_HELP = [
  ["/help", "This list"],
  ["/reconcile [date]", "Rebuild a day from its notes (default today; also 'yesterday')"],
  ["/research <place>", "Look a place up and save what's found"],
  ["/explore", "Suggest places near where you are"],
  ["/trip", "Research the next trip on the itinerary"],
  ["/backfill [days]", "Look up places named in recent notes (default 30)"],
  ["/new", "Start a new chat"],
];

function chatCommand(text) {
  const [cmd, ...rest] = text.slice(1).split(/\s+/);
  const arg = rest.join(" ").trim();
  const day = a => a === "yesterday" ? iso(new Date(new Date(`${todayIso()}T12:00`) - 864e5)) : (a || todayIso());
  switch (cmd.toLowerCase()) {
    case "help": case "commands":
      return Promise.resolve({ reply: CHAT_HELP.map(([c, d]) => `\`${c}\` ${d}`).join("\n") + "\n\nAnything else goes to the assistant." });
    case "new": case "reset":
      resetChat();
      return Promise.resolve(null);
    case "reconcile": {
      const date = day(arg.toLowerCase());
      if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) return Promise.resolve({ reply: "Use a date like 2026-10-21, or 'yesterday'." });
      S.homeStale = true;
      return post("/api/reconcile", { date }).then(r => ({ reply: r.message || `Rebuilt ${date}.` }));
    }
    case "research":
      if (!arg) return Promise.resolve({ reply: "Which place? `/research Las Flores`" });
      return post("/api/research", { place: arg }).then(r => ({ reply: r.message || "Done.", cards: r.cards }));
    case "explore": case "trip":
      return post("/api/research", { kind: cmd.toLowerCase() }).then(r => ({ reply: r.message || "Done.", cards: r.cards }));
    case "backfill":
      return post("/api/research", { kind: "backfill", arg }).then(r => ({ reply: r.message || "Done.", cards: r.cards }));
    default:
      return Promise.resolve({ reply: `No /${cmd} command. Type /help.` });
  }
}

function askChat(text) {
  if (text.startsWith("/")) {
    const pending = h("div.msg.assistant", { "aria-busy": "true" },
      h("div.bubble", h("span.typing", { "aria-label": "Working" }, h("i"), h("i"), h("i"))));
    S.cList.append(pending);
    scrollChat(true);
    chatBusy = true;
    S.cSend.disabled = true;
    chatCommand(text).then(r => {
      if (!r) { pending.remove(); return; }
      pending.replaceWith(msgView({ role: "assistant", text: r.reply, at: new Date().toISOString() }, { cards: r.cards }));
      if (r.cards && r.cards.length) refreshOpenCards();
    }, e => {
      pending.removeAttribute("aria-busy");
      fill(pending, errorBox(e, () => { pending.remove(); askChat(text); }));
    }).finally(() => { chatBusy = false; S.cFit(); scrollChat(true); });
    return;
  }
  chatBusy = true;
  S.cSend.disabled = true;
  const status = h("span.mono", { style: { "font-size": "12px", color: "var(--faint)", "margin-left": "10px" } }, "0:00");
  const pending = h("div.msg.assistant", { "aria-busy": "true" },
    h("div.bubble", h("div.row", h("span.typing", { "aria-label": "Thinking" }, h("i"), h("i"), h("i")), status)));
  S.cList.append(pending);
  scrollChat(true);
  const t0 = Date.now();
  const iv = setInterval(() => {
    const s = Math.round((Date.now() - t0) / 1000);
    status.textContent = `${Math.floor(s / 60)}:${pad(s % 60)}${s > 15 ? " · looking things up" : ""}`;
  }, 1000);
  post("/api/chat", { text }).then(r => {
    pending.replaceWith(msgView({ role: "assistant", text: r.reply || "(no reply)", at: new Date().toISOString() }, { cards: r.cards, cost: r.cost }));
    if (r.cards && r.cards.length) refreshOpenCards();
    announce("Reply received.");
  }, e => {
    pending.removeAttribute("aria-busy");
    fill(pending, errorBox(e, () => { pending.remove(); askChat(text); }));
  }).finally(() => {
    clearInterval(iv);
    chatBusy = false;
    S.cFit();
    scrollChat(true);
  });
}

async function resetChat() {
  if (!S.cList) return;
  const ok = await confirmSheet("Start a new chat?", "Clears this conversation's history on the server. Your journal and vault aren't touched.", "New chat");
  if (!ok) return;
  try {
    await post("/api/chat/reset", {}, NORMAL);
    chatEmpty();
    announce("New chat.");
  } catch (e) {
    S.cList.append(errorBox(e, resetChat));
  }
}

// ================================================================ TRIPS

function initTrips() {
  const root = $("#trips");
  const map = card(1, "Where I'm headed", { cls: "wide" });
  const next = card(2, "Next legs");
  const plan = card(3, "Plan");
  const ripple = card(4, "What changed?");
  const places = card(5, "Places");
  const wish = card(6, "Wishlist");
  const trail = card(7, "Where I've been");
  fill(root, h("div.grid", map, h("div.col", plan, ripple, wish), h("div.col", next, places, trail)));

  load(map.body, () => api("/api/map"), d => drawMapCard(map.body, d), "block");
  fill(next.body, skeleton());
  getHome().then(d => renderNext(next.body, d.next), e => fill(next.body, errorBox(e, () => getHome(true).then(d => renderNext(next.body, d.next)))));
  load(plan.body, () => api("/api/plan"), d => renderPlan(plan.body, d));
  initRipple(ripple.body);
  initPlaces(places.body);
  initWishlist(wish.body);
  initTrail(trail);
}

// ---- map (ported from dashboard.py _MAP_JS)

let worldP = null;
function drawMapCard(body, data) {
  const stops = (data && data.stops) || [];
  if (!stops.length && !(data && data.here)) { body.append(empty("Nothing dated on the itinerary.", "Legs with dates and places show up here.")); return; }
  if (!window.d3 || !window.topojson) { body.append(errorBox({ message: "The map library didn't load (no connection to the CDN)." }, () => location.reload())); return; }
  const box = h("div.viz.map");
  body.append(h("div.legend", h("span", h("i", { style: { background: "var(--here)" } }), "Now"),
    h("span", h("i", { style: { background: "var(--dot)" } }), "Planned"),
    h("span", h("i", { style: { background: "var(--planned)", "border-radius": "2px" } }), "Countries ahead")), box);
  drawMap(box, data);
}

function drawMap(box, DATA) {
  const d3 = window.d3;
  const NAT = { "United States": "United States of America", USA: "United States of America" };
  const nat = c => NAT[c] || c;
  const W = 1000, H = 520;
  const svg = d3.create("svg").attr("viewBox", `0 0 ${W} ${H}`).attr("role", "img")
    .attr("aria-label", "World map of where the itinerary goes next");
  const g = svg.append("g");
  const tip = h("div.tip");
  const btn = (name, label, fn) => h("button", { type: "button", "aria-label": label, onclick: fn }, icon(name));
  fill(box, svg.node(), tip, h("div.viz-tools",
    btn("plus", "Zoom in", () => step(1.6)), btn("minus", "Zoom out", () => step(1 / 1.6)), btn("fit", "Fit", () => fit(all()))));
  box.querySelectorAll(".viz-tools svg").forEach(s => { s.style.cssText = "width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round"; });

  const projection = d3.geoNaturalEarth1().scale(190).translate([W / 2, H / 2 + 20]);
  const path = d3.geoPath(projection);
  const ahead = new Set(DATA.stops.filter(s => s.country).map(s => nat(s.country)));
  const here = DATA.here && DATA.here.lat != null ? [{ ...DATA.here, here: true }] : [];
  let pins = [];
  const all = () => [...here, ...pins];

  const zoom = d3.zoom().scaleExtent([1, 24]).translateExtent([[0, 0], [W, H]]).on("zoom", e => {
    const k = e.transform.k;
    g.attr("transform", e.transform);
    g.selectAll(".pin").attr("r", 6 / Math.sqrt(k)).attr("stroke-width", 1.6 / k);
    g.selectAll(".country").attr("stroke-width", 0.5 / k);
    g.selectAll(".route").attr("stroke-width", 1.6 / k).attr("stroke-dasharray", `${4 / k} ${3 / k}`);
  });
  svg.call(zoom);

  function centre(points) {
    const lons = points.map(p => p.lon);
    let best = Infinity, at = 0;
    for (let c = -180; c < 180; c += 10) {
      const span = d3.extent(lons, l => ((l - c + 540) % 360) - 180);
      if (lons.length && span[1] - span[0] < best) { best = span[1] - span[0]; at = c; }
    }
    projection.rotate([-at, 0]);
  }
  function showTip(evt, p) {
    const r = box.getBoundingClientRect();
    fill(tip, p.name, h("small", p.here ? "Now" : p.when || ""));
    tip.style.left = `${Math.min(Math.max(evt.clientX - r.left, 80), r.width - 80)}px`;
    tip.style.top = `${evt.clientY - r.top}px`;
    tip.style.opacity = 1;
  }
  const hideTip = () => { tip.style.opacity = 0; };
  function fit(points) {
    if (!points.length) return;
    const xy = points.map(p => projection([p.lon, p.lat]));
    const [x0, x1] = d3.extent(xy, d => d[0]), [y0, y1] = d3.extent(xy, d => d[1]);
    const k = Math.min(8, 0.8 / Math.max((x1 - x0 + 1) / W, (y1 - y0 + 1) / H));
    svg.transition().duration(300).call(zoom.transform,
      d3.zoomIdentity.translate(W / 2, H / 2).scale(k).translate(-(x0 + x1) / 2, -(y0 + y1) / 2));
  }
  const step = f => svg.transition().duration(300).call(zoom.scaleBy, f);

  worldP = worldP || d3.json(WORLD);
  worldP.then(world => {
    const countries = window.topojson.feature(world, world.objects.countries).features;
    const byName = new Map(countries.map(f => [f.properties.name, f]));
    pins = DATA.stops.map(s => {
      if (s.lat != null) return s;
      const f = s.country && byName.get(nat(s.country));
      if (!f) return null;
      const [lon, lat] = d3.geoCentroid(f);
      return { ...s, lon, lat };
    }).filter(Boolean);
    centre(all());
    g.append("g").selectAll("path").data(countries).join("path")
      .attr("class", d => "country" + (ahead.has(d.properties.name) ? " planned" : "")).attr("d", path);
    g.append("g").selectAll("path").data(d3.pairs(all())).join("path").attr("class", "route")
      .attr("d", ([a, b]) => path({ type: "LineString", coordinates: [[a.lon, a.lat], [b.lon, b.lat]] }));
    g.append("g").selectAll("circle").data([...pins, ...here]).join("circle")
      .attr("class", p => "pin" + (p.here ? " here" : ""))
      .attr("cx", p => projection([p.lon, p.lat])[0]).attr("cy", p => projection([p.lon, p.lat])[1]).attr("r", 6)
      .on("pointerenter", showTip).on("pointerleave", hideTip)
      .on("click", (e, p) => { showTip(e, p); setTimeout(hideTip, 2000); })
      .append("title").text(p => `${p.name}${p.here ? " (now)" : p.when ? ` · ${p.when}` : ""}`);
    svg.call(zoom.transform, d3.zoomIdentity);
    fit(all());
  }, () => {
    worldP = null;
    fill(box, errorBox({ message: "Couldn't load the world outline." }, () => drawMap(box, DATA)));
  });
}

// ---- plan

function renderPlan(body, d) {
  fill(body);
  const out = h("div");
  const btn = h("button.btn" + (d && d.text ? "" : ".primary"), { type: "button" }, icon("spark"), d && d.text ? "Make a new plan" : "Make a plan");
  btn.addEventListener("click", () => runSlow({
    target: out, button: btn, label: "Planning routes…", hint: "Reads the itinerary, goals, seasons and budget; usually 30–90 s.",
    call: () => post("/api/plan"),
    render: r => renderPlan(body, r),
  }));
  if (d && d.text) {
    if (d.date) body.append(h("div.faint.mono", { style: { "font-size": "12px", "margin-bottom": "10px" } }, `Made ${short(d.date)}`));
    body.append(clamped(md(d.text), 500));
    if ((d.options || []).length) {
      body.append(h("div.options", d.options.map(o => h("div.option",
        h("b", h("span.num-badge", String((o.index ?? 0) + 1)), o.title), o.summary ? h("div.muted", { style: { "font-size": "14px", "margin-top": "4px" } }, o.summary) : null))));
    }
    const cl = cardList(d.cards);
    if (cl) body.append(cl);
  } else {
    body.append(empty("No plan yet.", "A plan is 2–3 dated route options to pick from, built from the itinerary and goals."));
  }
  body.append(out, h("div.btns", { style: { "margin-top": "12px" } }, btn));
}

// ---- ripple

function initRipple(body) {
  const ta = h("textarea.textarea", { rows: 3, placeholder: "Got the Austin job offer, starts Nov 3", "aria-label": "What changed" });
  const btn = h("button.btn.primary", { type: "submit" }, "Trace it");
  const out = h("div", { style: { "margin-top": "12px" } });
  body.append(
    h("p.muted", { style: { "font-size": "14px", "margin-bottom": "12px" } }, "A decision, a flight, an injury: see what it moves in the itinerary, goals and plan. Nothing changes until you confirm."),
    h("form", { onsubmit: e => {
      e.preventDefault();
      const decision = ta.value.trim();
      if (!decision) { ta.focus(); return; }
      runSlow({
        target: out, button: btn, label: "Tracing what it changes…",
        call: () => post("/api/ripple", { decision }),
        render: r => { out.append(md(r.text), cardList(r.cards) || ""); if (r.cards && r.cards.length) refreshOpenCards(); },
      });
    } }, ta, h("div.compose-row", h("span"), btn)),
    out);
}

// ---- places

function initPlaces(body) {
  const input = h("input.input", { type: "search", placeholder: "Search places, e.g. Uluwatu", "aria-label": "Search places", autocomplete: "off", enterkeyhint: "search" });
  const results = h("div", { "aria-live": "polite", style: { "margin-top": "12px" } }, h("p.faint", { style: { "font-size": "13px" } }, "Everything the vault knows about a place: research, checklist, your notes."));
  let timer = 0, seq = 0;
  const search = () => {
    const q = input.value.trim();
    const mine = ++seq;
    if (q.length < 2) { fill(results); return; }
    fill(results, skeleton());
    api(`/api/places?q=${encodeURIComponent(q)}`).then(d => {
      if (mine !== seq) return;
      const list = d.results || [];
      fill(results, list.length
        ? h("ul.list", list.map(p => h("li", { style: { padding: "0" } }, h("button.li-btn", { type: "button", onclick: () => placeSheet(p.id, p.name) },
          h("div", { style: { padding: "10px 0" } }, h("div.li-main", h("span", p.name), h("span.li-right", words(p.kind))), sub(p.path))))))
        : empty(null, `Nothing matches “${q}”.`));
    }, e => { if (mine === seq) fill(results, errorBox(e, search)); });
  };
  input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(search, 250); });
  body.append(input, results);
}

function placeSheet(id, name) {
  const body = openSheet(name || "Place", skeleton());
  api(`/api/places/${encodeURIComponent(id)}`).then(p => {
    $("#sheet-title").textContent = p.name || name || "Place";
    const out = h("div.stack-lg");
    out.append(h("div.faint.mono", { style: { "font-size": "12px" } }, [words(p.kind), p.path].filter(Boolean).join(" · ")));
    if (p.description) out.append(md(p.description));
    const section = (title, node) => node && out.append(h("div", h("h3.label", { style: { "margin-bottom": "8px" } }, title), node));
    const listOf = v => {
      if (!v || (Array.isArray(v) && !v.length)) return null;
      if (typeof v === "string") return md(v);
      if (Array.isArray(v)) return h("ul.notes-list", v.map(x => h("li", fmtAny(x))));
      return h("dl.kv", Object.entries(v).flatMap(([k, val]) => [h("dt", words(k)), h("dd", fmtAny(val))]));
    };
    section("Facts", listOf(p.facts));
    section("Checklist", listOf(p.checklist));
    section("My notes", p.my_notes ? (typeof p.my_notes === "string" ? md(p.my_notes) : listOf(p.my_notes)) : null);
    if ((p.children || []).length) {
      section("Inside", h("div.chips", p.children.map(c => h("button.btn", { type: "button", style: { "min-height": "38px" }, onclick: () => placeSheet(c.id, c.name) }, c.name || c.id))));
    }
    if (!p.description && !p.facts && p.card_text) out.append(pre(p.card_text));
    const res = h("div");
    const wbtn = h("button.btn", { type: "button" }, "Add to wishlist");
    const rbtn = h("button.btn", { type: "button" }, "Research it");
    wbtn.addEventListener("click", () => runSlow({ target: res, button: wbtn, label: "Adding…", call: () => post("/api/wishlist", { place: p.name }), render: r => res.append(cardList(r.cards) || okMsg("Added.")) }));
    rbtn.addEventListener("click", () => runSlow({ target: res, button: rbtn, label: `Researching ${p.name}…`, call: () => post("/api/research", { place: p.name }), render: r => res.append(okMsg(r.message || "Done."), cardList(r.cards) || "") }));
    out.append(h("div.btns", wbtn, rbtn), res);
    fill(body, out);
  }, e => fill(body, errorBox(e, () => placeSheet(id, name))));
}

// ---- wishlist

function initWishlist(body) {
  const input = h("input.input", { placeholder: "A place you want to go", "aria-label": "Add a place to the wishlist" });
  const btn = h("button.btn.primary", { type: "submit" }, "Add");
  const out = h("div");
  const list = h("div", { style: { "margin-top": "16px" } });
  const form = h("form.row", { onsubmit: e => {
    e.preventDefault();
    const place = input.value.trim();
    if (!place) { input.focus(); return; }
    runSlow({ target: out, button: btn, label: `Adding ${place}…`, call: () => post("/api/wishlist", { place }), render: r => {
      out.append(cardList(r.cards) || okMsg("Added."));
      input.value = "";
      if (r.cards && r.cards.length) refreshOpenCards();
    } });
  } }, input, btn);
  body.append(form, out, list);
  const reload = () => load(list, () => api("/api/wishlist"), d => {
    const entries = d.entries || [];
    if (!entries.length) { list.append(empty("The wishlist is empty.", "Add somewhere above, or say “I want to go to …” in a note.")); return; }
    list.append(h("ul.list", entries.map(e => {
      const res = h("div");
      const rb = !e.research ? h("button.btn.ghost", { type: "button", style: { "min-height": "36px", "margin-left": "-12px" } }, "Research") : null;
      if (rb) rb.addEventListener("click", () => runSlow({ target: res, button: rb, label: `Researching ${e.place}…`, call: () => post("/api/research", { place: e.place }), render: r => res.append(okMsg(r.message || "Done."), cardList(r.cards) || "") }));
      return li(e.place, e.date ? short(e.date) : "",
        sub(e.why),
        h("div.row.wrap", { style: { "margin-top": "6px", gap: "6px" } },
          e.status ? h("span.chip" + (e.status === "planned" ? ".accent" : ""), e.status) : null,
          e.type ? h("span.chip", e.type) : null,
          e.research ? h("span.chip", "researched") : null, rb),
        res);
    })));
  });
  reload();
}

// ---- trail

function initTrail(c) {
  let days = "30";
  const box = h("div");
  const reload = () => load(box, () => api(`/api/trail?days=${days}`), d => {
    const stays = d.stays || [];
    if (stays.length) box.append(h("ul.list", stays.map(s => li(s.place, s.when, sub(s.did)))));
    else if (d.text) box.append(pre(d.text));
    else box.append(empty("No stays logged.", "Your location history builds up as you move."));
  });
  c.head.append(seg([["30", "30 days"], ["all", "All"]], days, v => { days = v; reload(); }, "Time range"));
  c.body.append(box);
  reload();
}

// ================================================================ YOU

function initYou() {
  const root = $("#you");
  // Phone order = usefulness; on desktop the wider left column takes goals and rankings.
  const disc = card(1, "Disciplines", { cls: "wide" });
  const goals = card(2, "Goals");
  const rankBtn = h("button.btn.primary.sm", { type: "button", onclick: () => rankFlow(null) }, icon("plus"), "Rank a place");
  const ranks = card(3, "Rankings", { action: rankBtn });
  const book = card(4, "Booking pages", { id: "booking" });
  const miles = card(4, "Milestones");
  const review = card(5, "Weekly review");
  const reports = card(6, "Reports");
  const changes = card(7, "Recent changes");
  const account = card(8, "Session");
  const watchCard = card(8, "Watch & Shortcuts");
  fill(root, h("div.grid", disc, h("div.col", goals, ranks, book), h("div.col", miles, review, reports, changes, watchCard, account)));
  initDevices(watchCard);
  initBooking(book);

  initDisciplines(disc);
  load(review.body, () => api("/api/review"), d => renderReview(review.body, d));
  fill(goals.body, skeleton());
  fill(miles.body, skeleton());
  const fromHome = force => getHome(force).then(d => {
    renderGoals(goals.body, d.goals, true);
    renderMilestones(miles.body, d.milestones, 5);
  }, e => { fill(goals.body, errorBox(e, () => fromHome(true))); fill(miles.body); });
  fromHome(false);
  initReports(reports);
  initRankings(ranks.body);
  loadChanges(changes.body);
  const notify = h("div", { style: { "margin-top": "12px" } });
  account.body.append(
    h("div.chips", h("span.chip.accent", "Signed in"), S.tz ? h("span.chip", S.tz) : null),
    notify,
    h("form", { method: "post", action: "/logout", style: { "margin-top": "12px" } }, h("button.btn", { type: "submit" }, "Sign out")));
  initNotifications(notify);
}

// ---- booking pages (booking.py): each link, what's booked, and editing them.
// Pages inherit (`extends`), so a personal link is a few lines over a base.

const BOOK_STATUS = { open: "Open", closed: "Closed", template: "Template", used: "Used (one-time)" };
const BOOK_STATE = { pending: "Waiting on you", accepted: "Accepted", declined: "Declined", cancelled: "Cancelled" };

function initBooking(c) {
  let data = null;
  const reload = () => load(c.body, () => api("/api/booking"), d => { data = d; renderBooking(c.body, d, reload); });
  c.head.append(h("button.btn.primary.sm", { type: "button", onclick: () => data && newBookingSheet(data, reload) }, icon("plus"), "New page"));
  reload();
}

function renderBooking(body, d, reload) {
  const pages = d.pages || [];
  if (!pages.length) {
    body.append(empty("No booking pages yet.", "Make one here or ask chat: “make Sam a surf booking link”."));
    return;
  }
  body.append(h("ul.list", pages.map(p => {
    const waiting = p.bookings.filter(b => b.status === "pending").length;
    const next = p.bookings.find(b => b.status === "accepted" && b.date >= (S.today || ""));
    const right = waiting ? h("span.chip.warn", `${waiting} waiting`) : p.status === "open" ? h("span.muted", plural(p.open_slots, "slot")) : null;
    return h("li", h("button.li-btn", { type: "button", onclick: () => bookingSheet(p, d, reload) },
      h("div.li-main", h("span", p.title), right),
      h("div.li-sub", h("span.mono", p.path), p.guest ? ` · for ${p.guest}` : "", p.extends ? ` · from ${p.extends}` : ""),
      h("div.chips", { style: { "margin-top": "6px" } },
        h("span.chip" + (p.status === "open" ? ".accent" : ""), BOOK_STATUS[p.status] || p.status),
        h("span.chip", p.theme), p.once ? h("span.chip", "One-time") : null,
        next ? h("span.chip.accent", `${next.name}: ${next.when}`) : null)));
  })));
}

function bookLink(d, p) { return d.base + p.path; }

function bookingSheet(p, d, reload) {
  const url = bookLink(d, p);
  const msg = h("div");
  const act = async (call, after) => {
    try { const r = await call(); announce(r.message || "Done."); reload(); if (after) after(r); }
    catch (e) { fill(msg, errorBox(e)); if (!sheet.open) announce(e.message); }
  };
  const copy = async () => {
    try { await navigator.clipboard.writeText(url); announce("Link copied."); fill(msg, okMsg("Link copied.")); }
    catch { fill(msg, h("p.muted", url)); }
  };
  const share = () => navigator.share({ title: p.title, url }).catch(() => {});
  const linkRow = p.status === "template" ? h("p.muted", "A template: never shown itself; pages that extend it take its times and wording.")
    : h("div.stack",
      h("div.mono", { style: { "overflow-wrap": "anywhere", "font-size": "14px" } }, url),
      h("div.btns",
        h("button.btn.primary", { type: "button", onclick: copy }, "Copy link"),
        navigator.share ? h("button.btn", { type: "button", onclick: share }, "Share") : null,
        h("a.btn.ghost", { href: url, target: "_blank", rel: "noopener" }, "Open")));
  const facts = [
    ["Status", BOOK_STATUS[p.status] || p.status],
    p.extends ? ["Extends", p.extends] : null,
    p.children.length ? ["Used by", p.children.join(", ")] : null,
    p.guest ? ["Guest", p.guest] : null,
    ["Theme", p.theme], ["Length", `${p.minutes} min`],
    p.next_open ? ["Next open", p.next_open] : null,
  ].filter(Boolean);
  const booked = p.bookings.length ? h("ul.list", p.bookings.map(b => li(
    `${b.name} · ${b.when}`, h("span.chip" + (b.status === "pending" ? ".warn" : b.status === "accepted" ? ".accent" : ""), BOOK_STATE[b.status] || b.status),
    sub([b.type, b.notes].filter(Boolean).join(" · ")),
    ["pending", "accepted"].includes(b.status) ? h("button.btn.ghost.danger", { type: "button", onclick: async () => {
      if (await confirmSheet("Cancel this booking?", `**${b.name}**, ${b.when}. It leaves your calendar and the slot opens again. Nothing is sent to them.`, "Cancel booking", true))
        act(() => post(`/api/booking/${b.id}/cancel`, {}, NORMAL));
    } }, "Cancel") : null))) : empty("", "Nothing booked on this page yet.");

  const editor = h("div");
  const edit = async () => {
    fill(editor, skeleton());
    try {
      const f = await api(`/api/booking/pages/${p.slug}`);
      const ta = h("textarea.textarea.mono", { rows: 16, spellcheck: "false", "aria-label": "Page file (YAML)", style: { "font-size": "13px" } });
      ta.value = f.yaml;
      const save = h("button.btn.primary", { type: "button" }, "Save");
      const out = h("div");
      save.onclick = async () => {
        save.disabled = true;
        try { const r = await post(`/api/booking/pages/${p.slug}`, { yaml: ta.value }, NORMAL); fill(out, okMsg(r.message)); reload(); }
        catch (e) { fill(out, errorBox(e)); }
        finally { save.disabled = false; }
      };
      fill(editor, h("div.stack",
        h("label.field-label", `booking/${p.slug}.yaml`), ta,
        f.inherited ? h("details.fold", h("summary", h("span.muted", `Inherited from ${p.extends}`)), h("pre.mono", { style: { "font-size": "12px", "white-space": "pre-wrap" } }, f.inherited)) : null,
        h("p.muted", { style: { "font-size": "13px" } }, `Themes: ${(d.themes || []).map(t => t.id).join(", ")}. Times like "13:00"; weekly: weekdays / mon…sun / weekends / daily.`),
        h("div.btns", save), out));
    } catch (e) { fill(editor, errorBox(e, edit)); }
  };
  const toChat = () => {
    sheet.close();
    location.hash = "#/chat";
    setTimeout(() => {
      const ta = $("#chat textarea");
      if (!ta) return;
      ta.value = `Booking page ${p.slug}: `;
      ta.dispatchEvent(new Event("input"));
      ta.focus();
    }, 60);
  };
  const toggle = p.status === "template" ? null : h("button.btn", { type: "button", onclick: () =>
    act(() => post(`/api/booking/pages/${p.slug}/open`, { open: p.status === "closed" }, NORMAL), () => sheet.close()) },
    p.status === "closed" ? "Open it" : "Close it");
  const del = h("button.btn.danger", { type: "button", onclick: async () => {
    if (await confirmSheet(`Delete ${p.slug}?`, p.children.length
      ? `${p.children.join(", ")} extend this page; change or delete them first.`
      : "The link stops working. Its bookings stay in your history.", "Delete page", true))
      act(() => post(`/api/booking/pages/${p.slug}/delete`, {}, NORMAL));
  } }, "Delete");

  openSheet(p.title, h("div.stack-lg",
    linkRow,
    h("dl.kv", facts.map(([k, v]) => [h("dt", k), h("dd", v)])),
    h("div", h("h3.label", "Bookings"), booked),
    h("div.btns",
      h("button.btn", { type: "button", onclick: edit }, "Edit"),
      h("button.btn", { type: "button", onclick: toChat }, icon("chat"), "Edit with chat"),
      toggle, del),
    editor, msg));
}

function newBookingSheet(d, reload) {
  const bases = (d.pages || []).map(p => p.slug);
  const slug = h("input.input", { placeholder: "sam", autocapitalize: "none", spellcheck: "false", "aria-label": "Link name" });
  const guest = h("input.input", { placeholder: "Sam", "aria-label": "Their name" });
  const title = h("input.input", { placeholder: "Coffee with *Sam*", "aria-label": "Title" });
  const base = h("select.input", { "aria-label": "Extends" }, h("option", { value: "" }, "Nothing: its own times"),
    bases.map(b => h("option", { value: b }, b)));
  const tmpl = (d.pages || []).find(p => p.status === "template");
  if (tmpl) base.value = tmpl.slug;
  const theme = h("select.input", { "aria-label": "Theme" }, h("option", { value: "" }, "Same as the base"),
    (d.themes || []).map(t => h("option", { value: t.id }, t.label)));
  const once = h("input", { type: "checkbox", checked: true });
  const isTmpl = h("input", { type: "checkbox" });
  const out = h("div");
  const fit = () => { slug.value = slug.value.toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/^-+/, ""); };
  slug.addEventListener("input", fit);
  guest.addEventListener("input", () => { if (!slug.dataset.touched) slug.value = guest.value.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, ""); });
  slug.addEventListener("keydown", () => { slug.dataset.touched = "1"; });
  const make = h("button.btn.primary", { type: "button" }, "Make page");
  make.onclick = async () => {
    make.disabled = true;
    try {
      const r = await post("/api/booking/pages", {
        slug: slug.value, guest: guest.value, title: title.value, extends: base.value,
        theme: theme.value, once: once.checked, template: isTmpl.checked,
      }, NORMAL);
      announce(r.message);
      sheet.close();
      reload();
    } catch (e) { fill(out, errorBox(e)); }
    finally { make.disabled = false; }
  };
  const field = (label, el) => h("div", h("label.field-label", label), el);
  openSheet("New booking page", h("div.stack-lg",
    h("p.muted", { style: { "font-size": "14px" } }, "A personal link that extends a base takes its times and wording; change the rest with Edit or chat after."),
    field("Their name", guest), field("Link name", slug), field("Extends", base), field("Theme", theme), field("Title (optional)", title),
    h("label.row", once, "One-time link (closes once a booking is accepted)"),
    h("label.row", isTmpl, "A template (a base for other pages, never shown itself)"),
    h("div.btns", make), out));
}

// The morning brief on the lock screen (push.py). iOS allows it only for the
// Home Screen app, and permission must be asked from a tap.
function initNotifications(box) {
  const supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  if (!supported) {
    fill(box, h("p.muted", { style: { "font-size": "14px" } }, "Add daylog to your Home Screen to get the brief as a notification."));
    return;
  }
  const show = async () => {
    let st;
    try { st = await api("/api/push"); } catch { fill(box); return; }
    if (!st.configured) { fill(box); return; }
    const sub = await navigator.serviceWorker.ready.then(r => r.pushManager.getSubscription()).catch(() => null);
    if (sub && Notification.permission === "granted") {
      fill(box, h("div.row", h("span.muted", { style: { "font-size": "14px" } }, "Brief notifications on."),
        h("button.btn.ghost", { type: "button", onclick: () => post("/api/push/test", {}, NORMAL).then(r => announce(r.ok ? "Sent." : "Not sent.")) }, "Send a test")));
      return;
    }
    fill(box, h("button.btn", { type: "button", onclick: () => turnOn(st.publicKey) }, "Turn on brief notifications"));
  };
  const turnOn = async key => {
    if (await Notification.requestPermission() !== "granted") { announce("Notifications are off in Settings."); return; }
    const reg = await navigator.serviceWorker.ready;
    const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64urlBytes(key) });
    await post("/api/push/subscribe", { subscription: sub.toJSON() }, NORMAL);
    show();
  };
  show();
}

// ---- watch & shortcuts (webapp/watch.py): a key per device, shown once,
// for the two Shortcuts that log a note or ask the assistant from the watch.

function initDevices(c) {
  const reload = () => load(c.body, () => api("/api/devices"), d => renderDevices(c.body, d, reload));
  reload();
}

function renderDevices(body, d, reload) {
  const live = (d.devices || []).filter(x => !x.revoked);
  const name = h("input.input", { type: "text", placeholder: "Apple Watch", maxlength: "40", "aria-label": "Device name" });
  const out = h("div", { "aria-live": "polite" });
  const add = h("button.btn.primary", { type: "button" }, icon("plus"), "Add a device");
  add.addEventListener("click", async () => {
    add.disabled = true;
    try {
      const r = await post("/api/devices", { name: name.value }, NORMAL);
      fill(out, newKey(r));
      name.value = "";
    } catch (e) {
      fill(out, errorBox(e));
    } finally { add.disabled = false; }
  });
  const revoke = async x => {
    if (!await confirmSheet(`Revoke ${x.name}?`, "Its Shortcuts stop working at once. You can add it again with a new key.", "Revoke", true)) return;
    try { await post(`/api/devices/${x.id}/revoke`, {}, NORMAL); announce("Revoked."); reload(); } catch (e) { fill(out, errorBox(e)); }
  };
  fill(body,
    h("p.muted", { style: { "font-size": "14px" } },
      "Log a note or ask the assistant from your Apple Watch (or Siri, or the Action button) with two Shortcuts. Each device gets its own key; revoke it here if one is lost. What it logs is checked the same way: anything to confirm waits here as a card."),
    live.length ? h("ul.list", live.map(x => li(x.name, `since ${short(x.created)}`,
      h("button.btn.ghost.sm", { type: "button", onclick: () => revoke(x) }, "Revoke")))) : null,
    h("div.row", { style: { "margin-top": "12px", gap: "8px" } }, name, add),
    out);
}

function newKey(r) {
  const key = r.token;
  const copy = h("button.btn.sm", { type: "button" }, "Copy key");
  copy.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(key); announce("Key copied."); copy.textContent = "Copied"; } catch { announce("Select the key and copy it."); }
  });
  const urls = r.urls || {};
  return h("div.stack", { style: { "margin-top": "12px" } },
    okMsg(`${r.device.name} added. This key is shown once.`),
    h("code.key-box", { style: { display: "block", "word-break": "break-all", padding: "8px", "user-select": "all" } }, key),
    h("div.btns", copy),
    h("dl.kv.measured",
      h("dt", "Log"), h("dd", urls.log || "/watch/log"),
      h("dt", "Ask"), h("dd", urls.ask || "/watch/ask"),
      h("dt", "Header"), h("dd", "Authorization: Bearer <key>")),
    h("p.muted", { style: { "font-size": "13px" } },
      "In Shortcuts: Dictate Text → Get Contents of URL (POST, the header above, JSON body text = Dictated Text) → Show Result or Speak Text. Turn on Show on Apple Watch. Step by step: docs/watch-setup.md in the repo."));
}

function b64urlBytes(s) {
  const pad = "=".repeat((4 - (s.length % 4)) % 4);
  const raw = atob((s + pad).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(raw, c => c.charCodeAt(0));
}

function renderReview(body, d) {
  fill(body);
  const out = h("div");
  const btn = h("button.btn" + (d && d.text ? ".ghost" : ".primary"), { type: "button" }, icon("spark"), d && d.text ? "Write this week's" : "Write this week's review");
  btn.addEventListener("click", () => runSlow({
    target: out, button: btn, label: "Writing the weekly review…", hint: "About a minute.",
    call: () => post("/api/review"), render: r => renderReview(body, r),
  }));
  if (d && d.text) {
    // Collapsed: the week and its first line; the full text on a tap.
    const first = String(d.text).split("\n").map(l => l.replace(/^[#>*\-\s]+/, "").replace(/\*\*/g, "").trim()).find(l => l && !/^week/i.test(l)) || "";
    body.append(h("details.fold",
      h("summary", icon("chev", "chev"), h("div",
        h("div.fold-title", d.week ? `Week of ${short(d.week) || d.week}` : "Latest review"),
        first ? h("div.fold-line", first) : null)),
      h("div.fold-body", md(d.text))));
  } else body.append(empty("No review yet.", "Written on Sundays."));
  body.append(out, h("div.btns", { style: { "margin-top": "8px" } }, btn));
}

// ---- disciplines (ported from dashboard.py _DISC_JS)

const STATES = {
  active: "Pursuing", "not started": "Pursuing · nothing logged yet",
  ready: "Want · prerequisites met", locked: "Want · locked",
};

function initDisciplines(c) {
  let view = "graph", days = "30", data = null;
  const content = h("div");
  const legend = h("div");
  const draw = () => {
    fill(content);
    if (!data) return;
    if (view === "graph") drawDiscCard(content, data);
    else content.append(discList(data));
  };
  const reload = () => load(content, () => api(`/api/disciplines?days=${days}`), d => {
    data = d;
    const roots = (d.nodes || []).filter(n => !n.parent);
    fill(legend, 
      h("div.legend", roots.map(r => h("span", h("i", { style: { background: `var(--root-${(d.slots || {})[r.id] || 1})` } }), r.name))),
      h("details.key", h("summary", "Key"),
        h("div.legend", h("span", h("i.glyph.full"), "Pursuing"), h("span", h("i.glyph"), "Not started"),
          h("span", h("i.glyph.ready"), "Want, ready"), h("span", h("i.glyph.locked"), "Locked"), h("span", h("i.glyph.line"), "Also counts under"))));
    if (!(d.nodes || []).length) { content.append(empty("No disciplines yet.", "Sports you log join the graph once confirmed.")); return; }
    draw();
  }, "block");
  c.head.append(seg([["graph", "Graph"], ["list", "List"]], view, v => { view = v; draw(); }, "View"));
  c.body.append(
    h("div.row.wrap", { style: { "margin-bottom": "12px" } }, seg([["30", "30 days"], ["90", "90 days"], ["365", "Year"]], days, v => { days = v; reload(); }, "Recent window")),
    legend, content);
  reload();
}

// Three looks, picked under the graph and remembered on this device:
// constellation (element hubs around one point, branch width = sessions, cross-links
// only on a tap), classic (the first radial tree) and petals (a sunburst, each
// slice as wide as its sessions).
const DISC_STYLES = [
  ["constellation", "Constellation", "Dot size and branch width are all-time sessions.", () => drawConstellation],
  ["classic", "Classic", "Size is all-time sessions.", () => drawDisc],
  ["petals", "Petals", "Slice width is all-time sessions.", () => drawPetals],
];
const DISC_STYLE_KEY = "daylog.discStyle";

function drawDiscCard(content, GD) {
  if (!window.d3) { content.append(errorBox({ message: "The graph library didn't load. Switch to List." })); return; }
  let style = "constellation";
  try { style = localStorage.getItem(DISC_STYLE_KEY) || style; } catch { /* private mode */ }
  const pick = DISC_STYLES.find(x => x[0] === style) || DISC_STYLES[0];
  const box = h("div.viz.disc");
  // A tapped sport's Where (spots, then the areas above them) shows under the graph.
  const detail = h("div.disc-detail");
  GD.onPick = n => fill(detail, discWhere(n));
  const styles = h("span.disc-styles", "Style ", ...DISC_STYLES.map(([id, label]) => h("button", {
    type: "button", "aria-pressed": String(id === pick[0]),
    onclick: () => { try { localStorage.setItem(DISC_STYLE_KEY, id); } catch { /* private mode */ } fill(content); drawDiscCard(content, GD); },
  }, label)));
  content.append(box, h("p.cal-key", `${pick[2]} Tap a sport for its numbers and where, an element to zoom in. `, styles), detail);
  pick[3]()(box, GD);
}

// The parts both looks share: the svg with zoom and its buttons, and the tooltip.
function discFrame(box, label) {
  const d3 = window.d3, S0 = 1000;
  const svg = d3.create("svg").attr("viewBox", `${-S0 / 2} ${-S0 / 2} ${S0} ${S0}`).attr("role", "img")
    .attr("aria-label", label).style("height", "min(92vw, 680px)");
  const g = svg.append("g");
  const tip = h("div.tip");
  const zoom = d3.zoom().scaleExtent([1, 8]).on("zoom", e => g.attr("transform", e.transform));
  const btn = (name, text, fn) => h("button", { type: "button", "aria-label": text, onclick: fn }, icon(name));
  fill(box, svg.node(), tip, h("div.viz-tools",
    btn("plus", "Zoom in", () => svg.transition().call(zoom.scaleBy, 1.6)),
    btn("minus", "Zoom out", () => svg.transition().call(zoom.scaleBy, 1 / 1.6)),
    btn("fit", "Fit", () => svg.transition().call(zoom.transform, d3.zoomIdentity))));
  box.querySelectorAll(".viz-tools svg").forEach(s => { s.style.cssText = "width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round"; });
  svg.call(zoom);
  // Labels read at ~11px whatever the card's width.
  const shown = Math.min(box.clientWidth || 600, Math.min(window.innerWidth * 0.92, 680));
  const fs = Math.max(13, Math.min(22, 11 * S0 / shown));
  const zoomTo = (pts, padd = 130) => {
    const [x0, x1] = d3.extent(pts, p => p[0]), [y0, y1] = d3.extent(pts, p => p[1]);
    const k = Math.min(8, S0 / Math.max(x1 - x0 + 2 * padd, y1 - y0 + 2 * padd));
    svg.transition().duration(400).call(zoom.transform, d3.zoomIdentity.scale(k).translate(-(x0 + x1) / 2, -(y0 + y1) / 2));
  };
  return { svg, g, tip, fs, zoomTo };
}

function discTip(box, tip, GD, byId) {
  const show = (evt, d) => {
    const n = d.data, r = box.getBoundingClientRect();
    const kids = [h("div", n.name)];
    const path = d.ancestors().slice(1, -1).reverse().map(a => a.data.name);
    if (path.length) kids.push(h("small", path.join(" › ") + ((n.also || []).length ? " · also " + n.also.map(p => byId.get(p)?.name || p).join(", ") : "")));
    if (n.state) kids.push(h("small", STATES[n.state] || n.state));
    kids.push(h("small", `${n.recent} in ${GD.days} days${n.recent_hours ? ` · ${n.recent_hours}h` : ""} · ${n.total} all-time${n.training_total ? ` · ${n.training_total} training` : ""}${n.last ? ` · last ${short(n.last)}` : ""}`));
    (n.goals || []).forEach(t => kids.push(h("small", "Goal: " + t)));
    if ((n.needs || []).length) kids.push(h("small", "Needs: " + n.needs.join(", ")));
    fill(tip, ...kids);
    tip.style.left = `${Math.min(Math.max(evt.clientX - r.left, 110), r.width - 110)}px`;
    tip.style.top = `${Math.max(evt.clientY - r.top, 90)}px`;
    tip.style.opacity = 1;
    if (evt.type === "click" && GD.onPick) GD.onPick(n);
  };
  const hide = () => { tip.style.opacity = 0; };
  return { show, hide };
}

// One point at the centre, the elements as solid hubs on a ring around it,
// sports on the rim. Dots and branches grow with sessions; a sport's other parents are
// drawn only while it's tapped or hovered, so the picture stays calm.
function drawConstellation(box, GD) {
  const d3 = window.d3;
  const R = 300, R1 = 110;
  const { svg, g, tip, fs, zoomTo } = discFrame(box, "The discipline graph: your sports under Earth, Water, Body and Air");
  const byId = new Map(GD.nodes.map(n => [n.id, n]));
  const { show, hide } = discTip(box, tip, GD, byId);
  const rows = [{ id: "_", parent: null }, ...GD.nodes.map(n => ({ ...n, parent: n.parent && byId.has(n.parent) ? n.parent : "_" }))];
  let tree;
  try { tree = d3.stratify().id(d => d.id).parentId(d => d.parent)(rows); }
  catch { fill(box, errorBox({ message: "The graph has a loop or a missing parent; use the List view." })); return; }
  d3.cluster().size([2 * Math.PI, R]).separation((a, b) => (a.parent === b.parent ? 1 : 1.7))(tree);
  const ring = (R - R1) / Math.max(1, tree.height - 1);
  tree.each(d => { d.y = d.depth === 0 ? 0 : d.height === 0 ? R : R1 + (d.depth - 1) * ring; });
  const at = new Map(); tree.each(d => at.set(d.id, d));
  const xy = d => [Math.sin(d.x) * d.y, -Math.cos(d.x) * d.y];
  const colour = id => `var(--root-${(GD.slots || {})[id] || 1})`;
  const filled = n => n.state === "active" || n.state == null;
  const dashed = n => n.state === "ready" || n.state === "locked";
  const sessions = d => (d.data && d.data.total) || 0;
  const radius = d => d.depth === 1 ? 34 : d.height > 0 ? 12 : sessions(d) ? Math.min(22, 7 + Math.sqrt(sessions(d)) * 2.3) : 6.5;

  g.append("g").selectAll("path").data(tree.links()).join("path")
    .attr("class", "dlink").attr("stroke-linecap", "round")
    .attr("stroke", l => colour(l.source.id === "_" ? l.target.id : l.target.data.root))
    .attr("stroke-width", l => 1.5 + Math.sqrt(sessions(l.target)) * 1.3)
    .attr("opacity", l => sessions(l.target) ? 0.55 : 0.22)
    .attr("d", d3.linkRadial().angle(d => d.x).radius(d => d.y));
  const also = g.append("g");
  const focus = (e, d) => {
    show(e, d);
    also.selectAll("path").data((d.data.also || []).filter(p => at.has(p))).join("path").attr("class", "dalso")
      .attr("stroke-width", 2).attr("opacity", 0.9).attr("stroke", p => colour(byId.get(p).root))
      .attr("d", p => { const [x1, y1] = xy(d), [x2, y2] = xy(at.get(p)); return `M${x1},${y1}Q${(x1 + x2) * 0.25},${(y1 + y2) * 0.25} ${x2},${y2}`; });
  };
  const blur = () => { hide(); also.selectAll("path").remove(); };

  const sports = tree.descendants().filter(d => d.depth > 1);
  g.append("g").selectAll("circle").data(sports).join("circle").attr("class", "dnode")
    .attr("cx", d => xy(d)[0]).attr("cy", d => xy(d)[1]).attr("r", radius)
    .attr("fill", d => filled(d.data) ? colour(d.data.root) : "var(--bg)")
    .attr("stroke", d => filled(d.data) ? "var(--bg)" : d.data.state === "locked" ? "var(--faint)" : colour(d.data.root))
    .attr("stroke-width", d => filled(d.data) ? 2 : 2.4)
    .attr("stroke-dasharray", d => dashed(d.data) ? "4 3" : null);
  // Bigger invisible hit targets than the dots.
  g.append("g").selectAll("circle").data(sports).join("circle")
    .attr("cx", d => xy(d)[0]).attr("cy", d => xy(d)[1]).attr("r", d => radius(d) + 8)
    .attr("fill", "transparent").style("cursor", "pointer")
    .on("pointerenter", focus).on("pointerleave", blur)
    .on("click", (e, d) => { e.stopPropagation(); focus(e, d); });

  const hubs = g.append("g").selectAll("g").data(tree.children || []).join("g")
    .attr("class", "dnode").attr("transform", d => `translate(${xy(d)})`)
    .on("pointerenter", show).on("pointerleave", hide)
    .on("click", (e, d) => { e.stopPropagation(); show(e, d); zoomTo(d.descendants().map(xy)); });
  hubs.append("circle").attr("r", 46).attr("fill", d => colour(d.id)).attr("opacity", 0.14);
  hubs.append("circle").attr("r", 34).attr("fill", d => colour(d.id)).attr("stroke", "var(--bg)").attr("stroke-width", 3);
  hubs.append("text").attr("class", "dhub").attr("font-size", Math.min(24, fs * 1.25)).attr("dy", "0.35em").text(d => d.data.name);
  g.append("circle").attr("r", 5).attr("fill", "var(--text)");

  g.append("g").selectAll("text").data(sports).join("text")
    .attr("class", d => "dlabel" + (d.data.state === "locked" ? " locked" : ""))
    .attr("font-size", fs).attr("stroke-width", fs * 0.28).attr("dy", "0.32em")
    .attr("transform", d => {
      if (d.height > 0) { const [x, y] = xy(d); return `translate(${x},${y - radius(d) - fs * 0.75})`; }
      const flip = d.x >= Math.PI;
      return `rotate(${d.x * 180 / Math.PI - 90}) translate(${d.y},0)` + (flip ? " rotate(180)" : "");
    })
    .attr("x", d => d.height > 0 ? 0 : (d.x < Math.PI ? 1 : -1) * (radius(d) + 6))
    .attr("text-anchor", d => d.height > 0 ? "middle" : d.x < Math.PI ? "start" : "end")
    // Long names are cut so the rim stays inside the card; the tooltip has them whole.
    .text(d => d.data.name.length > 18 ? d.data.name.slice(0, 17) + "…" : d.data.name);
  svg.on("click", blur);
}

// The elements as the first ring, sports outside them; no lines. A slice's width is its all-time sessions, with a sliver for ones not
// done yet so they stay on the wheel.
function drawPetals(box, GD) {
  const d3 = window.d3;
  const R = 470, R0 = 88;
  const { svg, g, tip, fs, zoomTo } = discFrame(box, "The discipline graph as a wheel: your sports, sized by sessions");
  const byId = new Map(GD.nodes.map(n => [n.id, n]));
  const { show, hide } = discTip(box, tip, GD, byId);
  const parents = new Set(GD.nodes.map(n => n.parent).filter(Boolean));
  const rows = [{ id: "_", parent: null }, ...GD.nodes.map(n => ({ ...n, parent: n.parent && byId.has(n.parent) ? n.parent : "_" }))];
  let root;
  try { root = d3.stratify().id(d => d.id).parentId(d => d.parent)(rows); }
  catch { fill(box, errorBox({ message: "The graph has a loop or a missing parent; use the List view." })); return; }
  root.sum(d => d.id === "_" || parents.has(d.id) ? 0 : 0.6 + (d.total || 0)).sort((a, b) => b.value - a.value);
  d3.partition().size([2 * Math.PI, R - R0])(root);
  const band = (R - R0) / (root.height + 1);
  const inner = d => R0 + d.y0 - band + 6, outer = d => R0 + d.y1 - band + 4;
  const arc = d3.arc().startAngle(d => d.x0).endAngle(d => d.x1).padAngle(0.004).padRadius(R).innerRadius(inner).outerRadius(outer);
  const colour = id => `var(--root-${(GD.slots || {})[id] || 1})`;
  const shade = n => n.state == null ? 0.85 : n.state === "active" ? 1 : n.state === "locked" ? 0.16 : n.state === "ready" ? 0.45 : 0.3;
  const parts = root.descendants().filter(d => d.depth > 0);
  const centre = d => { const a = (d.x0 + d.x1) / 2, r = (inner(d) + outer(d)) / 2; return [Math.sin(a) * r, -Math.cos(a) * r]; };
  g.append("g").selectAll("path").data(parts).join("path").attr("class", "dnode").attr("d", arc)
    .attr("fill", d => colour(d.data.root || d.id)).attr("fill-opacity", d => d.depth === 1 ? 1 : shade(d.data))
    .attr("stroke", "var(--bg)").attr("stroke-width", 1.5)
    .on("pointerenter", show).on("pointerleave", hide)
    .on("click", (e, d) => { e.stopPropagation(); show(e, d); if (d.depth === 1) zoomTo(d.descendants().map(centre), 60); });
  // Only names that fit their slice; the rest are a tap away.
  const fits = d => (d.x1 - d.x0) * (inner(d) + outer(d)) / 2 > fs * 1.1;
  g.append("g").selectAll("text").data(parts.filter(fits)).join("text")
    .attr("class", d => d.depth === 1 ? "dhub" : "dlabel").attr("font-size", d => d.depth === 1 ? Math.min(26, fs * 1.3) : fs * 0.8)
    .attr("stroke-width", d => d.depth === 1 ? 0 : fs * 0.22).attr("text-anchor", "middle").attr("dy", "0.35em")
    .attr("transform", d => {
      const a = (d.x0 + d.x1) / 2 * 180 / Math.PI, r = (inner(d) + outer(d)) / 2;
      if (d.depth === 1) return `rotate(${a - 90}) translate(${r},0) rotate(${a < 180 ? 90 : -90})`;
      return `rotate(${a - 90}) translate(${r},0) rotate(${a > 180 ? 180 : 0})`;
    })
    .text(d => d.data.name.length > 15 ? d.data.name.slice(0, 14) + "…" : d.data.name);
  svg.on("click", hide);
}

// The first look: one radial tree, every link and cross-link drawn.
function drawDisc(box, GD) {
  const d3 = window.d3;
  const R = 320, R0 = 90;
  const { svg, g, tip, fs, zoomTo: zoomRoot } = discFrame(box, "The discipline graph: sports under their roots, sized by sessions");
  const byId = new Map(GD.nodes.map(n => [n.id, n]));
  const { show, hide } = discTip(box, tip, GD, byId);
  const rows = [{ id: "_", parent: null }, ...GD.nodes.map(n => ({ ...n, parent: n.parent && byId.has(n.parent) ? n.parent : "_" }))];
  let tree;
  try { tree = d3.stratify().id(d => d.id).parentId(d => d.parent)(rows); }
  catch { fill(box, errorBox({ message: "The graph has a loop or a missing parent; use the List view." })); return; }
  d3.cluster().size([2 * Math.PI, R]).separation((a, b) => (a.parent === b.parent ? 1 : 1.6))(tree);
  const ring = (R - R0) / Math.max(1, tree.height - 1);
  tree.each(d => { d.y = d.depth === 0 ? 0 : d.height === 0 ? R : R0 + (d.depth - 1) * ring; });
  const at = new Map(); tree.each(d => at.set(d.id, d));
  const xy = d => [Math.sin(d.x) * d.y, -Math.cos(d.x) * d.y];
  const colour = id => `var(--root-${(GD.slots || {})[id] || 1})`;
  const radius = n => n.parent === null ? 11 : n.total ? Math.min(14, 4 + Math.sqrt(n.total) * 1.6) : 4.5;
  const filled = n => n.state === "active" || n.state == null;
  const dashed = n => n.state === "ready" || n.state === "locked";

  g.append("g").selectAll("path").data(tree.links()).join("path")
    .attr("class", l => "dlink" + (l.source.id === "_" ? " hub" : ""))
    .attr("stroke", l => colour(l.target.data.root))
    .attr("d", d3.linkRadial().angle(d => d.x).radius(d => d.y));
  const extra = GD.nodes.flatMap(n => (n.also || []).filter(p => at.has(p)).map(p => [n, p]));
  g.append("g").selectAll("path").data(extra).join("path").attr("class", "dalso")
    .attr("stroke", ([, p]) => colour(byId.get(p).root))
    .attr("d", ([n, p]) => {
      const [x1, y1] = xy(at.get(n.id)), [x2, y2] = xy(at.get(p));
      return `M${x1},${y1}Q${(x1 + x2) * 0.3},${(y1 + y2) * 0.3} ${x2},${y2}`;
    });
  const nodes = tree.descendants().filter(d => d.id !== "_");
  g.append("circle").attr("r", 5).attr("fill", "var(--text)");
  g.append("g").selectAll("circle").data(nodes).join("circle").attr("class", "dnode")
    .attr("cx", d => xy(d)[0]).attr("cy", d => xy(d)[1]).attr("r", d => radius(d.data))
    .attr("fill", d => filled(d.data) ? colour(d.data.root) : "var(--bg)")
    .attr("stroke", d => filled(d.data) ? "var(--bg)" : d.data.state === "locked" ? "var(--faint)" : colour(d.data.root))
    .attr("stroke-width", d => filled(d.data) ? 2 : 2.2)
    .attr("stroke-dasharray", d => dashed(d.data) ? "3 2" : null)
    .on("pointerenter", show).on("pointerleave", hide)
    .on("click", (e, d) => { e.stopPropagation(); show(e, d); if (d.depth === 1) zoomTo(d); });
  // Bigger invisible hit targets than the dots.
  g.append("g").selectAll("circle").data(nodes).join("circle")
    .attr("cx", d => xy(d)[0]).attr("cy", d => xy(d)[1]).attr("r", d => radius(d.data) + 8)
    .attr("fill", "transparent").style("cursor", "pointer")
    .on("pointerenter", show).on("pointerleave", hide)
    .on("click", (e, d) => { e.stopPropagation(); show(e, d); if (d.depth === 1) zoomTo(d); });

  g.append("g").selectAll("text").data(nodes).join("text")
    .attr("class", d => "dlabel" + (d.depth === 1 ? " root" : "") + (d.data.state === "locked" ? " locked" : ""))
    .attr("font-size", d => d.depth === 1 ? fs * 1.55 : fs)
    .attr("stroke-width", fs * 0.28)
    .attr("dy", "0.32em")
    .attr("transform", d => {
      if (d.height > 0) {
        const [x, y] = xy(d);
        return `translate(${x},${y - radius(d.data) - (d.depth === 1 ? fs * 1.1 : fs * 0.75)})`;
      }
      const flip = d.x >= Math.PI;
      return `rotate(${d.x * 180 / Math.PI - 90}) translate(${d.y},0)` + (flip ? " rotate(180)" : "");
    })
    .attr("x", d => d.height > 0 ? 0 : (d.x < Math.PI ? 1 : -1) * (radius(d.data) + 5))
    .attr("text-anchor", d => d.height > 0 ? "middle" : d.x < Math.PI ? "start" : "end")
    .text(d => d.data.name);

  svg.on("click", hide);
  function zoomTo(d) { zoomRoot(d.descendants().map(xy)); }
}

function discList(GD) {
  const children = new Map();
  for (const n of GD.nodes) {
    const p = n.parent || null;
    if (!children.has(p)) children.set(p, []);
    children.get(p).push(n);
  }
  const items = [];
  const walk = (parent, depth) => {
    for (const n of children.get(parent) || []) {
      let state = n.state && n.state !== "active" ? n.state : "";
      if (n.state === "locked" && (n.needs || []).length) state = "locked: needs " + n.needs.join(", ");
      const extra = [state, ...(n.goals || []).map(t => "goal: " + t)].filter(Boolean).join(" · ");
      items.push(h("li", { style: { "padding-left": `${depth * 18}px` } },
        h("div.li-main",
          h("span", { style: depth === 0 ? { "font-weight": "600" } : null }, h("span.swatch", { style: { background: `var(--root-${(GD.slots || {})[n.root] || 1})` } }), n.name),
          h("span.li-right", `${n.recent} in ${GD.days}d · ${n.total} all${n.training_total ? ` · ${n.training_total} training` : ""}`)),
        extra ? h("div.li-sub", { style: { "padding-left": "16px" } }, extra) : null,
        (n.where?.spots || []).length && depth > 0
          ? h("details.key.where-fold", { style: { "margin-left": "16px" } }, h("summary", "Where"), discWhere(n, false))
          : null));
      walk(n.id, depth + 1);
    }
  };
  walk(null, 0);
  return h("ul.list.disc-list", items);
}

// Where a sport was done, all time: each spot (or what was said when it isn't
// linked to a place), then the towns, regions and countries above them.
function discWhere(n, head = true) {
  const w = n.where;
  if (!w || !(w.spots || []).length) return null;
  const nums = x => `${x.sessions}${x.hours ? ` · ${x.hours}h` : ""}${x.last ? ` · ${short(x.last)}` : ""}`;
  const row = (name, sub, x) => h("li",
    h("div.li-main", h("span", name), h("span.li-right", nums(x))), sub ? h("div.li-sub", sub) : null);
  const kids = [];
  if (head) kids.push(h("div.where-head", `Where · ${n.name}, all time`));
  if (w.pool) kids.push(h("div.li-sub", `Wave pool ${w.pool} · elsewhere ${n.total - w.pool}`));
  kids.push(h("ul.list.where", w.spots.map(s =>
    row(s.name, [s.kind === "wave_pool" ? "wave pool" : null, s.within].filter(Boolean).join(" · "), s))));
  for (const [level, label] of [["town", "Towns"], ["region", "Regions"], ["country", "Countries"]]) {
    const rows = (w.areas || []).filter(a => a.level === level);
    if (rows.length) kids.push(h("div.where-head", label), h("ul.list.where", rows.map(a => row(a.name, null, a))));
  }
  return h("div.disc-where", kids);
}

// ---- conditions: rated surf per spot and flyability per site, drawn

// Rating 0–5 on one blue ordinal ramp (validated, light and dark: --rate-1..5);
// flat and missing are neutral. Text on a chip stays in ink, never the hue.
const rateStep = r => (r == null ? 0 : Math.min(5, Math.max(1, Math.ceil(r + 0.001))));
const dayName = (s, i) => (i === 0 ? "Today" : i === 1 ? "Tomorrow" : `${weekday(s, 3)} ${parseD(s)?.getDate() ?? ""}`);
const hrs = (a, b) => `${pad(a)}–${pad(b)}`;

function windArrow(from, kn) {
  // Points the way the wind blows. The drawn arrow points south (180°), so
  // turning it by the "from" bearing makes it point to from + 180°.
  const s = document.createElementNS(NS, "svg");
  s.setAttribute("viewBox", "0 0 24 24");
  s.setAttribute("class", "wind-arrow");
  s.setAttribute("aria-hidden", "true");
  s.style.transform = `rotate(${Number(from) || 0}deg)`;
  s.innerHTML = kn < 3 ? '<circle cx="12" cy="12" r="3.5"/>' : '<path d="M12 4v16M6.5 14.5 12 20l5.5-5.5"/>';
  return s;
}

function hourStrip(hours, value, hot, title) {
  // One bar per hour; the window (hot) at full strength, the rest muted.
  const s = document.createElementNS(NS, "svg");
  const n = hours.length || 1, w = 100 / n;
  s.setAttribute("viewBox", "0 0 100 22");
  s.setAttribute("preserveAspectRatio", "none");
  s.setAttribute("class", "hour-strip");
  s.setAttribute("role", "img");
  s.setAttribute("aria-label", title);
  hours.forEach((hr, i) => {
    const v = value(hr);
    const r = document.createElementNS(NS, "rect");
    const ht = Math.max(2, v * 20);
    r.setAttribute("x", String(i * w + 0.6));
    r.setAttribute("width", String(w - 1.2));
    r.setAttribute("y", String(22 - ht));
    r.setAttribute("height", String(ht));
    r.setAttribute("rx", "1");
    r.setAttribute("class", hot(hr) ? "hot" : "");
    r.style.fill = `var(--rate-${rateStep(hr.rating ?? (hr.ok ? 4 : 1))})`;
    if (hr.ok === false) r.style.fill = "var(--line-strong)";
    const t = document.createElementNS(NS, "title");
    t.textContent = `${pad(hr.hour)}:00 · ${hr.rating != null ? hr.rating.toFixed(1) : hr.ok ? "flyable" : "not flyable"}`;
    r.append(t);
    s.append(r);
  });
  return h("div.strip-wrap", s, h("div.strip-axis", h("span", `${pad(hours[0]?.hour ?? 6)}`), h("span", "12"), h("span", `${pad((hours.at(-1)?.hour ?? 18) + 1)}`)));
}

function surfRow(spot, day) {
  const flat = day.label === "FLAT";
  const step = flat ? 0 : rateStep(day.rating);
  const chip = h("div.rate-chip", { style: { "--chip": `var(--rate-${step})`, "--chip-ink": `var(--rate-ink-${step})` } },
    h("b", flat ? "–" : day.rating.toFixed(1)), h("span", day.label));
  const wind = day.wind_kn < 3 ? "glassy" : `${day.wind_kn} kn ${day.wind_dir}${day.offshore ? " · offshore" : ""}`;
  const facts = h("div.cond-facts",
    h("span", `${day.faces[0]}–${day.faces[1]} m`),
    h("span", `${day.period}s ${day.swell_dir}`),
    h("span.wind", windArrow(day.wind_from, day.wind_kn), wind),
    h("span", `${day.tide} tide ${day.tide_trend === "rising" ? "↑" : "↓"}`));
  const notes = [];
  if (spot.profiled === false) notes.push(h("span.faint", spot.id ? "rough: this spot has no profile yet" : "open-ocean forecast at your base: no spots here yet"));
  if (day.above_comfort) notes.push(h("span.flag", "⚠ above your comfort size"));
  if (day.drops_to) notes.push(h("span.faint", `${day.drops_to.label.toLowerCase()} by ${pad(day.drops_to.hour)}:00`));
  return h("li.cond-row", chip,
    h("div.cond-main",
      h("div.row.between", h("b.cond-name", spot.name), h("span.mono.cond-when", hrs(day.start, day.end))),
      facts,
      notes.length ? h("div.cond-notes", notes) : null,
      hourStrip(day.hours, hr => hr.rating / 5, hr => hr.hour >= day.start && hr.hour < day.end, `${spot.name} hourly rating`)));
}

function flyRow(site, day) {
  const pill = day.flyable
    ? h("span.status.good", icon("check"), `Flyable ${hrs(day.start, day.end)}`)
    : h("span.status.bad", "✕ Not flyable");
  const facts = day.flyable
    ? h("div.cond-facts",
        h("span.wind", windArrow(day.wind_from, day.wind_kn), `${day.wind_kn} kn ${day.wind_dir} aloft`),
        h("span", `gusts ${day.gust_kn} kn`),
        h("span", `thermals ${day.thermals}`),
        h("span", day.headroom_m > -500 ? `base ~${day.base_m.toLocaleString()} m (${day.headroom_m >= 0 ? "+" : ""}${day.headroom_m} over launch)` : "base below launch"))
    : h("div.cond-facts", (day.blockers || []).map(b => h("span", b)));
  return h("li.cond-row.fly",
    h("div.cond-main",
      h("div.row.between", h("b.cond-name", site.name), pill),
      facts,
      hourStrip(day.hours, hr => (hr.ok ? 1 : 0.25), hr => hr.ok, `${site.name} flyable hours`)));
}

function conditionsView(list, kind) {
  // Day tabs; under each, every spot ranked best first.
  const dates = [...new Set(list.flatMap(s => s.days.map(d => d.date)))].sort();
  if (!dates.length) return empty(null, "No forecast came back.");
  const box = h("div");
  const show = date => {
    const rows = list
      .map(s => ({ s, d: s.days.find(x => x.date === date) }))
      .filter(x => x.d)
      .sort((a, b) => kind === "surf" ? b.d.rating - a.d.rating : (b.d.flyable_hours || 0) - (a.d.flyable_hours || 0));
    const top = rows[0];
    const best = kind === "surf" && top && top.d.label !== "FLAT"
      ? h("div.best-bet", h("span.label", "Best bet"), h("b", `${top.s.name} · ${top.d.label.toLowerCase()} ${hrs(top.d.start, top.d.end)}`), h("span.muted", ` ${top.d.faces[0]}–${top.d.faces[1]} m`))
      : null;
    fill(box, best, h("ul.list.cond-list", rows.map(x => (kind === "surf" ? surfRow(x.s, x.d) : flyRow(x.s, x.d)))));
  };
  const tabs = seg(dates.map((d, i) => [d, dayName(d, i)]), dates[0], show, "Day");
  show(dates[0]);
  const legend = kind === "surf"
    ? h("div.rate-legend", h("span.faint", "Rating"), [1, 2, 3, 4, 5].map(n => h("i", { style: { background: `var(--rate-${n})` } })), h("span.faint", "0 → 5 against each spot's own best"))
    : null;
  return h("div", h("div.cond-tabs", tabs), legend, box);
}

function initConditions(c) {
  const box = h("div", { "aria-live": "polite" });
  const cache = {};
  const SRC = { surf: ["/api/surf", "spots"], fly: ["/api/fly", "sites"] };
  let cur = "surf";
  const show = (key, force) => {
    cur = key;
    if (cache[key] && !force) { fill(box, cache[key]); return; }
    load(box, () => api(SRC[key][0], { timeout: SLOW }), d => {
      const list = d[SRC[key][1]] || [];
      const node = list.length ? conditionsView(list, key) : empty(null, d.message || "Nothing to show.");
      cache[key] = h("div", node);
      if (cur === key) fill(box, cache[key]);
    });
  };
  c.head.append(seg([["surf", "Surf"], ["fly", "Fly"]], cur, k => show(k), "Conditions"));
  c.body.append(box, h("p.faint.cond-foot", "Open-Meteo model data, rated against each spot's profile and your own rules. Guidance only."));
  show(cur);
}

// ---- reports: usage, site

const repMoney = (x, cents = true) => `$${Number(x || 0).toLocaleString("en-US", { minimumFractionDigits: cents ? 2 : 0, maximumFractionDigits: cents ? 2 : 0 })}`;
const repMonth = (ym, style = "long") => new Date(`${ym}-15T12:00:00`).toLocaleDateString("en-US", { month: style });
const repDay = (iso, opts = { weekday: "short", month: "short", day: "numeric" }) => new Date(`${iso}T12:00:00`).toLocaleDateString("en-US", opts);
let REP_REGION = null;
function repCountry(code) {
  if (!code || code === "?") return "Unknown";
  try { REP_REGION = REP_REGION || new Intl.DisplayNames(["en"], { type: "region" }); return REP_REGION.of(code) || code; } catch { return code; }
}

const repHead = (text, aside) => h("div.rep-h", h("h3", text), aside || null);

// "2026-10-24T09:00" (already local) → "9 am"
function repHour(key) {
  const hr = Number(String(key).slice(11, 13));
  return `${hr % 12 || 12} ${hr < 12 ? "am" : "pm"}`;
}
const repTime = s => { const t = new Date(String(s).replace(" ", "T")); return Number.isNaN(+t) ? null : t; };
const repDur = s => s < 60 ? `${s} s` : s < 3600 ? `${Math.round(s / 60)} min` : `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`;

// One visit: a tappable row (where, when, how they came, what they tried)
// that opens to the pages in order and the rest.
function repVisit(v, sameDay) {
  const t = repTime(v.start);
  const at = !t ? "" : t.toLocaleString("en-US", sameDay
    ? { hour: "numeric", minute: "2-digit" }
    : { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  const where = [v.city, repCountry(v.country)].filter(x => x && x !== "Unknown").join(", ") || "Somewhere";
  const did = ["resume", "chess", "spacetime"].filter(k => v[k]);
  const play = [
    v.chess ? `Chess: ${v.games || v.moves ? `${plural(v.games, "game")}, ${plural(v.moves, "move")}` : "opened"}` : null,
    v.spacetime ? `Spacetime: ${v.sources || v.exports ? `${plural(v.sources, "source")}, ${plural(v.exports, "export")}` : "opened"}` : null,
    v.resume ? `Resume: ${v.resume > 1 ? `${v.resume} downloads` : "downloaded"}` : null,
  ].filter(Boolean);
  const facts = [
    v.region,
    [v.browser, v.os].filter(Boolean).join(" on "),
    v.seconds ? repDur(v.seconds) : null,
    v.visits > 1 ? `${v.visits} visits` : null,
    v.ref && v.source !== "(direct)" ? `via ${v.source}` : null,
  ].filter(Boolean);
  return h("details.fold.rep-v",
    h("summary", icon("chev", "chev"), h("div.rep-v-main",
      h("div.row.between", h("b", where), h("span.faint.mono", at)),
      h("div.rep-co-meta",
        v.ref ? h("span.chip.accent", v.ref) : h("span.muted", v.source === "(direct)" ? "direct" : v.source),
        v.device ? h("span.muted", words(v.device).toLowerCase()) : null,
        h("span.muted", plural(v.pages.length, "page")),
        did.map(k => h("span.chip", k))))),
    h("div.fold-body.rep-v-body",
      v.pages.length ? h("ol.rep-path.mono", v.pages.map(p => h("li", p))) : null,
      play.map(x => h("div", x)),
      facts.length ? h("div.muted", facts.join(" · ")) : null,
      v.recording ? h("a", { href: v.recording, target: "_blank", rel: "noopener" }, "Replay") : null));
}

// A single-series column chart. `cols`: [{label, value, read, hot}]; `read`
// is the line the readout shows on hover/focus, `hot` marks the emphasised
// column(s) when the rest are context. Columns are HTML, so they stretch.
function columns(cols, { idle, axis, label, emphasis = false, peakLabel = null, perCol = false }) {
  const max = Math.max(...cols.map(c => c.value), 0) || 1;
  const readout = h("p.rep-read", idle);
  const n = cols.length;
  const plot = h("div.rep-cols", { role: "list", "aria-label": label, style: { "--gap": n > 40 ? "1px" : "2px" } });
  cols.forEach((c, i) => {
    const pct = (c.value / max) * 100;
    const bar = h("i", { class: emphasis && !c.hot ? "ctx" : "", style: { height: c.value ? `max(${pct}%, 2px)` : "0" } });
    if (peakLabel === i && c.value) bar.append(h("b", c.short ?? String(c.value)));
    const col = h("div.rep-col", { role: "listitem", tabindex: "0", "aria-label": c.read }, bar);
    const on = () => { readout.textContent = c.read; plot.querySelectorAll(".rep-col.on").forEach(x => x.classList.remove("on")); col.classList.add("on"); };
    const off = () => { readout.textContent = idle; col.classList.remove("on"); };
    col.addEventListener("pointerenter", on);
    // A tap leaves its reading up; a mouse puts it back on the way out.
    col.addEventListener("pointerleave", e => { if (e.pointerType === "mouse") off(); });
    col.addEventListener("focus", on);
    col.addEventListener("blur", off);
    plot.append(col);
  });
  const ticks = h("div.rep-axis" + (perCol ? ".per" : ""), { "aria-hidden": "true", style: { "--gap": n > 40 ? "1px" : "2px" } }, axis.map(t => h("span", t)));
  return h("div.rep-chart", readout, plot, ticks);
}

// Ranked horizontal bars, one hue. rows: [{name, value, note, title}]
function ranked(rows, label) {
  const max = Math.max(...rows.map(r => r.value), 0) || 1;
  return h("div.hbars.rep-bars", { role: "list", "aria-label": label },
    rows.map(r => h("div.hbar", { role: "listitem", title: r.title || null },
      h("span.name", r.name),
      h("span", h("span.hb", { style: { display: "block", width: `${(100 * r.value) / max}%` } })),
      h("span.v", r.note ?? String(r.value)))));
}

function usageView(d) {
  const budget = Number(d.budget) || 0;
  const pct = budget ? Math.min(100, (d.spent / budget) * 100) : 0;
  const proj = d.projected ?? null;
  const over = proj != null && budget && proj > budget;
  const projPct = budget && proj != null ? Math.min(100, (proj / budget) * 100) : null;
  const [y, m] = String(d.month).split("-").map(Number);
  const last = new Date(y, m, 0).getDate();
  const kinds = d.by_kind || [];
  const hist = (d.history || []).filter((x, i, a) => i === a.length - 1 || x.usd > 0 || a.slice(0, i).some(p => p.usd > 0));

  const head = h("div.rep-hero",
    h("div", h("b.big-num", repMoney(d.spent)), h("span.muted", ` of ${repMoney(budget, false)}`)),
    h("span.mono.faint.num", `${Math.round(budget ? (d.spent / budget) * 100 : 0)}%`));
  const meter = h("div.rep-meter", { role: "meter", "aria-valuenow": String(d.spent), "aria-valuemin": "0", "aria-valuemax": String(budget), "aria-label": `API spend in ${repMonth(d.month)}` },
    h("div", { class: pct >= 90 ? "over" : "", style: { width: `${pct}%` } }),
    projPct != null && proj > d.spent ? h("i", { title: `Projected ${repMoney(proj)}`, style: { left: `${projPct}%` } }) : null);
  const pace = proj == null ? null
    : over ? h("p.rep-pace", h("span.status.bad", `On pace for ${repMoney(proj, false)}`), h("span.muted", ` by ${repMonth(d.month, "short")} ${last}, over budget`))
    : h("p.rep-pace.muted", `${repMonth(d.month)} so far · on pace for ${repMoney(proj, false)} by the ${last}${last === 31 ? "st" : "th"}`);

  return h("div.rep",
    head, meter, pace,
    kinds.length ? h("section.rep-sec", repHead("By kind"), ranked(kinds.map(k => ({ name: words(k.kind), value: k.usd, note: repMoney(k.usd) })), "Spend by kind")) : null,
    hist.length > 1 ? h("section.rep-sec", repHead("By month"), columns(
      hist.map((x, i) => ({ value: x.usd, hot: i === hist.length - 1, read: `${repMonth(x.month)} ${x.month.slice(0, 4)}: ${repMoney(x.usd)}${i === hist.length - 1 ? " so far" : ""}`, short: repMoney(x.usd, false) })),
      { idle: `Last ${hist.length} months · tap a month`, axis: hist.map(x => repMonth(x.month, "short")), label: "Spend by month", emphasis: true, perCol: true, peakLabel: hist.length - 1 })) : null);
}

function siteView(d) {
  const days = d.days;
  if (!d.people && !d.resume) return h("div.rep", empty(null, `No visitors in the last ${days === 1 ? "24 hours" : plural(days, "day")}.`));
  const tiles = h("div.tiles.rep-tiles",
    h("div.tile", h("b", num(d.people)), h("span", "Visitors")),
    h("div.tile", h("b", num(d.views)), h("span", "Page views")),
    h("div.tile", h("b", num(d.resume)), h("span", "Resume")));

  // One day charts by local hour ("2026-10-24T09:00"), longer ranges by day.
  const hourly = (d.by_hour || []).length > 0;
  const byDay = hourly ? d.by_hour : d.by_day || [];
  const when = hourly ? repHour : k => repDay(k);
  const tick = hourly ? repHour : k => repDay(k, { month: "short", day: "numeric" });
  let peak = 0;
  byDay.forEach((r, i) => { if (r.people > byDay[peak].people) peak = i; });
  const total = byDay.reduce((s, r) => s + r.people, 0);
  const axis = byDay.length ? [tick(byDay[0].key), tick(byDay[byDay.length - 1].key)] : [];
  const daily = byDay.length ? h("section.rep-sec", repHead(hourly ? "Visitors by hour" : "Visitors by day"), columns(
    byDay.map(r => ({ value: r.people, read: `${when(r.key)}: ${plural(r.people, "visitor")}, ${plural(r.n, "view")}` })),
    { idle: byDay[peak].people ? `Busiest ${when(byDay[peak].key)}, ${plural(byDay[peak].people, "visitor")}` : "No visitors", axis, label: `Visitors per ${hourly ? "hour" : "day"}, ${total} in all`, peakLabel: peak })) : null;

  const list = (title, rows, name) => rows && rows.length ? h("section.rep-sec", repHead(title),
    ranked(rows.map(r => ({ name: name ? name(r.key) : r.key, value: r.people, title: `${r.key}: ${plural(r.people, "person")} · ${r.n}` })), title)) : null;
  const refs = (d.by_ref || []).map(r => ({ key: r.key === "(none)" ? "no ref" : r.key, people: r.people, n: r.people }));

  const e = d.engagement;
  const eng = e ? h("section.rep-sec", repHead("Projects"), h("div.rep-eng",
    h("div", h("b", "Chess"), h("span.muted", `${plural(e.games, "game")} · ${plural(e.moves, "move")}${e.engine_s ? ` · engine ${e.engine_s} s` : ""}`)),
    h("div", h("b", "Spacetime"), h("span.muted", `${plural(e.sources, "source")} · ${plural(e.exports, "export")}`)))) : null;

  const visitors = d.visitors || [];
  const visits = visitors.length ? h("section.rep-sec", repHead("Visits", h("span.faint.mono", visitors.length >= 50 ? "latest 50" : String(visitors.length))),
    h("ul.list.rep-co", visitors.map(v => h("li", repVisit(v, hourly))))) : null;

  // Company visits already in the list above aren't repeated; older ones are.
  const listed = new Set(visitors.map(v => v.session));
  const older = (d.company || []).filter(v => !listed.has(v.session));
  const company = older.length ? h("section.rep-sec", repHead(visitors.length ? "Earlier company refs" : "Company refs", h("span.faint.mono", String(older.length))),
    h("ul.list.rep-co", older.map(v => {
      const did = ["resume", "chess", "spacetime"].filter(k => v[k]);
      const where = [v.city, v.country && repCountry(v.country)].filter(Boolean).join(", ");
      return h("li",
        h("div.row.between", h("b", v.ref), h("span.faint.mono", repDay(v.first_seen, { month: "short", day: "numeric" }))),
        h("div.rep-co-meta",
          h("span", plural(v.pages.length, "page")),
          did.map(k => h("span.chip.accent", k)),
          where ? h("span.muted", where) : null,
          v.recording ? h("a", { href: v.recording, target: "_blank", rel: "noopener" }, "Replay") : null),
        v.pages.length ? h("div.rep-pages.mono.faint", v.pages.slice(0, 6).join("  ")) : null);
    }))) : null;

  return h("div.rep",
    tiles, daily, visits, company,
    h("div.rep-grid",
      list("Top pages", d.pages),
      list("Came from", d.sources),
      list("Countries", d.countries, repCountry),
      list("By ref", refs),
      list("Devices", d.devices, k => words(k === "?" ? "unknown" : k))),
    eng);
}

function initReports(c) {
  const box = h("div", { "aria-live": "polite" });
  const cache = {};
  let cur = "usage", siteDays = "7";
  const rangeSeg = seg([["1", "1 d"], ["7", "7 d"], ["30", "30 d"], ["90", "90 d"]], siteDays, v => { siteDays = v; show("site"); }, "Site range");
  rangeSeg.classList.add("rep-range");
  const show = (key, force) => {
    cur = key;
    rangeSeg.hidden = key !== "site";
    const ck = key === "site" ? `site${siteDays}` : key;
    if (cache[ck] && !force) { fill(box, cache[ck]); return; }
    const path = key === "usage" ? "/api/usage" : `/api/site?days=${siteDays}`;
    load(box, () => api(path), d => {
      let node;
      if (key === "usage") node = usageView(d);
      else if (d.data) node = siteView(d.data);
      else if (d.text != null) node = pre(d.text);
      else node = empty(null, d.message === "not configured" ? "Site analytics aren't set up (no PostHog key)." : d.message || "Nothing to show.");
      cache[ck] = h("div", node, h("button.btn.ghost.rep-refresh", { type: "button", onclick: () => show(cur, true) }, "Refresh"));
      if ((cur === "site" ? `site${siteDays}` : cur) === ck) fill(box, cache[ck]);
    });
  };
  c.body.append(h("div.rep-top", seg([["usage", "API spend"], ["site", "Site"]], cur, k => show(k), "Report"), rangeSeg), box);
  show(cur);
}

// ---- rankings

// Category tabs → one numbered list, best first; the score is relative to the
// list. Reorder by dragging the handle (pointer events, so touch works), or
// the ⋯ sheet (up/down, rank again, remove).

const RK = { data: null, cat: null, reload: null };

function initRankings(body) {
  const tabs = h("div.rk-tabs");
  const box = h("div");
  const draw = () => {
    const d = RK.data;
    const counts = d.counts || {};
    fill(tabs, seg((d.categories || []).map(c => [c, h("span", words(c), counts[c] ? h("small.rk-count", counts[c]) : null)]),
      RK.cat, v => { RK.cat = v; try { localStorage.setItem("daylog.rankCat", v); } catch {} draw(); }, "Category"));
    fill(box, rankList(d, RK.cat));
  };
  RK.reload = (cat) => {
    if (cat) RK.cat = cat;
    return api("/api/rankings").then(d => { RK.data = d; draw(); }, e => fill(box, errorBox(e, () => RK.reload())));
  };
  load(box, () => api("/api/rankings"), d => {
    RK.data = d;
    let saved = null;
    try { saved = localStorage.getItem("daylog.rankCat"); } catch {}
    const cats = d.categories || [];
    RK.cat = cats.includes(saved) ? saved : (cats.find(c => (d.counts || {})[c]) || cats[0]);
    draw();
  });
  body.append(tabs, box);
}

const rankItems = cat => (RK.data && (RK.data.lists || {})[cat]) || [];

// Compact by default: the top RANK_PEEK of a list, the rest behind "Show all".
const RANK_PEEK = 5;
function rankList(d, cat) {
  const items = rankItems(cat);
  const add = h("button.btn.sm", { type: "button", onclick: () => rankFlow(null, { category: cat }) }, icon("plus"), `Rank ${words(cat)}`);
  if (!items.length) return h("div.rk-empty", empty(`No ${words(cat)} ranked yet.`, "Rank somewhere you've been."), add);
  RK.open = RK.open || {};
  const open = RK.open[cat] || items.length <= RANK_PEEK + 1;
  const shown = open ? items : items.slice(0, RANK_PEEK);
  const toggle = items.length > RANK_PEEK + 1 ? h("button.btn.ghost.sm.rk-all", { type: "button", onclick: () => {
    RK.open[cat] = !open; const box = toggle.closest(".rk"); if (box) box.replaceWith(rankList(d, cat));
  } }, open ? "Show fewer" : `Show all ${items.length}`) : null;
  return h("div.rk", { "data-cat": cat },
    h("ol.rk-list", shown.map(it => rankItem(cat, it))),
    toggle,
    h("div.btns", { style: { "margin-top": "10px" } }, add));
}

function rankItem(cat, it) {
  const handle = h("button.rk-handle", { type: "button", "aria-label": `Reorder ${it.name}. Arrow keys move it.` },
    h("span", { "aria-hidden": "true" }, "⋮⋮"));
  const more = h("button.icon-btn.rk-more", { type: "button", "aria-label": `Options for ${it.name}`, onclick: () => rankSheet(cat, it) },
    h("span", { "aria-hidden": "true" }, "⋯"));
  // The score's colour runs green (top) to red (bottom) of this list.
  const heat = it.score != null ? Math.round(((it.score - 1) / 9) * 100) : 50;
  const el = h("li.rk-item", { "data-id": it.id, style: { "--heat": `${heat}%` } },
    handle,
    h("span.rk-rank.num", it.rank),
    h("button.rk-name", { type: "button", onclick: () => placeSheet(it.id, it.name) },
      h("span.rk-title", it.name),
      it.region ? h("span.rk-sub", it.region) : null),
    it.score != null ? h("span.rk-score.num", Number(it.score).toFixed(1)) : null,
    more);
  dragHandle(handle, el, cat);
  handle.addEventListener("keydown", e => {
    if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
    e.preventDefault();
    stepItem(cat, it.id, e.key === "ArrowUp" ? -1 : 1, true);
  });
  return el;
}

const rankIndex = (cat, id) => rankItems(cat).findIndex(x => x.id === id);

function stepItem(cat, id, dir, refocus) {
  const i = rankIndex(cat, id);
  const index = i + dir;
  if (i < 0 || index < 0 || index > rankItems(cat).length - 1) return;
  moveItem(cat, id, index, refocus);
}

async function moveItem(cat, id, index, refocus) {
  try {
    await post("/api/rankings/move", { category: cat, item: id, index }, NORMAL);
    await RK.reload();
    announce("Moved.");
    if (refocus) $(`.rk-item[data-id="${CSS.escape(id)}"] .rk-handle`)?.focus();
  } catch (e) {
    announce(e.message || "Couldn't move it.");
    RK.reload();
  }
}

// Pointer drag on the handle: a floating copy follows the finger, a line shows
// where it lands, and the page scrolls near the screen edges.
function dragHandle(handle, el, cat) {
  handle.addEventListener("pointerdown", e => {
    if (e.button !== 0) return;
    e.preventDefault();
    handle.setPointerCapture(e.pointerId);
    const box = el.getBoundingClientRect();
    const dy = e.clientY - box.top;
    const ghost = el.cloneNode(true);
    ghost.classList.add("rk-ghost");
    Object.assign(ghost.style, { width: `${box.width}px`, left: `${box.left}px`, top: `${box.top}px` });
    document.body.append(ghost);
    el.classList.add("rk-dragging");
    const list = el.closest(".rk-list");
    const line = h("li.rk-line", { "aria-hidden": "true" });
    let y = e.clientY, target = null, raf = 0;
    const place = () => {
      const items = [...list.querySelectorAll(".rk-item")].filter(x => x !== el);
      let index = items.findIndex(x => { const r = x.getBoundingClientRect(); return y < r.top + r.height / 2; });
      if (index < 0) index = items.length;
      if (items[index]) list.insertBefore(line, items[index]); else list.append(line);
      target = index;
    };
    const tick = () => {
      const edge = 72, bottom = innerHeight - (coarse.matches ? 90 : 20);
      if (y < edge) scroller.scrollBy(0, -Math.ceil((edge - y) / 6));
      else if (y > bottom - edge) scroller.scrollBy(0, Math.ceil((y - bottom + edge) / 6));
      ghost.style.top = `${y - dy}px`;
      place();
      raf = requestAnimationFrame(tick);
    };
    const move = ev => { y = ev.clientY; };
    const end = ev => {
      cancelAnimationFrame(raf);
      handle.removeEventListener("pointermove", move);
      handle.removeEventListener("pointerup", end);
      handle.removeEventListener("pointercancel", end);
      ghost.remove();
      line.remove();
      el.classList.remove("rk-dragging");
      const from = rankIndex(cat, el.dataset.id);
      if (ev.type === "pointerup" && target != null && from >= 0 && from !== target) {
        // Show it where it was dropped right away; the reload renumbers.
        const items = [...list.querySelectorAll(".rk-item")].filter(x => x !== el);
        if (items[target]) list.insertBefore(el, items[target]); else list.append(el);
        moveItem(cat, el.dataset.id, target);
      }
    };
    handle.addEventListener("pointermove", move);
    handle.addEventListener("pointerup", end);
    handle.addEventListener("pointercancel", end);
    raf = requestAnimationFrame(tick);
  });
}

// The accessible way to do what a drag does, plus re-rank and remove.
function rankSheet(cat, it) {
  if (rankIndex(cat, it.id) < 0) return;
  const res = h("div");
  const act = (label, fn, cls = "") => h("button.btn" + cls, { type: "button", onclick: fn }, label);
  const close = fn => () => { sheet.close(); fn(); };
  const last = rankItems(cat).length - 1;
  const body = h("div.stack-lg",
    h("div.chips", h("span.chip.accent", `#${it.rank} ${words(cat)}`), it.score != null ? h("span.chip", Number(it.score).toFixed(1)) : null,
      it.region ? h("span.chip", it.region) : null),
    h("div.btns",
      act("Move up", close(() => stepItem(cat, it.id, -1))),
      act("Move down", close(() => stepItem(cat, it.id, 1))),
      act("To top", close(() => moveItem(cat, it.id, 0))),
      act("To bottom", close(() => moveItem(cat, it.id, last)))),
    h("div.btns",
      act("Rank again", () => rankFlow({ id: it.id, name: it.name, category: cat }), ".primary"),
      act("Remove", async e => {
        e.currentTarget.disabled = true;
        try {
          const r = await post("/api/rankings/remove", { category: cat, item: it.id }, NORMAL);
          sheet.close(); announce(r.message || "Removed."); RK.reload();
        } catch (err) { fill(res, errorBox(err)); e.currentTarget.disabled = false; }
      }, ".danger")),
    res);
  openSheet(it.name, body);
}

// Rank a place: pick it (search), then "which was better?" until it's placed.
// The server holds nothing between steps: each answer carries the bounds.
function rankFlow(place, opts = {}) {
  const body = openSheet(place ? `Rank ${place.name}` : "Rank a place", h("div"));
  const done = (r) => {
    fill(body, h("div.stack-lg",
      okMsg(r.message || "Ranked."),
      h("div.btns", h("button.btn.primary", { type: "button", onclick: () => sheet.close() }, "Done"))));
    announce(r.message || "Ranked.");
    if (RK.reload) RK.reload(r.category);
  };
  const step = r => {
    if (r.done) { done(r); return; }
    const pick = answer => () => send(() => post("/api/rankings/session/next", { ...r.state, answer }, NORMAL));
    const opt = (p, answer) => h("button.rk-choice", { type: "button", onclick: pick(answer) },
      h("b", p.name), p.region ? h("span", p.region) : null);
    fill(body, h("div.stack-lg",
      h("div.row.between", h("h3.rk-q", "Which was better?"),
        h("span.faint.mono.rk-left", r.left > 1 ? `≤ ${r.left} more` : "last one")),
      h("div.rk-choices", opt(r.place, "better"), h("div.rk-vs", "or"), opt(r.other, "worse")),
      h("button.btn.ghost.block", { type: "button", onclick: pick("tie") }, "Too close to call")));
  };
  const send = async call => {
    const keep = [...body.children];
    body.querySelectorAll("button").forEach(b => { b.disabled = true; });
    try { step(await call()); } catch (e) {
      if (e.status === 409) { fill(body, errorBox(e), h("div.btns", h("button.btn", { type: "button", onclick: () => start(place) }, "Start again"))); return; }
      fill(body, ...keep, errorBox(e));
      body.querySelectorAll("button").forEach(b => { b.disabled = false; });
    }
  };
  const start = p => {
    place = p;
    $("#sheet-title").textContent = `Rank ${p.name}`;
    fill(body, skeleton());
    return send(() => post("/api/rankings/session", { place: p.id, category: p.category || undefined, card: opts.card ? opts.card.id : undefined }, NORMAL)
      .then(r => { if (opts.card) { cardDone(opts.card, `Ranking ${p.name}…`); opts.card = null; } return r; }));
  };
  const searchStep = () => {
    const kinds = (RK.data && RK.data.kinds) || {};
    const catOf = k => Object.keys(kinds).find(c => kinds[c].includes(k));
    const input = h("input.input", { type: "search", placeholder: "Search places", "aria-label": "Search places", autocomplete: "off", enterkeyhint: "search" });
    const results = h("div.rk-results", { "aria-live": "polite" });
    let timer = 0, seq = 0;
    const search = () => {
      const q = input.value.trim();
      const mine = ++seq;
      if (q.length < 2) { fill(results); return; }
      fill(results, skeleton());
      api(`/api/places?q=${encodeURIComponent(q)}`).then(d => {
        if (mine !== seq) return;
        const list = (d.results || []).map(p => ({ ...p, category: catOf(p.kind) })).filter(p => p.category);
        fill(results, list.length
          ? h("ul.list", list.map(p => h("li", { style: { padding: "0" } }, h("button.li-btn", { type: "button", onclick: () => start(p) },
            h("div", { style: { padding: "10px 0" } }, h("div.li-main", h("span", p.name), h("span.li-right", words(p.category))), sub(p.path))))))
          : empty(null, `No rankable place matches “${q}”.`));
      }, e => { if (mine === seq) fill(results, errorBox(e, search)); });
    };
    input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(search, 250); });
    fill(body, input, results);
    setTimeout(() => input.focus(), 60);
  };
  if (!place) searchStep();
  else start(place);
}

// ---- recent changes with undo

function loadChanges(body) {
  load(body, () => api("/api/changes"), d => {
    const list = d.changes || [];
    if (!list.length) { body.append(empty(null, "No recent changes.")); return; }
    const SHOWN = 5;
    const ul = h("ul.list.changes", list.map((ch, i) => {
        const res = h("div");
        const btn = h("button.btn.ghost.danger", { type: "button", "aria-label": `Undo: ${ch.subject}` }, icon("undo"), "Undo");
        btn.addEventListener("click", async () => {
          const ok = await confirmSheet("Undo this change?", `**${ch.subject}**\n\nCommit ${String(ch.sha).slice(0, 7)}. This reverts it in the vault; the revert itself shows up here and can be undone too.`, "Revert", true);
          if (!ok) return;
          runSlow({
            target: res, button: btn, label: "Reverting…", call: () => post(`/api/changes/${encodeURIComponent(ch.sha)}/revert`, {}, NORMAL),
            render: r => { res.append(okMsg(r.message || "Reverted.")); S.homeStale = true; setTimeout(() => loadChanges(body), 1800); },
          });
        });
        return h("li", { hidden: i >= SHOWN }, h("div.change", h("span.subj", ch.subject), btn), res);
      }));
    body.append(ul);
    if (list.length > SHOWN) {
      body.append(h("button.btn.ghost.more", { type: "button", onclick: e => { ul.querySelectorAll("li[hidden]").forEach(x => { x.hidden = false; }); e.currentTarget.remove(); } }, `Show ${list.length - SHOWN} more`));
    }
  });
}

// ================================================================ HEALTH

// Trends from the watch, phone and computer (GET /api/health): facts and how
// they drift from your own usual, never a score. Charts are plain inline SVG,
// redrawn at their card's width; a day with nothing measured is a gap, not a 0.

const HL_KEY = "daylog.healthDays";
const HL = { days: "30", body: null, last: null, data: null };
// One observer redraws every chart at its new width; a re-render starts it afresh.
const hlDraw = new WeakMap();
const hlSizes = new ResizeObserver(entries => entries.forEach(e => hlDraw.get(e.target)?.()));

function svg(tag, attrs, ...kids) {
  const el = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v != null && v !== false) el.setAttribute(k, String(v));
  for (const k of kids.flat(Infinity)) {
    if (k == null || k === false || k === "") continue;
    el.append(k instanceof Node ? k : String(k)); // text nodes only
  }
  return el;
}
const tipOf = text => svg("title", null, text);

const MINUS = "−";
// A clock from hours on the wake day's axis: -0.5 is 23:30, 25 is 01:00.
const clk = x => { const m = ((Math.round(x * 60) % 1440) + 1440) % 1440; return `${pad(Math.floor(m / 60))}:${pad(m % 60)}`; };
const dur = x => { const m = Math.round(x); return m >= 60 ? `${Math.floor(m / 60)} h ${pad(m % 60)}` : `${m} min`; };
const thou = x => Math.round(x).toLocaleString("en-US");
const avgOf = (rows, key) => { const v = rows.map(r => r[key]).filter(x => typeof x === "number"); return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null; };
const has = (rows, key) => rows.some(r => typeof r[key] === "number");
const dayLabel = s => `${weekday(s, 3)} ${short(s)}`;
const when = r => (r._week ? `Week of ${short(r.date)}, avg of ${plural(r._n, "day")}` : dayLabel(r.date));

// A year of days is too many slots for a phone: chart it by week (each value
// the average of the days that had one), counted back from today.
function weekly(rows) {
  const out = [];
  for (let end = rows.length; end > 0; end -= 7) {
    const chunk = rows.slice(Math.max(0, end - 7), end);
    const w = { date: chunk[0].date, _week: true, _n: chunk.filter(r => Object.keys(r).length > 1).length };
    const keys = new Set(chunk.flatMap(r => Object.keys(r).filter(k => typeof r[k] === "number")));
    for (const k of keys) w[k] = avgOf(chunk, k);
    if (w.bed_h != null && w.wake_h != null) { w.bed = clk(w.bed_h); w.wake = clk(w.wake_h); }
    out.unshift(w);
  }
  return out;
}

// How each key reads as a tile, and its change against the usual (neutral
// words: "+12 min vs usual", "20 min later than usual"; never good or bad).
const vsUsual = (c, text, unit = "") => (/^0( |$)/.test(text) ? "same as usual" : `${c > 0 ? "+" : MINUS}${text}${unit} vs usual`);
const HK = {
  sleep_h: { label: "Sleep", val: x => [num(x), "h"], delta: c => vsUsual(c, num(Math.abs(c)), " h") },
  bed_h: {
    label: "Fell asleep", val: x => [clk(x), null],
    delta: c => { const m = Math.round(Math.abs(c) * 60); return m < 5 ? "same as usual" : `${dur(m)} ${c > 0 ? "later" : "earlier"} than usual`; },
  },
  resting_hr: { label: "Resting HR", val: x => [String(Math.round(x)), "bpm"], delta: c => vsUsual(c, String(Math.round(Math.abs(c))), " bpm") },
  hrv: { label: "HRV", val: x => [String(Math.round(x)), "ms"], delta: c => vsUsual(c, String(Math.round(Math.abs(c))), " ms") },
  steps: { label: "Steps", val: x => [thou(x), null], delta: c => vsUsual(c, thou(Math.abs(c))) },
  exercise_min: { label: "Exercise", val: x => [String(Math.round(x)), "min"], delta: c => vsUsual(c, String(Math.round(Math.abs(c))), " min") },
  // Averaged over the days that had any, so the tile says how many.
  workout_min: { label: "Workouts", val: x => [String(Math.round(x)), "min"], delta: c => vsUsual(c, String(Math.round(Math.abs(c))), " min"), per: true },
  screen_min: { label: "Screen time", val: x => [dur(x), null], delta: c => vsUsual(c, dur(Math.abs(c))), per: true },
};

function initHealth() {
  const root = $("#health");
  try { HL.days = localStorage.getItem(HL_KEY) || HL.days; } catch { /* private mode */ }
  if (!["7", "30", "90", "365"].includes(HL.days)) HL.days = "30";
  HL.last = h("span.hl-last");
  HL.body = h("div.hl-body");
  const range = seg([["7", "7 d"], ["30", "30 d"], ["90", "90 d"], ["365", "1 y"]], HL.days, v => {
    HL.days = v;
    try { localStorage.setItem(HL_KEY, v); } catch { /* private mode */ }
    loadHealth(true);
  }, "Range");
  fill(root, h("div.hl-top", range, HL.last), HL.body);
  loadHealth(false);
}

// First load shows a skeleton; a range change or a refresh keeps the old
// charts up, dimmed, until the new numbers arrive.
async function loadHealth(quiet) {
  const days = HL.days;
  if (quiet && HL.data) HL.body.classList.add("busy");
  else fill(HL.body, skeleton("tiles"));
  try {
    const d = await api(`/api/health?days=${days}`);
    if (days !== HL.days) return;
    HL.data = d;
    renderHealth(d);
  } catch (e) {
    if (days !== HL.days) return;
    fill(HL.body, errorBox(e, () => loadHealth(false)));
  } finally {
    if (days === HL.days) HL.body.classList.remove("busy");
  }
}

function renderHealth(d) {
  const rows = d.series || [];
  hlSizes.disconnect();
  fill(HL.last, d.last_measured ? `Last measured ${short(d.last_measured)}` : "");
  if (!d.last_measured) { fill(HL.body, h("div.grid", setupCard())); return; }
  const label = k => ((d.labels || {})[k] || [words(k)])[0];
  const week = card(1, "This week vs your usual", { cls: "wide" });
  const sleepC = card(2, "Sleep");
  const heart = card(3, "Heart");
  const act = card(4, "Activity");
  const screen = card(5, "Screen time");
  const together = card(6, "How things move together");
  const numbers = card(7, "Day by day");
  fill(HL.body, h("div.grid", week, h("div.col", sleepC, act, numbers), h("div.col", heart, screen, together)),
    h("p.cal-key.hl-src", "From Health Auto Export on the iPhone (Apple Watch), the Mac screen-time forwarder and the iPhone Screen Time shortcut. Setup: ", h("span.mono.hl-path", "docs/health-setup.md"), " in the repo."));
  weekTiles(week.body, d.baselines || {});
  const plot = rows.length > 120 ? weekly(rows) : rows;
  sleepCard(sleepC.body, rows, plot);
  heartCard(heart.body, rows, plot, d.baselines || {});
  activityCard(act.body, rows, plot, d.workouts || []);
  screenCard(screen.body, rows, plot, d.screen || {});
  togetherCard(together.body, d.correlations || [], label);
  numbersCard(numbers.body, rows);
}

function setupCard() {
  const c = card(1, "Nothing measured yet", { cls: "wide" });
  c.body.append(h("div.stack",
    h("p", "This tab fills in once your devices send their numbers. Three feeds, each optional:"),
    h("ul.list.hl-setup",
      li("Health Auto Export on the iPhone", null, sub("Apple Watch: sleep and its stages, resting heart rate, HRV, steps, exercise and workouts.")),
      li("Mac screen-time forwarder", null, sub("tools/screentime, reading ActivityWatch: apps and sites on the Mac.")),
      li("iPhone Screen Time shortcut", null, sub("The day's iPhone screen time per app."))),
    h("p.muted", "The setup guide is in the repo at ", h("span.mono.hl-path", "docs/health-setup.md"), ".")));
  return c;
}

// ---- this week vs your usual

function weekTiles(body, base) {
  const keys = Object.keys(HK).filter(k => base[k] && base[k].recent != null);
  if (!keys.length) { fill(body, empty(null, "Nothing measured in the last 7 days.")); return; }
  fill(body,
    h("div.tiles.hl-tiles", keys.map(k => {
      const b = base[k], spec = HK[k];
      const [v, unit] = spec.val(b.recent);
      const delta = b.change == null ? "no usual yet" : spec.delta(b.change);
      const usual = b.baseline == null ? "" : `; usual ${spec.val(b.baseline).filter(Boolean).join(" ")}`;
      const per = spec.per ? `avg of the ${plural(b.days, "day")} with any` : "";
      return h("div.tile.hl-tile", { title: `${spec.label}: last 7 days ${[v, unit].filter(Boolean).join(" ")}${usual}${per ? ` (${per})` : ""}` },
        h("b", v, unit ? h("small", unit) : null),
        h("span", spec.label),
        h("em.hl-delta", delta),
        per && b.days < 7 ? h("em.hl-note", `on ${b.days} of 7 days`) : null);
    })),
    h("p.cal-key", "The last 7 days' average against the 28 days before them."));
}

// ---- the chart frame

const niceStep = (span, count) => {
  const raw = span / count, p = 10 ** Math.floor(Math.log10(raw)), f = raw / p;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * p;
};
function niceScale(lo, hi, count = 3) {
  if (!(hi > lo)) { hi = lo + 1; lo = Math.max(0, lo - 1); }
  const st = niceStep(hi - lo, count);
  const a = Math.floor(lo / st) * st, b = Math.ceil(hi / st) * st;
  const ticks = [];
  for (let t = a; t <= b + st / 2; t += st) ticks.push(+t.toFixed(6));
  return { domain: [a, b], ticks };
}
// One style per axis: in full under 10,000, compact on an axis that reaches it.
const axisFmt = ticks => Math.max(...ticks) >= 10000 ? (t => `${+(t / 1000).toFixed(1)}K`) : (t => t.toLocaleString("en-US"));

// A bar from a baseline: 4px round at the data end, square at the base.
function colPath(x, w, yTop, yBase) {
  const hgt = yBase - yTop;
  if (hgt <= 0) return "";
  const r = Math.min(4, w / 2, hgt);
  if (w < 3) return `M${x},${yBase}V${yTop}H${x + w}V${yBase}Z`;
  return `M${x},${yBase}V${yTop + r}Q${x},${yTop} ${x + r},${yTop}H${x + w - r}Q${x + w},${yTop} ${x + w},${yTop + r}V${yBase}Z`;
}

// A chart over the range's days, one slot per day: value axis on the left,
// dates under it, and a readout line above that follows the pointer (or the
// arrow keys once focused). `marks(g)` returns the SVG marks for geometry g.
function dayPlot(rows, { label, height = 110, scale, down = false, tickFmt, marks, read, idle }) {
  const readout = h("p.hl-read", idle);
  const box = h("div.hl-plot");
  const wrap = h("div.hl-chart", readout, box);
  const n = rows.length;
  const fmt = tickFmt || axisFmt(scale.ticks);
  let geo = null, sel = null, band = null, drawnW = 0;
  const show = (i, speak) => {
    sel = i;
    if (!geo) return;
    if (i == null) { readout.textContent = idle; band.setAttribute("x", "-999"); return; }
    const text = read(rows[i], i);
    readout.textContent = text;
    band.setAttribute("x", String(geo.x(i) - geo.step / 2));
    if (speak) announce(text);
  };
  const lastWith = () => { for (let i = n - 1; i >= 0; i--) if (Object.keys(rows[i]).length > 1) return i; return n - 1; };
  const draw = () => {
    const W = Math.floor(box.clientWidth);
    if (!W || W === drawnW) return;
    drawnW = W;
    const labels = scale.ticks.map(fmt);
    const left = Math.max(...labels.map(t => t.length)) * 6.4 + 8, right = 4, top = 8, bottom = 20;
    const pw = W - left - right, step = pw / n;
    const [lo, hi] = scale.domain;
    const frac = v => (v - lo) / (hi - lo);
    const y = v => down ? top + frac(v) * height : top + height - frac(v) * height;
    const bw = step >= 6 ? Math.min(24, step - 2) : Math.max(0.6, step * 0.72);
    geo = { x: i => left + step * (i + 0.5), y, step, bw, top, height, left, W, base: top + height };
    band = svg("rect", { class: "hl-band", x: -999, y: top, width: Math.max(step, 2), height });
    const grid = svg("g", { class: "hl-grid", "aria-hidden": "true" }, scale.ticks.map((t, j) => [
      svg("line", { x1: left, x2: W - right, y1: Math.round(y(t)) + 0.5, y2: Math.round(y(t)) + 0.5 }),
      svg("text", { x: left - 6, y: y(t), dy: "0.32em", "text-anchor": "end" }, labels[j]),
    ]));
    const at = [0, n - 1];
    if (pw > 280 && n > 2) at.splice(1, 0, Math.floor((n - 1) / 2));
    const xs = svg("g", { class: "hl-x", "aria-hidden": "true" }, at.map((i, j) =>
      svg("text", { x: j === 0 ? left : j === at.length - 1 ? W - right : geo.x(i), y: top + height + 15, "text-anchor": j === 0 ? "start" : j === at.length - 1 ? "end" : "middle" }, short(rows[i].date))));
    const s = svg("svg", { class: "hl-svg", width: W, height: top + height + bottom, viewBox: `0 0 ${W} ${top + height + bottom}`, role: "img", "aria-label": label, tabindex: 0 },
      band, grid, svg("g", null, marks(geo)), xs);
    const idxAt = e => {
      const r = s.getBoundingClientRect();
      return Math.max(0, Math.min(n - 1, Math.floor((e.clientX - r.left - left) / step)));
    };
    s.addEventListener("pointermove", e => show(idxAt(e)));
    s.addEventListener("pointerdown", e => show(idxAt(e)));
    // A tap leaves its reading up; a mouse puts it back on the way out.
    s.addEventListener("pointerleave", e => { if (e.pointerType === "mouse") show(null); });
    s.addEventListener("focus", () => show(sel ?? lastWith(), true));
    s.addEventListener("blur", () => show(null));
    s.addEventListener("keydown", e => {
      const moves = { ArrowLeft: -1, ArrowRight: 1, Home: -n, End: n };
      if (!(e.key in moves)) return;
      e.preventDefault();
      show(Math.max(0, Math.min(n - 1, (sel ?? lastWith()) + moves[e.key])), true);
    });
    fill(box, s);
    if (sel != null) show(sel);
  };
  hlDraw.set(box, draw);
  hlSizes.observe(box);
  return wrap;
}

// A line through the days that have a value: gaps stay gaps. Dots on every
// point when there's room, and always on a point with no neighbour.
function lineMarks(rows, key, g, cls, fmtV) {
  const segs = [];
  let cur = [];
  rows.forEach((r, i) => {
    if (typeof r[key] === "number") cur.push(i);
    else if (cur.length) { segs.push(cur); cur = []; }
  });
  if (cur.length) segs.push(cur);
  const dots = g.step >= 9;
  const out = segs.filter(s => s.length > 1).map(s =>
    svg("path", { class: `hl-line ${cls}`, d: s.map((i, j) => `${j ? "L" : "M"}${g.x(i).toFixed(1)},${g.y(rows[i][key]).toFixed(1)}`).join("") }));
  for (const s of segs) {
    if (!dots && s.length > 1) continue;
    for (const i of s) out.push(svg("circle", { class: `hl-dot ${cls}`, cx: g.x(i), cy: g.y(rows[i][key]), r: dots ? 4 : 3 }, tipOf(`${when(rows[i])}: ${fmtV(rows[i][key])}`)));
  }
  return out;
}

// The usual as a dashed reference, labelled at the right end.
// (Line first, label last: the label sits over the data, ringed in the surface.)
function refMarks(g, value) {
  if (value == null) return [[], []];
  const y = Math.round(g.y(value)) + 0.5;
  return [[svg("line", { class: "hl-ref", x1: g.left, x2: g.W - 4, y1: y, y2: y })],
    [svg("text", { class: "hl-ref-label", x: g.W - 6, y: y - 5, "text-anchor": "end" }, `usual ${Math.round(value)}`)]];
}

function columnMarks(rows, key, g, cls, fmtV) {
  return rows.flatMap((r, i) => typeof r[key] === "number" && r[key] > 0
    ? [svg("path", { class: `hl-col ${cls}`, d: colPath(g.x(i) - g.bw / 2, g.bw, g.y(r[key]), g.base) }, tipOf(`${when(r)}: ${fmtV(r[key])}`))]
    : []);
}

// Stacked from the base, bottom first; a 2px surface gap between parts.
function stackMarks(rows, parts, g, tip) {
  const out = [];
  rows.forEach((r, i) => {
    const vals = parts.map(p => (typeof r[p.key] === "number" ? Math.max(0, r[p.key]) : 0));
    if (!vals.some(v => v > 0)) return;
    const x0 = g.x(i) - g.bw / 2;
    const title = tipOf(tip(r));
    let acc = 0;
    const top = vals.reduce((m, v, j) => (v > 0 ? j : m), 0);
    vals.forEach((v, j) => {
      if (!v) return;
      const yBase = g.y(acc) - (acc > 0 && g.bw >= 3 ? 2 : 0);
      acc += v;
      const yTop = g.y(acc);
      if (yBase - yTop <= 0.5) return;
      const d = j === top ? colPath(x0, g.bw, yTop, yBase) : `M${x0},${yBase}V${yTop}H${x0 + g.bw}V${yBase}Z`;
      out.push(svg("path", { class: `hl-col ${parts[j].cls}`, d }, title.cloneNode(true)));
    });
  });
  return out;
}

const subHead = (text, aside) => h("div.rep-h", h("h3", text), aside ? h("span.mono.faint", aside) : null);
const legend = items => h("div.hl-legend", items.map(([cls, text]) => h("span", h("i", { class: cls }), text)));
const statRow = items => h("div.hl-avgs", items.filter(x => x[1] != null).map(([lab, v, unit]) => h("div", h("b", v, unit ? h("small", unit) : null), h("span", lab))));

// ---- sleep

function sleepCard(body, rows, plot) {
  const nights = rows.filter(r => typeof r.bed_h === "number" && typeof r.wake_h === "number");
  if (!has(rows, "sleep_h") && !nights.length) { fill(body, empty(null, "No sleep in this range. The Apple Watch sends it through Health Auto Export.")); return; }
  const sleepText = r => typeof r.sleep_h === "number"
    ? `${num(r.sleep_h)} h asleep${r.sleep_deep_h ? ` · deep ${num(r.sleep_deep_h)}` : ""}${r.sleep_rem_h ? ` · REM ${num(r.sleep_rem_h)}` : ""}` : "";
  const parts = [];
  if (nights.length) {
    const lo = Math.min(-2, Math.floor(Math.min(...nights.map(r => r.bed_h)))), hi = Math.max(8, Math.ceil(Math.max(...nights.map(r => r.wake_h))));
    const st = hi - lo > 12 ? 3 : 2;
    const ticks = [];
    for (let t = Math.ceil(lo / st) * st; t <= hi; t += st) ticks.push(t);
    const tell = r => `${when(r)}: ${r.bed}–${r.wake}${typeof r.sleep_h === "number" ? ` · ${sleepText(r)}` : ""}`;
    const spans = plot.filter(r => typeof r.bed_h === "number" && typeof r.wake_h === "number");
    parts.push(h("section.hl-sec", subHead("Asleep to awake", plot === rows ? "by the morning" : "weekly averages"), dayPlot(plot, {
      label: `Sleep each night, from falling asleep to waking, over ${plural(rows.length, "day")}`,
      height: 150, down: true, scale: { domain: [lo, hi], ticks }, tickFmt: clk,
      idle: `${plural(nights.length, "night")} measured · tap a ${plot === rows ? "night" : "week"}`,
      read: r => (typeof r.bed_h === "number" ? tell(r) : `${when(r)}: no sleep times`),
      marks: g => spans.map(r => {
        const i = plot.indexOf(r), y0 = g.y(r.bed_h), y1 = g.y(r.wake_h);
        return svg("rect", { class: "hl-col hl-sleep", x: g.x(i) - g.bw / 2, y: y0, width: g.bw, height: Math.max(1, y1 - y0), rx: Math.min(4, g.bw / 2) }, tipOf(tell(r)));
      }),
    })));
  }
  if (has(rows, "sleep_h")) {
    const staged = has(rows, "sleep_deep_h") || has(rows, "sleep_rem_h");
    const withRest = plot.map(r => {
      if (typeof r.sleep_h !== "number") return r;
      const dr = (r.sleep_deep_h || 0) + (r.sleep_rem_h || 0);
      return { ...r, _dr: staged ? Math.min(dr, r.sleep_h) : 0, _rest: staged ? Math.max(0, r.sleep_h - dr) : r.sleep_h };
    });
    const max = Math.max(...rows.map(r => r.sleep_h || 0));
    const scale = niceScale(0, max, 3);
    parts.push(h("section.hl-sec", subHead("Hours asleep"), dayPlot(withRest, {
      label: `Hours asleep each night${staged ? ", deep and REM sleep shown as the lower part" : ""}`,
      scale, tickFmt: t => String(t),
      idle: `${staged ? "Deep + REM at the base · tap" : "Tap"} a ${plot === rows ? "night" : "week"}`,
      read: r => `${when(r)}: ${sleepText(r) || "no sleep measured"}`,
      marks: g => stackMarks(withRest, [{ key: "_dr", cls: "hl-sleep" }, { key: "_rest", cls: staged ? "hl-sleep-soft" : "hl-sleep" }], g,
        r => `${when(r)}: ${sleepText(r)}`),
    }), staged ? legend([["hl-sleep", "Deep + REM"], ["hl-sleep-soft", "Core and other sleep"]]) : null));
  }
  const bed = avgOf(rows, "bed_h"), wake = avgOf(rows, "wake_h"), hrs = avgOf(rows, "sleep_h");
  parts.push(statRow([["Avg asleep", hrs == null ? null : num(hrs), "h"], ["Avg fell asleep", bed == null ? null : clk(bed)], ["Avg woke", wake == null ? null : clk(wake)]]));
  fill(body, parts);
}

// ---- heart

function heartCard(body, rows, plot, base) {
  const specs = [["resting_hr", "Resting heart rate", "bpm"], ["hrv", "HRV", "ms"]].filter(([k]) => has(rows, k));
  if (!specs.length) { fill(body, empty(null, "No resting heart rate or HRV in this range. The Apple Watch sends them through Health Auto Export.")); return; }
  fill(body, specs.map(([key, name, unit]) => {
    const vals = plot.map(r => r[key]).filter(x => typeof x === "number");
    const usual = base[key] && base[key].baseline;
    const lo = Math.min(...vals, usual ?? Infinity), hi = Math.max(...vals, usual ?? -Infinity);
    const padV = Math.max(1, (hi - lo) * 0.15);
    const scale = niceScale(Math.max(0, lo - padV), hi + padV, 3);
    const fmtV = v => `${Math.round(v)} ${unit}`;
    const avg = avgOf(rows, key);
    return h("section.hl-sec", subHead(`${name} · ${unit}`, avg == null ? null : `avg ${Math.round(avg)}`), dayPlot(plot, {
      label: `${name} per day in ${unit}${usual != null ? `, against your usual of ${Math.round(usual)}` : ""}`,
      scale, idle: `${usual != null ? `Dashed: your usual, ${fmtV(usual)} · tap` : "Tap"} a ${plot === rows ? "day" : "week"}`,
      read: r => `${when(r)}: ${typeof r[key] === "number" ? fmtV(r[key]) : "not measured"}${usual != null ? ` · usual ${Math.round(usual)}` : ""}`,
      marks: g => { const [line, text] = refMarks(g, usual); return [...line, ...lineMarks(plot, key, g, "", fmtV), ...text]; },
    }));
  }), h("p.cal-key", h("span.hl-refkey", { "aria-hidden": "true" }), " Your usual: the average of the 28 days before the last 7."));
}

// ---- activity

function activityCard(body, rows, plot, workouts) {
  const parts = [];
  const bars = (key, name, fmtV, idle) => {
    const scale = niceScale(0, Math.max(...plot.map(r => r[key] || 0)), 3);
    const avg = avgOf(rows, key);
    return h("section.hl-sec", subHead(name, avg == null ? null : `avg ${fmtV(avg)}`), dayPlot(plot, {
      label: `${name} per day`, scale, idle,
      read: r => `${when(r)}: ${typeof r[key] === "number" ? fmtV(r[key]) : "not measured"}`,
      marks: g => columnMarks(plot, key, g, "hl-bar", fmtV),
    }));
  };
  const tap = `tap a ${plot === rows ? "day" : "week"}`;
  if (has(rows, "steps")) parts.push(bars("steps", "Steps", thou, `T${tap.slice(1)}`));
  if (has(rows, "exercise_min")) parts.push(bars("exercise_min", "Exercise minutes", v => `${Math.round(v)} min`, `Apple's exercise ring minutes · ${tap}`));
  if (workouts.length) {
    parts.push(h("section.hl-sec", subHead("Workouts by kind", `${plural(workouts.reduce((a, w) => a + (w.sessions || 0), 0), "session")}`),
      ranked(workouts.slice(0, 10).map(w => ({
        name: words(w.kind), value: w.minutes || 0,
        note: `${w.sessions} × · ${dur(w.minutes || 0)}`,
        title: `${words(w.kind)}: ${plural(w.sessions, "session")}, ${dur(w.minutes || 0)}${w.kcal ? `, ${thou(w.kcal)} kcal` : ""}`,
      })), "Workouts by kind, by time")));
  }
  fill(body, parts.length ? parts : empty(null, "No steps, exercise or workouts in this range. The Apple Watch sends them through Health Auto Export."));
}

// ---- screen time

function screenCard(body, rows, plot, screen) {
  const parts = [];
  const split = has(rows, "screen_mac_min") || has(rows, "screen_iphone_min");
  if (has(rows, "screen_min")) {
    const max = Math.max(...plot.map(r => (split ? (r.screen_mac_min || 0) + (r.screen_iphone_min || 0) : r.screen_min || 0)));
    const st = niceScale(0, max / 60, 3);
    const scale = { domain: st.domain.map(x => x * 60), ticks: st.ticks.map(x => x * 60) };
    const tell = r => {
      const bits = [typeof r.screen_mac_min === "number" ? `Mac ${dur(r.screen_mac_min)}` : "", typeof r.screen_iphone_min === "number" ? `iPhone ${dur(r.screen_iphone_min)}` : ""].filter(Boolean);
      return `${when(r)}: ${typeof r.screen_min === "number" ? `${dur(r.screen_min)}${bits.length ? ` (${bits.join(", ")})` : ""}` : "not measured"}`;
    };
    const avg = avgOf(rows, "screen_min");
    parts.push(h("section.hl-sec", subHead("Per day · hours", avg == null ? null : `avg ${dur(avg)}`), dayPlot(plot, {
      label: "Screen time per day, Mac and iPhone stacked", scale, tickFmt: t => `${+(t / 60).toFixed(1)}`,
      idle: `Tap a ${plot === rows ? "day" : "week"}`, read: tell,
      marks: g => split
        ? stackMarks(plot, [{ key: "screen_mac_min", cls: "hl-mac" }, { key: "screen_iphone_min", cls: "hl-iphone" }], g, tell)
        : columnMarks(plot, "screen_min", g, "hl-mac", dur),
    }), split ? legend([["hl-mac", "Mac"], ["hl-iphone", "iPhone"]]) : null));
  }
  for (const [dev, name] of [["mac", "Mac"], ["iphone", "iPhone"]]) {
    const s = screen[dev];
    if (!s || !(s.top || []).length) continue;
    const days = Math.max(1, s.days || 1);
    parts.push(h("section.hl-sec", subHead(`${name}: top apps and sites`, `${dur(s.per_day || 0)} a day`),
      ranked(s.top.slice(0, 8).map(a => ({
        name: a.app, value: a.minutes || 0, note: `${dur((a.minutes || 0) / days)}/day`,
        title: `${a.app}: ${dur(a.minutes || 0)} over ${plural(days, "day")}, ${dur((a.minutes || 0) / days)} a day`,
      })), `${name} apps and sites by time`)));
  }
  fill(body, parts.length ? parts : empty(null, "No screen time in this range. It comes from the Mac forwarder (tools/screentime) and the iPhone Screen Time shortcut."));
}

// ---- how things move together

function togetherCard(body, corr, label) {
  const lower = s => (s.length > 1 && s[1] === s[1].toLowerCase() ? s[0].toLowerCase() + s.slice(1) : s);
  const pair = c => `${label(c.x)} and ${lower(label(c.y))}${c.next_day ? " the next day" : ""}`;
  const clear = corr.filter(c => Math.abs(c.r) >= 0.2), none = corr.filter(c => Math.abs(c.r) < 0.2);
  fill(body,
    clear.length ? h("ul.list", clear.map(c => li(pair(c), null,
      sub(`${c.word}, r ${String(c.r).replace("-", MINUS)} over ${plural(c.n, "day")}`)))) : null,
    none.length ? h("p.muted.hl-none", `${clear.length ? "No clear link for the rest" : "No clear link yet"}: ${none.map(c => lower(pair(c))).join("; ")}.`) : null,
    corr.length ? null : empty(null, "Not enough days yet: a pair needs 10 days with both numbers."),
    h("p.cal-key", "A glance, not a finding: two things moving together isn't one causing the other."));
}

// ---- the table view: every number the charts draw

function numbersCard(body, rows) {
  const cols = [
    ["Sleep", r => (typeof r.sleep_h === "number" ? `${num(r.sleep_h)} h` : "")],
    ["Asleep–awake", r => (r.bed ? `${r.bed}–${r.wake}` : "")],
    ["Rest HR", r => (typeof r.resting_hr === "number" ? String(Math.round(r.resting_hr)) : "")],
    ["HRV", r => (typeof r.hrv === "number" ? String(Math.round(r.hrv)) : "")],
    ["Steps", r => (typeof r.steps === "number" ? thou(r.steps) : "")],
    ["Exercise", r => (typeof r.exercise_min === "number" ? `${Math.round(r.exercise_min)} min` : "")],
    ["Workouts", r => (r.workouts ? `${r.workouts} · ${dur(r.workout_min || 0)}` : "")],
    ["Mac", r => (typeof r.screen_mac_min === "number" ? dur(r.screen_mac_min) : "")],
    ["iPhone", r => (typeof r.screen_iphone_min === "number" ? dur(r.screen_iphone_min) : "")],
  ];
  const det = h("details.hl-table");
  det.append(h("summary", "Show every day's numbers"));
  det.addEventListener("toggle", () => {
    if (!det.open || det.querySelector("table")) return;
    const shown = rows.filter(r => Object.keys(r).length > 1).reverse();
    const used = cols.filter(([, f]) => shown.some(r => f(r)));
    det.append(h("div.hl-table-wrap", h("table",
      h("thead", h("tr", h("th", { scope: "col" }, "Day"), used.map(([t]) => h("th", { scope: "col" }, t)))),
      h("tbody", shown.map(r => h("tr", h("th", { scope: "row" }, dayLabel(r.date)), used.map(([, f]) => h("td", f(r)))))))));
  });
  fill(body, det);
}

// ================================================================ router & shell

const VIEWS = { home: initHome, log: initLog, chat: initChat, trips: initTrips, health: initHealth, you: initYou };
const TITLES = { home: "Home", log: "Log", chat: "Assistant", trips: "Trips", health: "Health", you: "You" };
const ON_SHOW = {
  home: () => { if (S.homeStale) { S.homeStale = false; loadHome(true); } },
  chat: () => scrollChat(false),
  health: () => { if (HL.data) loadHealth(true); },
};
const inited = new Set();
// Views scroll inside <main>, never the document (see app.css: the shell).
const scroller = document.getElementById("main");
const scrolls = {};
let current = null;

function route() {
  const name = (/^#\/([a-z]+)/.exec(location.hash) || [])[1];
  const tab = name in VIEWS ? name : "home";
  if (!name) history.replaceState(null, "", "#/home");
  if (current === tab) return;
  if (current) scrolls[current] = scroller.scrollTop;
  document.querySelectorAll(".view").forEach(v => { v.hidden = v.dataset.view !== tab; });
  // Trips has no tab of its own: it sits under You, behind the You | Trips switch.
  const tabOf = { trips: "you" };
  document.querySelectorAll(".tab").forEach(a => {
    if (a.dataset.tab === (tabOf[tab] || tab)) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
  document.querySelectorAll(".subnav a").forEach(a => {
    if (a.dataset.sub === tab) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
  document.title = `${TITLES[tab]} · daylog`;
  current = tab;
  const first = !inited.has(tab);
  if (first) { inited.add(tab); VIEWS[tab](); } else if (ON_SHOW[tab]) ON_SHOW[tab]();
  if (tab !== "chat") scroller.scrollTop = scrolls[tab] || 0;
  updateBar();
}

function updateBar() {
  const bar = document.querySelector(".view:not([hidden]) .bar");
  if (bar) bar.classList.toggle("scrolled", scroller.scrollTop > 4);
}

document.addEventListener("click", e => {
  const el = e.target.closest("[data-action]");
  if (!el) return;
  const a = el.dataset.action;
  if (a === "sheet-close") sheet.close();
  else if (a === "refresh-home") loadHome(true);
  else if (a === "chat-reset") resetChat();
});

// On phones, the tab bar gives way to the keyboard while typing.
const coarse = matchMedia("(pointer: coarse)");
document.addEventListener("focusin", e => {
  if (coarse.matches && e.target.matches("textarea, input:not([type=checkbox]):not([type=radio])")) document.body.classList.add("kb");
});
document.addEventListener("focusout", () => {
  setTimeout(() => {
    if (document.activeElement && document.activeElement.matches("textarea, input")) return;
    document.body.classList.remove("kb");
    // iOS can leave the page nudged up after the keyboard closes; put it back
    // so the fixed shell (and the tab bar) sits flush with the screen again.
    if (window.scrollY || document.documentElement.scrollTop) window.scrollTo(0, 0);
  }, 80);
});

scroller.addEventListener("scroll", updateBar, { passive: true });
window.addEventListener("hashchange", route);

async function start() {
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
  try {
    const me = await api("/api/me");
    S.today = me.today || null;
    S.tz = me.tz || null;
  } catch (e) {
    if (e.status === 401) return; // sign-in screen is showing
    // Carry on; each card shows its own error.
  }
  route();
  if (current !== "home") refreshOpenCards();
}
start();
