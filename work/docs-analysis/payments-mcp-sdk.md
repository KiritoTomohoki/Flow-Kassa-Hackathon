# MCP Python SDK v1.26.0 для Flow

Проверено 06.12.2026. Сохранённая ранее выжимка хакатонного
`documentation.html` охватывает общий каталог и сценарии. SHA-256 исходника
перепроверен локально, `122eedac7d4cb7b85d89554ad31891b86a56555f77dcd8327e6e78e036fdcbdc`.
[Общая справка](../../00-Flow-MCP-справка.txt).

## SDK

Канонический источник — [тег v1.26.0](https://github.com/modelcontextprotocol/python-sdk/tree/v1.26.0).
Охват — создание клиента, транспорт, жизненный цикл сессии, схемы инструментов
и разбор ответа. Python ≥ 3.10 для SDK, Python ≥ 3.11 для Flow.
[Манифест](https://github.com/modelcontextprotocol/python-sdk/blob/v1.26.0/pyproject.toml).

- `streamable_http_client(url, *, http_client=..., terminate_on_close=...)`
  возвращает каналы чтения, записи и функцию получения ID сессии. Встроенный
  HTTP-клиент разрешает редиректы по умолчанию. Flow передаёт собственный
  `httpx.AsyncClient(follow_redirects=False, trust_env=False)` и проверяет точный
  HTTPS endpoint перед отправкой.
  [Streamable HTTP](https://github.com/modelcontextprotocol/python-sdk/blob/v1.26.0/src/mcp/client/streamable_http.py),
  [параметры HTTPX](https://github.com/modelcontextprotocol/python-sdk/blob/v1.26.0/src/mcp/shared/_httpx_utils.py).
- Сначала `ClientSession.initialize()`, затем `list_tools` с курсором из
  `nextCursor`. `call_tool(name, arguments=...)` возвращает `CallToolResult`.
  SDK проверяет `structuredContent`, если инструмент объявил `outputSchema`.
  При отсутствии структурированного тела Flow разбирает единственный
  JSON-блок `TextContent` и отклоняет `isError`.
  [Клиентская сессия](https://github.com/modelcontextprotocol/python-sdk/blob/v1.26.0/src/mcp/client/session.py),
  [типы](https://github.com/modelcontextprotocol/python-sdk/blob/v1.26.0/src/mcp/types.py).
- Возобновление разорванного SSE-потока выполняется через GET. Потеря ответа
  на POST не доказывает отмену операции. Flow записывает намерение до вызова,
  сохраняет внешний ID до последующих чтений и отправляет случай без ID
  администратору. Голые исключения SDK могут содержать ответы инструментов.
  [Транспорт](https://github.com/modelcontextprotocol/python-sdk/blob/v1.26.0/src/mcp/client/streamable_http.py),
  [таймаут запроса](https://github.com/modelcontextprotocol/python-sdk/blob/v1.26.0/src/mcp/shared/session.py).

Пример границы данных — `tools/call get_invoice({id})` возвращает
`payment_details.id`, который Flow передаёт в `get_payment({id})`. Эти ID
различаются. Локальная HTTP-фикстура проверяет SDK 1.26.0 с JSON и текстовым
JSON, две страницы каталога и запрет редиректа с bearer.

## Уточнения по снимку хакатона

Дополнения чтения docs_sol к выжимке Luna. Якоря
`#parameters-create-with-receipt-data-object`,
`#parameters-create-with-receipt-get-receipts-request`,
`#parameters-create-refund-request` и `#how-it-works-testing` относятся
к зафиксированному HTML.

- `receipt` передаётся при всех трёх операциях создания. В примере для
  предоплаты 2 000 ₽ позиция с `quantity: 1` имеет цену `2000.00 RUB`,
  `measure: "piece"`, `payment_subject: "service"` и
  `payment_mode: "partial_prepayment"`. `tax_system_code` и `vat_code`
  зависят от магазина и задаются явно.
  [Справочник реквизитов](https://yookassa.ru/developers/payment-acceptance/receipts/54fz/other-services/parameters-values).
- Статусы регистрируемого чека — `pending`, `succeeded`, `canceled`.
  В `get_receipts` следующий запрос принимает `cursor`. В списках платежей
  и возвратов используется `next_cursor`. При ожидании списания
  `waiting_for_capture` резерв сохраняется даже у завершённого счёта.
  [Инструменты](https://yookassa.ru/developers/payment-acceptance/integration-scenarios/mcp-server/tools),
  [жизненный цикл счёта](https://yookassa.ru/developers/payment-acceptance/scenario-extensions/invoices/basics).
- Поле `test: true` документировано для REST, в ответах MCP оно может
  отсутствовать. Принадлежность проверяется по тестовому токену, заранее
  сопоставленному с магазином 1548828, и по полученным ID. Если провайдер
  явно отдаёт иной магазин или производственный платёж, ответ отклоняется.
  [Тестовый режим](https://yookassa.ru/developers/payment-acceptance/testing-and-going-live/testing).

Открытые вопросы — фактические схемы и каталог магазина, доступность
`create_invoice` и `create_refund`, принятие реквизитов чека и форма ссылок
на стенде. Тестовый токен отсутствовал, снимок описывает ожидаемое поведение.
