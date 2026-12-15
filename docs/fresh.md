# Заглушка «1С:Фреш»

Локальный двусторонний mock счетов. Доступ только бухгалтеру; POST требует CSRF в заголовке `X-CSRF-Token`. Тело и суммы сверяются с начислением в БД.

## POST /mock/fresh/invoices

Создание счёта с идемпотентностью по заголовку `Idempotency-Key`.

Запрос:

```http
POST /mock/fresh/invoices HTTP/1.1
Idempotency-Key: charge-1
X-CSRF-Token: <csrf сессии бухгалтера>
Content-Type: application/json

{"charge_id": 1, "container": "CSQU3054383", "amount_kop": 450000, "currency": "RUB"}
```

Ответы:

- `201` — счёт создан; на чистой базе номер `DEMO-0001`, статус `issued`:

```json
{"number": "DEMO-0001", "status": "issued", "charge_id": 1, "container": "CSQU3054383", "amount_kop": 450000, "currency": "RUB"}
```

- `200` — повтор с тем же ключом и телом; новый счёт не создаётся. Ответ содержит номер и статус прежнего счёта: `{"number":"DEMO-0001","status":"issued"}`.
- `400` — нет ключа, неверная валюта, сумма или контейнер не соответствуют начислению.
- `404` — начисление с таким `charge_id` не найдено.
- `409` — тот же ключ с другим телом.
- `403` — чужая роль или неверный CSRF.

## GET /mock/fresh/invoices/{number}

Запрос состояния счёта по номеру.

```http
GET /mock/fresh/invoices/DEMO-0001 HTTP/1.1
```

- `200`:

```json
{"number": "DEMO-0001", "status": "issued"}
```

- `404` — неизвестный номер.
- `403` — чужая роль.
