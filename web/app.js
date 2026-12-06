"use strict";
const $ = (s) => document.querySelector(s);
const tokenFromUrl = new URLSearchParams(location.hash.slice(1)).get("token");
const framed = window.top !== window;
// Panes of the public demo share one origin and one tab: keep their tokens apart.
if (tokenFromUrl && !framed) { sessionStorage.setItem("token", tokenFromUrl); history.replaceState(null, "", location.pathname); }
const token = framed ? tokenFromUrl : sessionStorage.getItem("token");

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => "&#" + c.charCodeAt(0) + ";");
const nb = (s) => s.replace(/ /g, " ");
const rub = (k) => nb((k / 100).toLocaleString("ru") + " ₽");
const TZ = "Europe/Moscow";
const hm = (s) => new Date(s).toLocaleTimeString("ru", { timeZone: TZ, hour: "2-digit", minute: "2-digit" });
const day = (s) => new Date(s).toLocaleDateString("ru", { timeZone: TZ, day: "numeric", month: "long" });
const span = (x) => `${hm(x.start)}–${hm(x.end)}`;
const REPLAY = "[сценарный разбор";
const NAMES = { alex: "Алекс", anna: "Анна", next: "Следующий клиент", original: "Исходный клиент", admin: "Администратор" };
const name = (c) => NAMES[c] || c;
const BOOKING = { confirmed: ["Подтверждено", "ok"], held: ["Резерв до оплаты", "warn"], canceled: ["Отменено", "bad"] };
const CHECKOUT = { pending: ["Ждём оплату", "warn"], paid: ["Оплачено", "ok"], expired: ["Срок истёк", "bad"], canceled: ["Отменён", "bad"], unknown: ["Нужна сверка", "warn"] };
const REFUND = { requested: ["Ждёт одобрения", "warn"], pending: ["В обработке", "warn"], succeeded: ["Возвращено", "ok"], canceled: ["Отменён", "bad"], unknown: ["Нужна сверка", "warn"], manual: ["Проверить вручную", "bad"] };
const pill = (map, k) => { const [t, c] = map[k] || [k, ""]; return `<span class="pill ${c}">${esc(t)}</span>`; };
const btn = (label, path, extra = {}, cls = "") =>
  `<button class="${cls}" data-path="${esc(path)}"${extra.status ? ` data-status="${esc(extra.status)}"` : ""}>${esc(label)}</button>`;

async function api(path, body) {
  const r = await fetch("/api/v1/" + path, {
    method: body ? "POST" : "GET",
    headers: { Authorization: "Bearer " + token, "Content-Type": "application/json", "Idempotency-Key": crypto.randomUUID() },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Ошибка " + r.status);
  return data;
}

const last = {};
function put(sel, html) { if (last[sel] !== html) { $(sel).innerHTML = html; last[sel] = html; } }

function modes(s) {
  const llm = s.llm || {};
  const agent = s.agent === "fixture" ? ["sim", "Агент: сценарные реплики ядра"]
    : llm.live ? ["live", "ИИ-агент: языковая модель разбирает сообщения"]
    : ["sim", "Агент: сценарный разбор, не LLM"];
  const items = [
    s.gateway === "fixture" ? ["sim", "Оплата: симулятор, денег нет"] : ["live", "Оплата: тестовый магазин ЮKassa, MCP"],
    agent,
  ];
  put("#modes", items.map(([c, t]) => `<li class="${c}">${esc(t)}</li>`).join(""));
}

const KIND = { cancel: "Отмена", agent: "Агент", offer: "Предложение", hold: "Согласие", mcp: "Оплата", receipt: "Чек", refund: "Возврат" };
const clock = (s) => new Date(s).toLocaleTimeString("ru", { timeZone: TZ, hour: "2-digit", minute: "2-digit", second: "2-digit" });

function journal(s) {
  const rows = (s.events || []).slice(-14).reverse();
  return rows.length ? `<ol class="journal">${rows.map((e) => `<li class="ev ${esc(e.kind)}"><time>${esc(clock(e.at))}</time>
    <span class="tag">${esc(KIND[e.kind] || e.kind)}</span><span class="who-ev">${esc(e.customer_id ? name(e.customer_id) : "Студия")}</span>
    <p>${esc(e.text)}</p></li>`).join("")}</ol>` : `<p class="empty">Здесь появятся решения агента и ответы платёжного сервиса.</p>`;
}

function hoursStrip(s) {
  const old = s.bookings.find((x) => x.id === "old");
  if (!old) return "";
  const cells = [];
  for (let t = Date.parse(old.start); t < Date.parse(old.end); t += 3600e3) {
    const a = new Date(t).toISOString().replace(".000", ""), z = new Date(t + 3600e3).toISOString().replace(".000", "");
    const b = s.bookings.find((x) => x.source_id && x.status !== "canceled" && x.start <= a && x.end >= z);
    const o = !b && s.offers.find((x) => x.status === "open" && x.start <= a && x.end >= z);
    let cls = "busy", label = "Исходная бронь";
    if (old.status === "canceled") {
      if (b) { cls = b.status === "confirmed" ? "paid" : "held"; label = name(b.customer_id) + (b.status !== "confirmed" ? ", ждём оплату" : b.received < b.total ? ", предоплата получена" : ", оплачено"); }
      else if (o) { cls = "offered"; label = "Предложено: " + name(o.customer_id); }
      else { cls = "free"; label = "Свободно"; }
    }
    cells.push(`<li class="hour ${cls}"><b>${esc(hm(a))}–${esc(hm(z))}</b><span>${esc(label)}</span></li>`);
  }
  return `<ol class="strip" aria-label="Часы отменённой брони">${cells.join("")}</ol>`;
}

function rules(s) {
  return `Тариф ${rub(s.hourly)} в час, предоплата ${s.deposit_percent}%, время Москва, филиал ${esc(s.branch_id)}. Цену, права и статус оплаты задаёт сервер, текст сообщения их не меняет.`;
}

const RECEIPT = { succeeded: "чек отправлен", pending: "чек в обработке", canceled: "чек не доставлен, оплата засчитана", failed: "чек не доставлен, оплата засчитана" };
function checkoutLine(s, x) {
  const src = s.gateway === "fixture" ? "Симулятор" : "ЮKassa";
  const parts = [x.ref ? `${src}: счёт ${esc(x.ref)}` : `${src}: счёт ещё не создан`];
  parts.push(x.payment_id ? "платёж " + esc(x.payment_id.length > 16 ? x.payment_id.slice(0, 11) + "…" + x.payment_id.slice(-4) : x.payment_id) : "платёж ожидается");
  if (x.status === "paid" && RECEIPT[x.receipt_status]) parts.push(RECEIPT[x.receipt_status]);
  if (x.checked_at) parts.push("сверено в " + esc(clock(x.checked_at)));
  return parts.join(", ");
}
const review = (x) => x.review_required ? `<small class="warn-text">Ответ ЮKassa не получен. Счёт повторно не создаём, часы удерживаются до сверки.</small>` : "";

const understood = (m) => m.understood ? `<span class="ai">${esc(m.source === "ИИ-агент" ? "ИИ понял" : "Разбор")}: ${esc(m.understood)}</span>` : "";

function renderGuest(s) {
  $("#admin").hidden = true; $("#guest").hidden = false;
  put("#rules-g", rules(s));
  const open = s.offers.filter((o) => o.status === "open");
  const thread = s.messages.flatMap((m) => [
    `<div class="bubble me">${esc(m.text)}</div>`,
    `<div class="bubble"><small>Flow</small>${esc(m.reply)}${understood(m)}</div>`,
  ]);
  put("#thread", thread.length ? thread.join("") : `<p class="empty">Напишите, что нужно. Агент ответит и предложит часы, когда они освободятся.</p>`);
  put("#offers", open.map((o) => `<div class="card"><div class="body"><strong>${esc(day(o.start))}, ${esc(span(o))}</strong>
      <small>${esc(o.reason)}</small></div>
      <div><div class="sum">${rub(o.total)}</div><small>Сейчас платите ${rub(o.due)}</small></div>
      <div class="actions">${btn("Принять предложение", `offers/${o.id}/accept`, {}, "primary")}</div></div>`).join(""));
  put("#pay", s.checkouts.map((x) => {
    const active = x.status === "pending" || x.status === "unknown";
    let a = btn("Сверить статус", `checkouts/${x.id}/refresh`);
    if (active && s.gateway === "fixture") a += btn("Оплатить в симуляторе", `checkouts/${x.id}/simulate`, { status: "paid" }, "primary") + btn("Истечение", `checkouts/${x.id}/simulate`, { status: "expired" }) + btn("Отказ", `checkouts/${x.id}/simulate`, { status: "canceled" });
    if (active && x.url && /^https:\/\//.test(x.url)) a += `<a class="btn primary" target="_blank" rel="noreferrer" href="${esc(x.url)}">Открыть тестовую оплату</a>`;
    const unavailable = active && s.gateway !== "fixture" && !x.url ? `<small>Ссылка оплаты пока недоступна. Статус обновится сам.</small>` : "";
    const b = s.bookings.find((y) => y.id === x.booking_id);
    const what = b ? `${esc(span(b))}, стоимость ${rub(b.total)}` + (b.total > x.amount ? `, остаток ${rub(b.total - x.amount)} в студии` : "") : "";
    return `<div class="card"><div class="body"><strong>Счёт ${rub(x.amount)}</strong> ${pill(CHECKOUT, x.status)}<small>${what}</small>
      <small>${x.status === "paid" ? "Оплата подтверждена ЮKassa, бронь закреплена" : x.status === "pending" ? "Часы удержаны за вами до оплаты. Статус обновится сам" : x.status === "unknown" ? "Проверяем статус, часы удержаны" : "Бронь снята, оплаты не было"}</small>${unavailable}</div><div class="actions">${a}</div></div>`;
  }).join(""));
  const q = $("#quick");
  if (!q.dataset.ready) {
    const base = s.customer_id === "alex" ? "Если после нас будет свободно, продлите ещё на час" : "В день съёмки нужен белый фон с 17:00 на два часа до 4 000 ₽";
    const items = [["Подставить пример", base]];
    if (s.customer_id !== "alex") items.push(["Бюджет 3 000 ₽", "Теперь до 3 000 ₽"], ["Согласна до 4 000 ₽", "Согласна до 4 000 ₽"]);
    q.innerHTML = items.map(([l, t]) => `<button type="button" data-fill="${esc(t)}">${esc(l)}</button>`).join("");
    q.dataset.ready = "1";
    $("#text").placeholder = s.customer_id === "alex"
      ? "Своими словами, например: «Можно задержаться у вас ещё на часик?»"
      : "Своими словами, например: «Нужен белый фон после пяти часа на два, не дороже четырёх тысяч»";
  }
}

function renderAdmin(s, r) {
  $("#guest").hidden = true; $("#admin").hidden = false;
  put("#rules", rules(s));
  put("#stats", [["Занято заново из 3 ч", r.hours + " ч", ""], ["Стоимость новых броней", rub(r.total), ""], ["Поступило", rub(r.received), "in"], ["Остаток к доплате", rub(r.balance), "debt"]]
    .map(([k, v, c]) => `<div class="stat ${c}"><b>${esc(v)}</b><span>${esc(k)}</span></div>`).join(""));
  const dur = (sec) => sec >= 60 ? `${Math.floor(sec / 60)} мин ${sec % 60} с` : `${sec} с`;
  const speed = r.rows.length ? ` От отмены до подтверждённой оплаты: ${r.rows.map((y) => `${esc(name(y.customer_id))} ${dur(y.seconds_to_paid)}`).join(", ")}.` : "";
  put("#refunded", `Возврат исходной предоплаты считается отдельно от новых поступлений: возвращено ${rub(r.refunded)}.${speed}`);
  put("#strip", hoursStrip(s));
  put("#journal", journal(s));
  const freed = s.bookings.some((x) => x.id === "old" && x.status === "canceled");
  put("#schedule", s.bookings.map((x) => {
    const cancel = x.id === "old" && x.status === "confirmed" ? btn("Отменить бронь", "bookings/old/cancel", {}, "primary") : "";
    const row = r.rows.find((y) => y.id === x.id);
    const debt = row && row.balance ? `Остаток ${rub(row.balance)}` : "";
    return `<div class="card"><div class="body"><strong>${esc(day(x.start))}, ${esc(span(x))}</strong> ${pill(BOOKING, x.status)}
      <small>${esc(name(x.customer_id))}, ${rub(x.total)}, получено ${rub(x.received)} ${esc(debt)}${x.source_id ? ", из отменённой брони 16:00–19:00" : ""}</small></div><div class="actions">${cancel}</div></div>`;
  }).join("") + (freed ? `<p class="empty">Освободилось ${esc(span(s.bookings.find((x) => x.id === "old")))}. Агент сопоставил заявки с календарём, решения в журнале выше.</p>` : ""));
  put("#refunds", s.refunds.length ? s.refunds.map((x) => `<div class="card"><div class="body"><strong>Возврат ${rub(x.amount)}</strong> ${pill(REFUND, x.status)}
      <small>Исходная бронь, считается отдельно от новых поступлений</small></div>
      <div class="actions">${x.status === "requested" ? btn("Одобрить возврат", `refunds/${x.id}/approve`, {}, "primary") : ""}</div></div>`).join("")
    : `<p class="empty">После отмены оплаченной брони здесь появится запрос на возврат. Возвращено: ${rub(r.refunded)}.</p>`);
  const deals = [...s.offers.map((o) => `<div class="card"><div class="body"><strong>${esc(name(o.customer_id))}: ${esc(span(o))}, ${rub(o.total)}</strong>
      <small>${esc(o.reason)}</small></div><div>${o.status === "open" ? '<span class="pill warn">Предложено</span>' : o.status === "accepted" ? '<span class="pill ok">Принято</span>' : '<span class="pill">Закрыто</span>'}</div></div>`),
    ...s.checkouts.map((x) => `<div class="card"><div class="body"><strong>Счёт ${esc(name(x.customer_id))}, ${rub(x.amount)}</strong> ${pill(CHECKOUT, x.status)}
      <small>${checkoutLine(s, x)}</small>${review(x)}</div>
      <div class="actions">${btn("Сверить статус", `checkouts/${x.id}/refresh`)}</div></div>`)];
  put("#deals", deals.length ? deals.join("") : `<p class="empty">Предложений пока нет. Они появятся после отмены брони.</p>`);
  const by = {};
  for (const m of s.messages) (by[m.customer_id] ||= []).push(m);
  put("#chats", Object.keys(by).length ? Object.entries(by).map(([c, ms]) => `<div class="chat"><h3>${esc(name(c))}</h3>${ms.map((m) => `<div class="bubble me">${esc(m.text)}</div><div class="bubble"><small>Flow</small>${esc(m.reply)}${understood(m)}</div>`).join("")}</div>`).join("")
    : `<p class="empty">Клиенты ещё не писали.</p>`);
}

async function render() {
  const s = await api("state");
  $("#gate").hidden = true;
  put("#who", `${esc(s.branch_id)}, ${esc(s.role === "admin" ? "администратор" : name(s.customer_id))}`);
  modes(s);
  if (s.role === "admin") renderAdmin(s, await api("report")); else renderGuest(s);
}

let busy = false;
const fail = (e) => { $("#error").textContent = e.message; };
async function act(button, path, body) {
  if (busy) return; busy = true; button.disabled = true; $("#error").textContent = "";
  try { await api(path, body); if (path === "messages") $("#text").value = ""; await render(); }
  catch (e) { fail(e); } finally { busy = false; button.disabled = false; }
}

document.addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.fill) { $("#text").value = b.dataset.fill; $("#text").focus(); }
  else if (b.dataset.path) act(b, b.dataset.path, b.dataset.status ? { status: b.dataset.status } : {});
});
$("#form").addEventListener("submit", (e) => { e.preventDefault(); act($("#form .primary"), "messages", { text: $("#text").value }); });

if (!token) {
  $("#gate").hidden = false;
  fetch("/api/v1/public").then((r) => r.json()).then((p) => { if (p.public) location.replace("/demo"); }).catch(() => {});
}
else {
  render().catch((e) => { fail(e); if (/ссылк/i.test(e.message)) $("#gate").hidden = false; });
  setInterval(() => { if (!busy) render().catch(fail); }, 2000);
}
