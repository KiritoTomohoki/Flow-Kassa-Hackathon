# Фактический каталог MCP ЮKassa магазина 1548828

Проверено 06.12.2026 напрямую на `https://mcp.yookassa.ru/hackathon` с токеном
тестового магазина. Версия протокола `2025-11-25`, клиент `mcp==1.26.0`.
Охват — инициализация, полный `tools/list`, входные и выходные схемы,
чтение трёх списков. SHA-256 обезличенного входного снимка, разобранного
docs_luna, — `ab230eaeb016275804e4ceeaacfbc39a6e2b31d045554508c39233c3a84fa2bc`.

| Инструмент | Вход, значимый для Flow | SHA-256 inputSchema |
| --- | --- | --- |
| `create_invoice` | `amount`, `cart`, `expires_at`, `receipt` | `a922d74297b59ac6fe094a620d69988c099fea416d2b4103ed77a7f6d1d985a7` |
| `get_invoice` | `id` | `3c005bbfd06d8c77f914b03f90034dd53bfe79435c549fc963f6dba54f7acbef` |
| `create_payment` | `amount`, `description`, `receipt` | `d91f46b5ef81df5b0488a820a0eb4e617e414599f12640a0d1029d8985db0ff1` |
| `get_payment` | `id` | `11dbb6a2adfcd9e85d786cfb64b7fa8f4f48265b5b0c273d8985ac458b56ab7e` |
| `get_payments` | `limit`, `cursor` | `8e796c9760d882a9c03f1f04ef1745bcdbbd1b1c29a737eb7b177b0b24afe68a` |
| `create_refund` | `payment_id`, `amount`, `description`, `receipt` | `a0a02c50b59d59ffa18e59ff3e9151da8325f5bee30f812db5590464d1e4e55a` |
| `get_refund` | `id` | `96cfb7c44871579714195ff5e1da53dcfe390e532fff9b37a7a621f1f73b5c7f` |
| `get_refunds` | `payment_id`, `limit`, `cursor` | `3214d793998b436ef37f874a3b483662147edca14e6f3e0486cdcbc83448eaf7` |
| `get_receipts` | `payment_id` или `refund_id`, `limit`, `cursor` | `ac0a56b3f6b831e9b012640354a32a201b3b04d37dd581930348ba400ca31f2c` |

- Списки используют `cursor` во входных схемах и объявляют `items` с
  необязательным `next_cursor` в выходных схемах. Запрос `{limit: 1}` к
  каждому из трёх списков вернул `{items: []}`. Реальные страницы с данными
  и следующий курсор ещё не наблюдались. Документированные ранее имена
  в адаптере сохранены как альтернативы.
- Схемы создания принимают один объект `receipt` с обязательными
  `customer`, `internet`, `items`, `tax_system_code`. В позиции нужны
  `amount`, `description`, `measure`, `payment_mode`, `payment_subject`,
  `quantity`, `vat_code`. Для `tax_system_code` указан диапазон 1–6, для
  `vat_code` 1–12. Схемы не объявляют дефолтов для этих полей и не сообщают
  настройки магазина.
- Схема ответа счёта объявляет `payment_details`. Схема ответа платежа
  объявляет `id`, `status`, `amount`, `created_at`; поля `test` и
  идентификатор магазина в ней отсутствуют. Исходный платёж для возврата
  должен быть установлен доверенным серверным контекстом. История
  магазина в этом запросе пуста.

Для полного прогона нужны налоговые коды магазина и тестовый контакт.
Проверенные чтения не меняли состояние магазина. Стенд объявил
`create_refund`, но для вызова нужен подтверждённый тестовый платёж и
серверное одобрение конкретной суммы.

Команда повторной проверки из корня с токеном в окружении:

```sh
YOOKASSA_SHOP_ID=1548828 .venv/bin/python -m flow.payments --check-reads
```
