"use strict";
const $ = (s) => document.querySelector(s);
const tokenFromUrl = new URLSearchParams(location.hash.slice(1)).get("token");
if (tokenFromUrl) { sessionStorage.setItem("token", tokenFromUrl); history.replaceState(null, "", location.pathname); }
const token = sessionStorage.getItem("token");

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
  const replay = s.messages.some((m) => m.reply.includes(REPLAY)) || s.offers.some((o) => o.reason.includes(REPLAY));
  const live = s.agent === "module" && !replay && (s.messages.length || s.offers.length);
  const items = [
    s.gateway === "fixture" ? ["sim", "Оплата: симулятор, денег нет"] : ["live", "Оплата: тестовый магазин ЮKassa"],
    s.agent === "fixture" ? ["sim", "Агент: сценарные реплики"] : replay ? ["sim", "Агент: воспроизведение сценария, не LLM"] : live ? ["live", "Агент: языковая модель"] : ["", "Агент: модуль, режим виден после первого ответа"],
    ["", "Записи: " + (s.gateway === "fixture" ? "учебные" : "тестовые")],
  ];
  put("#modes", items.map(([c, t]) => `<li class="${c}">${esc(t)}</li>`).join(""));
}

function rules(s) {
  return `Тариф ${rub(s.hourly)} в час, предоплата ${s.deposit_percent}%, время Москва, филиал ${esc(s.branch_id)}. Цену, права и статус оплаты задаёт сервер, текст сообщения их не меняет.`;
}

function renderGuest(s) {
  $("#admin").hidden = true; $("#guest").hidden = false;
  put("#rules-g", rules(s));
  const open = s.offers.filter((o) => o.status === "open");
  const thread = s.messages.flatMap((m) => [
    `<div class="bubble me">${esc(m.text)}</div>`,
    `<div class="bubble"><small>Flow</small>${esc(m.reply)}</div>`,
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
    return `<div class="card"><div class="body"><strong>Счёт ${rub(x.amount)}</strong> ${pill(CHECKOUT, x.status)}
      <small>Платёж ${esc(x.payment_id ? x.payment_id.slice(0, 10) : "ожидается")}</small>${unavailable}</div><div class="actions">${a}</div></div>`;
  }).join(""));
  const q = $("#quick");
  if (!q.dataset.ready) {
    const base = s.customer_id === "alex" ? "Если после нас будет свободно, продлите ещё на час" : "В день съёмки нужен белый фон с 17:00 на два часа до 4 000 ₽";
    const items = [["Пример запроса", base]];
    if (s.customer_id !== "alex") items.push(["Бюджет 3 000 ₽", "Теперь до 3 000 ₽"], ["Согласна до 4 000 ₽", "Согласна до 4 000 ₽"]);
    q.innerHTML = items.map(([l, t]) => `<button type="button" data-fill="${esc(t)}">${esc(l)}</button>`).join("");
    q.dataset.ready = "1";
    if (!$("#text").value) $("#text").value = base;
  }
}

function renderAdmin(s, r) {
  $("#guest").hidden = true; $("#admin").hidden = false;
  put("#rules", rules(s));
  put("#stats", [["Занято заново", r.hours + " ч", ""], ["Стоимость", rub(r.total), ""], ["Поступило", rub(r.received), ""], ["Остаток к оплате", rub(r.balance), "debt"]]
    .map(([k, v, c]) => `<div class="stat ${c}"><b>${esc(v)}</b><span>${esc(k)}</span></div>`).join(""));
  const freed = s.bookings.some((x) => x.id === "old" && x.status === "canceled");
  put("#schedule", s.bookings.map((x) => {
    const cancel = x.id === "old" && x.status === "confirmed" ? btn("Отменить бронь", "bookings/old/cancel", {}, "primary") : "";
    const row = r.rows.find((y) => y.id === x.id);
    const debt = row && row.balance ? `Остаток ${rub(row.balance)}` : "";
    return `<div class="card"><div class="body"><strong>${esc(day(x.start))}, ${esc(span(x))}</strong> ${pill(BOOKING, x.status)}
      <small>${esc(name(x.customer_id))}, ${rub(x.total)}, получено ${rub(x.received)} ${esc(debt)}${x.source_id ? ", из отменённой брони 16:00–19:00" : ""}</small></div><div class="actions">${cancel}</div></div>`;
  }).join("") + (freed ? `<p class="empty">Освободилось ${esc(span(s.bookings.find((x) => x.id === "old")))}. Заявки сопоставлены с календарём ниже.</p>` : ""));
  put("#refunds", s.refunds.length ? s.refunds.map((x) => `<div class="card"><div class="body"><strong>Возврат ${rub(x.amount)}</strong> ${pill(REFUND, x.status)}
      <small>Исходная бронь, считается отдельно от новых поступлений</small></div>
      <div class="actions">${x.status === "requested" ? btn("Одобрить возврат", `refunds/${x.id}/approve`, {}, "primary") : ""}</div></div>`).join("")
    : `<p class="empty">После отмены оплаченной брони здесь появится запрос на возврат. Возвращено: ${rub(r.refunded)}.</p>`);
  const deals = [...s.offers.map((o) => `<div class="card"><div class="body"><strong>${esc(name(o.customer_id))}: ${esc(span(o))}, ${rub(o.total)}</strong>
      <small>${esc(o.reason)}</small></div><div>${o.status === "open" ? '<span class="pill warn">Предложено</span>' : o.status === "accepted" ? '<span class="pill ok">Принято</span>' : '<span class="pill">Закрыто</span>'}</div></div>`),
    ...s.checkouts.map((x) => `<div class="card"><div class="body"><strong>Счёт ${esc(name(x.customer_id))}, ${rub(x.amount)}</strong> ${pill(CHECKOUT, x.status)}
      <small>Платёж ${esc(x.payment_id ? x.payment_id.slice(0, 10) : "ожидается")}, бронь ${esc(x.booking_id.slice(0, 8))}</small></div>
      <div class="actions">${btn("Сверить статус", `checkouts/${x.id}/refresh`)}</div></div>`)];
  put("#deals", deals.length ? deals.join("") : `<p class="empty">Предложений пока нет. Они появятся после отмены брони.</p>`);
  const by = {};
  for (const m of s.messages) (by[m.customer_id] ||= []).push(m);
  put("#chats", Object.keys(by).length ? Object.entries(by).map(([c, ms]) => `<div class="chat"><h3>${esc(name(c))}</h3>${ms.map((m) => `<div class="bubble me">${esc(m.text)}</div><div class="bubble"><small>Flow</small>${esc(m.reply)}</div>`).join("")}</div>`).join("")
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

if (!token) { $("#gate").hidden = false; }
else {
  render().catch((e) => { fail(e); if (/ссылк/i.test(e.message)) $("#gate").hidden = false; });
  setInterval(() => { if (!busy) render().catch(fail); }, 2000);
}
