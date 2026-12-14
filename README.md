# Где мой контейнер?

Локальное демо жизненного цикла контейнера. FastAPI + SQLite, без внешних сервисов.

## Запуск (Windows)

```
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

Открыть http://127.0.0.1:8000/health — должен вернуться `{"ok": true}`.

## Тесты

```
.\.venv\Scripts\python.exe -m pytest -q
```

Тесты изолированы: каждая конфигурация `test` работает в собственном `tmp_path`
и не зависит от рабочей базы данных и других тестов.

## Конфигурация

По умолчанию действует профиль `demo`: данные в `var/`. Переопределение —
переменные окружения `APP_ENV` и `APP_DATA_DIR` либо параметр `config`
фабрики `create_app`.
