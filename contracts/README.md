# v1
Python 3.11+. Синхронные фабрики без аргументов
`from flow.payments import make_gateway`, `from flow.agent import make_agent`.
Конфигурация из окружения. Зависимости каждого модуля в собственном
flow/{payments,agent}/requirements.txt. Статика web/index.html от /,
ресурсы /web/… . Core содержит независимые заглушки.
Контекст задаёт филиал для всех вложенных DTO. Списки платежей и возвратов
полные по ID или исключение. Повтор create с тем же operation_id допускает
только восстановление из устойчивого журнала, при неопределённости исключение.
paid означает проверенный успешный платёж. capabilities содержит create_refund
при поддержке. features=["white"], room_id="white". openings при interpret
включает окно исходной записи до отмены, при propose только свободные интервалы.
Ядро обходит очередь и проверяет предложения. Время YYYY-MM-DDTHH:MM:SSZ.

HTTP /api/v1, JSON, Authorization Bearer из фрагмента #token=… ссылки роли
(сохранить в sessionStorage, убрать фрагмент). Роль и филиал определяет сервер.
POST отправляет JSON и Idempotency-Key (уникальный UUID на действие, при
повторе тот же). Примеры ниже независимы, ID условные. Ошибки detail, 401/403/404/409/422.
GET state доступен обеим ролям, гость видит свои записи. report только admin.
Опрос state каждые 2 с. checkout.id локальный, url может быть null.
В fixture POST /checkouts/c/simulate {"status":"paid"} также допускает
expired,canceled,unknown,pending. Ответ {"status":"paid"}. Филиалы studio, second.

```text
GET /state (guest)
{"branch_id":"studio","role":"guest","customer_id":"alex","timezone":"Europe/Moscow","hourly":200000,"deposit_percent":50,"gateway":"fixture","agent":"fixture","messages":[],"bookings":[],"offers":[],"checkouts":[],"refunds":[]}
POST /messages (guest) {"text":"Когда свободно?"}
{"reply":"Уточните время"}
POST /bookings/old/cancel (admin) {}
{"status":"canceled"}
POST /offers/o/accept (guest) {}
{"checkout_id":"c"}
POST /checkouts/c/refresh (владелец или admin) {}
{"status":"paid"}
POST /refunds/r/approve (admin) {}
{"status":"succeeded"}
GET /report (admin)
{"hours":0,"released_hours":0,"total":0,"received":0,"balance":0,"refunded":0,"rows":[],"refunds":[]}
```

Элементы state (у каждого также branch_id, customer_id)

```json
{
 "messages":{"id":"m","text":"…","reply":"…"},
 "bookings":{"id":"old","start":"…","end":"…","status":"confirmed","total":600000,"received":300000,"source_id":null,"payment_id":"old-payment"},
 "offers":{"id":"o","start":"…","end":"…","total":200000,"due":200000,"reason":"…","status":"open","source_id":"old"},
 "checkouts":{"id":"c","booking_id":"b","offer_id":"o","amount":200000,"status":"pending","url":null,"payment_id":null,"receipt_status":"unknown","expires_at":"…"},
 "refunds":{"id":"r","booking_id":"old","amount":300000,"status":"requested"}
}
```
report.rows = подтверждённые новые bookings плюс balance, seconds_to_paid.
refunds как в state. Брони held/confirmed/canceled, предложения open/accepted/closed.

Если ответ создания потерян до записи внешнего ID, ядро в MCP-режиме
вызывает только необязательные асинхронные recover_checkout(ctx, operation_id)
или recover_refund(ctx, operation_id). Они возвращают соответствующий DTO
по журналу без повторной отправки. Без такой возможности нужна ручная сверка.
