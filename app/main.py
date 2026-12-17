import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import quote, urlencode

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import (
    auth, billing, db, diadoc, documents, events, exchange, exports, finance, fresh, imports,
    integrations, iso, messages, photos, repairs, summary, workflow,
)
from .status_style import STATUS_STYLE, TRUCK_CAB, TRUCK_WINDOW
from .space import SpacePrefixMiddleware

BASE_DIR = Path(__file__).resolve().parent

MSK = timezone(timedelta(hours=3))
DISPATCHER_KINDS = ("ARRIVED", "ASSIGNED", "UNASSIGNED", "LOAD_SET")
STATUS_RU = {
    "unknown": "нет данных",
    "idle": "простой",
    "in_use": "в работе",
    "damaged": "повреждён",
    "repair": "в ремонте",
}
LOAD_RU = {"empty": "порожний", "laden": "гружёный"}
WEEKDAYS_RU = (
    "понедельник", "вторник", "среда", "четверг",
    "пятница", "суббота", "воскресенье",
)
MONTHS_RU = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)


def msk_to_utc(value: str) -> str:
    dt = datetime.strptime(value, "%Y-%m-%dT%H:%M").replace(tzinfo=MSK)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def msk_date_to_utc(value: str) -> str:
    dt = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=MSK)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_msk(value: str) -> str:
    dt = events.parse_utc(value)
    return dt.astimezone(MSK).strftime("%d.%m.%Y %H:%M")


def moscow_header_date(value: str | None = None) -> dict[str, str]:
    """Текущая календарная дата Москвы для общей шапки без JavaScript."""
    day = events.parse_utc(value or events.utc_now()).astimezone(MSK)
    return {
        "iso": day.date().isoformat(),
        "label": (
            f"{WEEKDAYS_RU[day.weekday()]}, {day.day} {MONTHS_RU[day.month - 1]}"
        ),
    }


def resolve_as_of(value: str | None) -> tuple[str, str, str | None]:
    if value:
        try:
            return msk_to_utc(value), value, None
        except ValueError:
            pass
    error = (
        "Не удалось распознать момент среза. Используйте формат "
        "ГГГГ-ММ-ДДTЧЧ:ММ. Показано текущее время."
        if value
        else None
    )
    return events.utc_now(), "", error


def parse_rate_kop(value: str) -> int:
    """Ставка в рублях из строки через Decimal, максимум два знака, в копейки."""
    try:
        rate = Decimal(value.strip().replace(",", "."))
    except (InvalidOperation, ValueError):
        raise events.EventError("ставка: нужно число в рублях, например 1500.00")
    if not rate.is_finite():
        raise events.EventError("ставка: нужно конечное число в рублях")
    if rate < 0:
        raise events.EventError("ставка не может быть отрицательной")
    kop = rate * 100
    if kop != kop.to_integral_value():
        raise events.EventError("ставка: не больше двух знаков после запятой")
    if kop > events.MAX_MONEY_KOP:
        raise events.EventError("ставка: максимум 10 000 000 000,00 руб.")
    return int(kop)


def state_line(state: events.State) -> str:
    parts = [STATUS_RU[state.status]]
    if state.location:
        parts.append(state.location)
    if state.load:
        parts.append(LOAD_RU.get(state.load, state.load))
    if state.trip:
        parts.append(f"рейс {state.trip}")
    if state.rent_open and state.tenant:
        parts.append(f"аренда {state.tenant}")
    return ", ".join(parts)


def _config_list(value) -> list[str]:
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return list(value)


def _config_bool(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def create_app(config: dict | None = None) -> FastAPI:
    cfg = {
        "env": os.environ.get("APP_ENV", "demo"),
        "data_dir": Path(os.environ.get("APP_DATA_DIR", "var")),
        "allowed_hosts": os.environ.get("APP_ALLOWED_HOSTS", ""),
        "allowed_origins": os.environ.get("APP_ALLOWED_ORIGINS", ""),
        "cookie_secure": os.environ.get("APP_COOKIE_SECURE", ""),
        "space_prefix": os.environ.get("APP_SPACE_PREFIX", ""),
    }
    if config:
        cfg.update(config)
    cfg["allowed_hosts"] = _config_list(cfg["allowed_hosts"])
    cfg["allowed_origins"] = _config_list(cfg["allowed_origins"])
    cfg["cookie_secure"] = _config_bool(cfg["cookie_secure"])
    if "*" in cfg["allowed_origins"]:
        raise ValueError("APP_ALLOWED_ORIGINS: перечислите точные HTTPS-origin")
    if cfg["allowed_origins"] and not cfg["cookie_secure"]:
        raise ValueError("Для APP_ALLOWED_ORIGINS установите APP_COOKIE_SECURE=1")
    cfg["cookie_samesite"] = "none" if cfg["allowed_origins"] else "lax"
    cfg["data_dir"] = Path(cfg["data_dir"])
    cfg["data_dir"].mkdir(parents=True, exist_ok=True)
    cfg["db_path"] = Path(cfg.get("db_path", cfg["data_dir"] / "demo.db"))
    cfg["photos_dir"] = Path(cfg.get("photos_dir", cfg["data_dir"] / "photos"))
    db.init_db(cfg["db_path"])

    app = FastAPI(title="Где мой контейнер?")
    app.add_middleware(SpacePrefixMiddleware, enabled=_config_bool(cfg["space_prefix"]))
    app.state.config = cfg
    if cfg["allowed_origins"]:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cfg["allowed_origins"],
            allow_credentials=True,
            allow_methods=("GET", "POST", "OPTIONS"),
            allow_headers=("Content-Type", "X-CSRF-Token", "Idempotency-Key"),
        )
    if cfg["allowed_hosts"]:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=cfg["allowed_hosts"])
    templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
    templates.env.globals["moscow_header_date"] = moscow_header_date
    templates.env.globals["STATUS_STYLE"] = STATUS_STYLE
    templates.env.globals["TRUCK_CAB"] = TRUCK_CAB
    templates.env.globals["TRUCK_WINDOW"] = TRUCK_WINDOW

    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

    def current_user(request: Request):
        token = request.cookies.get(auth.SESSION_COOKIE)
        if not token:
            return None
        conn = db.connect(cfg["db_path"])
        try:
            return auth.get_session_user(conn, token)
        finally:
            conn.close()

    def login_redirect() -> RedirectResponse:
        return RedirectResponse("/login", status_code=303)

    def require_role(user, *roles: str):
        if user is None or user["role"] not in roles:
            return True
        return False

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request, error: str | None = None):
        return templates.TemplateResponse(
            request, "login.html", {"error": error}
        )

    @app.post("/login")
    def login(request: Request, login: str = Form(...), password: str = Form(...)):
        conn = db.connect(cfg["db_path"])
        try:
            row = conn.execute(
                "SELECT id, password_hash FROM users WHERE login = ?", (login,)
            ).fetchone()
            if row is None or not auth.verify_password(password, row["password_hash"]):
                return templates.TemplateResponse(
                    request,
                    "login.html",
                    {"error": "Неверный логин или пароль"},
                    status_code=403,
                )
            with db.operation(conn):
                token, _csrf = auth.create_session(conn, row["id"])
        finally:
            conn.close()
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(
            auth.SESSION_COOKIE,
            token,
            httponly=True,
            secure=cfg["cookie_secure"],
            samesite=cfg["cookie_samesite"],
        )
        return response

    @app.post("/logout")
    async def logout(request: Request):
        user = current_user(request)
        if user is None:
            return login_redirect()
        form = await request.form()
        if not auth.check_csrf(user, form.get("csrf")):
            return HTMLResponse("Неверный CSRF-токен", status_code=403)
        conn = db.connect(cfg["db_path"])
        try:
            with db.operation(conn):
                auth.delete_session(conn, user["session_id"])
        finally:
            conn.close()
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(
            auth.SESSION_COOKIE,
            secure=cfg["cookie_secure"],
            samesite=cfg["cookie_samesite"],
        )
        return response

    def batch_states(conn, rows, as_of):
        """Одна выборка событий на весь список, без запроса на каждый номер."""
        ids = [r["id"] for r in rows]
        states = {r["id"]: events.State() for r in rows}
        if not ids:
            return states
        marks = ",".join("?" * len(ids))
        ev_rows = conn.execute(
            f"SELECT * FROM events WHERE container_id IN ({marks})"
            " ORDER BY occurred_at, id",
            ids,
        ).fetchall()
        by_container: dict[int, list] = {}
        for row in ev_rows:
            by_container.setdefault(row["container_id"], []).append(
                events.Event.from_row(row)
            )
        for cid, evs in by_container.items():
            states[cid] = events.reduce(evs, as_of)
        return states

    def global_attention_count(user):
        conn = db.connect(cfg["db_path"])
        try:
            rows = conn.execute("SELECT id, number FROM containers").fetchall()
            as_of = events.utc_now()
            states = batch_states(conn, rows, as_of)
            return len(summary.attention_items(
                conn, rows, states, as_of,
                include_invoice_errors=user["role"] == "accountant",
            ))
        finally:
            conn.close()

    templates.env.globals["attention_count_for"] = global_attention_count

    def global_unbilled_count(user):
        """Начисления без записи в invoices — счётчик в шапке для бухгалтера."""
        if user["role"] != "accountant":
            return 0
        conn = db.connect(cfg["db_path"])
        try:
            return conn.execute(
                "SELECT COUNT(*) FROM charges c"
                " LEFT JOIN invoices i ON i.charge_id = c.id"
                " WHERE i.id IS NULL"
            ).fetchone()[0]
        finally:
            conn.close()

    templates.env.globals["unbilled_charges_for"] = global_unbilled_count

    def page_query(as_of_value="", period=None):
        params = {}
        if as_of_value:
            params["as_of"] = as_of_value
        if period is not None:
            params["period_from"] = period.start.isoformat()
            params["period_to"] = period.end.isoformat()
        return urlencode(params)

    def finance_context(conn, period, as_of, show_finance):
        if not show_finance:
            return {
                "repair_total_rub": None,
                "rental_total_rub": None,
                "repair_count": None,
                "return_count": None,
            }
        return finance.build_report(conn, period, as_of)

    @app.get("/", response_class=HTMLResponse)
    def index(
        request: Request,
        q: str | None = None,
        location: str = "",
        status: str = "",
        load: str = "",
        trip: str = "",
        rent: str = "",
        page: int = 1,
        as_of: str | None = None,
        period_from: str | None = None,
        period_to: str | None = None,
        bulk_saved: int | None = None,
        bulk_failed: int | None = None,
        bulk_errors: str | None = None,
    ):
        user = current_user(request)
        if user is None:
            return login_redirect()
        page = max(page, 1)
        as_of_utc, as_of_param, slice_error = resolve_as_of(as_of)
        today = events.parse_utc(events.utc_now()).astimezone(MSK).date()
        period, period_error = summary.resolve_period(
            period_from, period_to, today
        )
        show_finance = user["role"] in ("manager", "accountant")
        norm = iso.normalize(q) if q else ""
        conn = db.connect(cfg["db_path"])
        try:
            conditions = ["created_at <= ?"]
            params = [as_of_utc]
            if norm:
                conditions.append("number LIKE ? ESCAPE '\\'")
                pattern = norm.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                params.append(pattern)
            where = "WHERE " + " AND ".join(conditions)
            rows = conn.execute(
                f"SELECT id, number, type FROM containers {where} ORDER BY number",
                params,
            ).fetchall()
            states = batch_states(conn, rows, as_of_utc)
            if norm:
                park_rows = conn.execute(
                    "SELECT id, number, type FROM containers WHERE created_at <= ?",
                    (as_of_utc,),
                ).fetchall()
                park_states = batch_states(conn, park_rows, as_of_utc)
            else:
                park_rows, park_states = rows, states
            finance = finance_context(conn, period, as_of_utc, show_finance)
            fleet_chart = summary.fleet_status_chart(park_rows, park_states)
            terminals = summary.terminal_bars(park_rows, park_states)
            attention = summary.attention_items(
                conn, park_rows, park_states, as_of_utc,
                include_invoice_errors=user["role"] == "accountant",
            )
            daily_events = summary.events_14_days(conn, as_of_utc)
            latest_events = summary.recent_events(conn, as_of_utc)
        finally:
            conn.close()
        stats = {"total": len(park_rows)}
        for key in STATUS_RU:
            stats[key] = 0
        stats["rent"] = 0
        for r in park_rows:
            stats[park_states[r["id"]].status] += 1
            if park_states[r["id"]].rent_open:
                stats["rent"] += 1
        items = []
        needle = location.strip().lower()
        for r in rows:
            st = states[r["id"]]
            if needle and needle not in (st.location or "").lower():
                continue
            if status and st.status != status:
                continue
            if load and st.load != load:
                continue
            if trip == "yes" and st.trip is None:
                continue
            if trip == "no" and st.trip is not None:
                continue
            if rent == "yes" and not st.rent_open:
                continue
            items.append({"number": r["number"], "type": r["type"], "state": st})
        visible_numbers = {item["number"] for item in items}
        latest_events = [
            event for event in latest_events
            if event["number"] in visible_numbers
        ]
        total = len(items)
        page_size = imports.page_size_for(request.headers.get("user-agent"))
        start = page_size * (page - 1)
        page_items = items[start : start + page_size]
        period_for_links = (
            period if (period_from or period_to) and not period_error else None
        )
        current_query = page_query(as_of_param, period_for_links)
        query_suffix = f"&{current_query}" if current_query else ""

        def registry_url(page_number=None, export_format=None):
            params = {
                "q": q or "", "location": location, "status": status,
                "load": load, "trip": trip, "rent": rent,
            }
            if as_of_param:
                params["as_of"] = as_of_param
            if period_for_links is not None:
                params["period_from"] = period_for_links.start.isoformat()
                params["period_to"] = period_for_links.end.isoformat()
            if page_number is not None:
                params["page"] = page_number
            if export_format is not None:
                params["format"] = export_format
            path = "/export/registry" if export_format else "/"
            query = urlencode({key: value for key, value in params.items() if value != ""})
            return path + (f"?{query}" if query else "")

        page_urls = {
            "previous": registry_url(page - 1),
            "next": registry_url(page + 1),
        }
        registry_export_urls = {
            fmt: registry_url(export_format=fmt) for fmt in ("csv", "xlsx")
        }
        root_url = f"/?{current_query}" if current_query else "/"
        finance_url = "/finance?" + page_query(as_of_param, period)
        status_urls = {
            key: f"/?status={key}{query_suffix}" for key in STATUS_RU
        }
        quick = [
            {
                **item,
                "url": "/?" + page_query(as_of_param, item["period"]),
            }
            for item in summary.quick_periods(today)
        ]
        as_of_query = (
            "?" + urlencode({"as_of": as_of_param}) if as_of_param else ""
        )
        return templates.TemplateResponse(
            request,
            "index.html",
            {
                "containers": page_items,
                "user": user,
                "csrf": user["csrf"],
                "stats": stats,
                "fleet_chart": fleet_chart,
                "terminals": terminals,
                "attention": attention,
                "attention_count": len(attention),
                "daily_events": daily_events,
                "latest_events": latest_events,
                "q": q or "",
                "location": location,
                "status": status,
                "load": load,
                "trip": trip,
                "rent": rent,
                "status_ru": STATUS_RU,
                "status_words": messages.STATUS_WORDS,
                "msg": messages,
                "load_words": messages.LOAD_WORDS,
                "load_ru": LOAD_RU,
                "page": page,
                "total": total,
                "has_next": page_size * page < total,
                "page_urls": page_urls,
                "registry_export_urls": registry_export_urls,
                "has_filters": bool(
                    q or location or status or load or trip or rent
                ),
                "empty_park": stats["total"] == 0,
                "as_of": as_of_param,
                "as_of_query": as_of_query,
                "at_msk": to_msk(as_of_utc),
                "errors": [e for e in (slice_error, period_error) if e],
                "period": period,
                "period_from": period.start.isoformat(),
                "period_to": period.end.isoformat(),
                "period_start_msk": period.start.strftime("%d.%m.%Y"),
                "period_end_msk": period.end.strftime("%d.%m.%Y"),
                "quick_periods": quick,
                "period_action": "/",
                "selected_period": next(
                    (
                        item["key"]
                        for item in quick
                        if not period_error and item["period"] == period
                    ),
                    None,
                ),
                "query_suffix": query_suffix,
                "root_url": root_url,
                "finance_url": finance_url,
                "status_urls": status_urls,
                "show_finance": show_finance,
                "bulk_token": secrets.token_urlsafe(16),
                "bulk_report": (
                    {
                        "saved": bulk_saved,
                        "failed": bulk_failed,
                        "errors": bulk_errors,
                    }
                    if bulk_saved is not None
                    else None
                ),
                **finance,
            },
        )

    @app.get("/search")
    def global_search(request: Request, number: str = ""):
        user = current_user(request)
        if user is None:
            return login_redirect()
        norm = iso.normalize(number)
        if norm:
            conn = db.connect(cfg["db_path"])
            try:
                found = conn.execute(
                    "SELECT 1 FROM containers WHERE number = ?", (norm,)
                ).fetchone()
            finally:
                conn.close()
            if found is not None:
                return RedirectResponse(f"/containers/{norm}", status_code=303)
        return RedirectResponse("/?" + urlencode({"q": number.strip()}), status_code=303)

    @app.get("/export/registry")
    def export_registry(
        request: Request,
        q: str | None = None,
        location: str = "",
        status: str = "",
        load: str = "",
        trip: str = "",
        rent: str = "",
        as_of: str | None = None,
        format: str = "csv",
    ):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if format not in ("csv", "xlsx"):
            return HTMLResponse("Формат экспорта: csv или xlsx", status_code=400)
        as_of_utc, _as_of_param, slice_error = resolve_as_of(as_of)
        if slice_error:
            return HTMLResponse(slice_error, status_code=400)
        norm = iso.normalize(q) if q else ""
        conn = db.connect(cfg["db_path"])
        try:
            conditions = ["created_at <= ?"]
            params = [as_of_utc]
            if norm:
                conditions.append("number LIKE ? ESCAPE '\\'")
                pattern = norm.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                params.append(pattern)
            where = "WHERE " + " AND ".join(conditions)
            rows = conn.execute(
                f"SELECT id, number, type FROM containers {where} ORDER BY number",
                params,
            ).fetchall()
            states = batch_states(conn, rows, as_of_utc)
        finally:
            conn.close()
        items = []
        needle = location.strip().lower()
        for row in rows:
            state = states[row["id"]]
            if needle and needle not in (state.location or "").lower():
                continue
            if status and state.status != status:
                continue
            if load and state.load != load:
                continue
            if trip == "yes" and state.trip is None:
                continue
            if trip == "no" and state.trip is not None:
                continue
            if rent == "yes" and not state.rent_open:
                continue
            items.append({
                "number": row["number"], "type": row["type"], "state": state,
                "status_ru": STATUS_RU[state.status],
                "load_ru": LOAD_RU.get(state.load, ""),
            })
        content, media_type = exports.registry_export(items, format)
        return Response(
            content, media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="containers.{format}"'},
        )

    @app.get("/export/summary")
    def export_summary(
        request: Request,
        as_of: str | None = None,
        period_from: str | None = None,
        period_to: str | None = None,
        format: str = "csv",
    ):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if format not in ("csv", "xlsx"):
            return HTMLResponse("Формат экспорта: csv или xlsx", status_code=400)
        as_of_utc, _as_of_param, slice_error = resolve_as_of(as_of)
        today = events.parse_utc(events.utc_now()).astimezone(MSK).date()
        period, period_error = summary.resolve_period(period_from, period_to, today)
        if slice_error or period_error:
            return HTMLResponse(slice_error or period_error, status_code=400)
        show_finance = user["role"] in ("manager", "accountant")
        conn = db.connect(cfg["db_path"])
        try:
            groups = summary.fleet_groups(conn, as_of_utc)
            report = finance_context(conn, period, as_of_utc, show_finance)
        finally:
            conn.close()
        costs = [
            {
                "number": row["number"], "event_id": row["event_id"],
                "at_msk": to_msk(row["occurred_at"]),
                "cost_rub": billing.format_rub(row["cost_kop"]),
            }
            for row in report["cost_rows"]
        ] if show_finance else []
        content, media_type = exports.summary_export(
            groups, summary.GROUP_RU, costs, show_finance, format
        )
        return Response(
            content, media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="summary.{format}"'},
        )

    @app.get("/summary", response_class=HTMLResponse)
    def summary_page(
        request: Request,
        as_of: str | None = None,
        period_from: str | None = None,
        period_to: str | None = None,
        at: str | None = None,
    ):
        user = current_user(request)
        if user is None:
            return login_redirect()
        as_of_utc, as_of_param, slice_error = resolve_as_of(
            as_of if as_of is not None else at
        )
        today = events.parse_utc(events.utc_now()).astimezone(MSK).date()
        period, period_error = summary.resolve_period(
            period_from, period_to, today
        )
        show_finance = user["role"] in ("manager", "accountant")
        conn = db.connect(cfg["db_path"])
        try:
            groups = summary.fleet_groups(conn, as_of_utc)
            finance = finance_context(conn, period, as_of_utc, show_finance)
        finally:
            conn.close()
        costs = (
            [
                {
                    "number": r["number"],
                    "event_id": r["event_id"],
                    "at_msk": to_msk(r["occurred_at"]),
                    "cost_rub": billing.format_rub(r["cost_kop"]),
                }
                for r in finance["cost_rows"]
            ]
            if show_finance
            else []
        )
        period_for_links = (
            period if (period_from or period_to) and not period_error else None
        )
        current_query = page_query(as_of_param, period_for_links)
        query_suffix = f"&{current_query}" if current_query else ""
        finance_url = "/finance?" + page_query(as_of_param, period)
        summary_export_urls = {
            fmt: "/export/summary?" + page_query(as_of_param, period)
            + "&format=" + fmt
            for fmt in ("csv", "xlsx")
        }
        quick = [
            {
                **item,
                "url": "/summary?" + page_query(as_of_param, item["period"]),
            }
            for item in summary.quick_periods(today)
        ]
        as_of_query = (
            "?" + urlencode({"as_of": as_of_param}) if as_of_param else ""
        )
        return templates.TemplateResponse(
            request,
            "summary.html",
            {
                "user": user,
                "csrf": user["csrf"],
                "rules": summary.RULES_TEXT,
                "groups": groups,
                "groups_ru": [(k, summary.GROUP_RU[k]) for k in summary.GROUP_ORDER],
                "total": sum(len(v) for v in groups.values()),
                "groups_sum": sum(len(v) for v in groups.values()),
                "msg": messages,
                "show_finance": show_finance,
                "costs": costs,
                "costs_total_rub": finance["repair_total_rub"],
                "as_of": as_of_param,
                "as_of_query": as_of_query,
                "at_msk": to_msk(as_of_utc),
                "errors": [e for e in (slice_error, period_error) if e],
                "period": period,
                "period_from": period.start.isoformat(),
                "period_to": period.end.isoformat(),
                "period_start_msk": period.start.strftime("%d.%m.%Y"),
                "period_end_msk": period.end.strftime("%d.%m.%Y"),
                "quick_periods": quick,
                "selected_period": next(
                    (
                        item["key"]
                        for item in quick
                        if not period_error and item["period"] == period
                    ),
                    None,
                ),
                "query_suffix": query_suffix,
                "finance_url": finance_url,
                "summary_export_urls": summary_export_urls,
                **finance,
            },
        )

    @app.get("/finance", response_class=HTMLResponse)
    def finance_page(
        request: Request,
        as_of: str | None = None,
        period_from: str | None = None,
        period_to: str | None = None,
    ):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "manager", "accountant"):
            return HTMLResponse(
                "Доступно менеджеру и бухгалтеру", status_code=403
            )
        as_of_utc, as_of_param, slice_error = resolve_as_of(as_of)
        today = events.parse_utc(events.utc_now()).astimezone(MSK).date()
        period, period_error = summary.resolve_period(
            period_from, period_to, today
        )
        conn = db.connect(cfg["db_path"])
        try:
            report = finance.build_report(conn, period, as_of_utc)
        finally:
            conn.close()
        quick = [
            {
                **item,
                "url": "/finance?" + page_query(as_of_param, item["period"]),
            }
            for item in summary.quick_periods(today)
        ]
        return templates.TemplateResponse(
            request,
            "finance.html",
            {
                "user": user,
                "csrf": user["csrf"],
                "msg": messages,
                "as_of": as_of_param,
                "errors": [e for e in (slice_error, period_error) if e],
                "period_from": period.start.isoformat(),
                "period_to": period.end.isoformat(),
                "period_start_msk": period.start.strftime("%d.%m.%Y"),
                "period_end_msk": period.end.strftime("%d.%m.%Y"),
                "quick_periods": quick,
                "selected_period": next(
                    (
                        item["key"]
                        for item in quick
                        if not period_error and item["period"] == period
                    ),
                    None,
                ),
                "period_action": "/finance",
                "finance_url": "/finance?" + page_query(as_of_param, period),
                "charts_large": True,
                **report,
            },
        )

    def render_card(
        request, user, number, error=None, ok=None, status_code=200,
        as_of_param=None,
    ):
        as_of_utc, as_of_param, slice_error = resolve_as_of(as_of_param)
        conn = db.connect(cfg["db_path"])
        try:
            container = conn.execute(
                "SELECT id, number, type FROM containers WHERE number = ?",
                (iso.normalize(number),),
            ).fetchone()
            if container is None:
                return HTMLResponse("Контейнер не найден", status_code=404)
            ev_rows = conn.execute(
                "SELECT e.*, u.login AS actor FROM events e"
                " JOIN users u ON u.id = e.actor_id"
                " WHERE e.container_id = ? ORDER BY e.occurred_at, e.id",
                (container["id"],),
            ).fetchall()
            charge_rows = billing.charges_for(conn, container["id"], as_of_utc)
            rent_forecast = billing.open_rent_forecast(
                conn, container["id"], as_of_utc
            )
            repair_rows = [
                row for row in repairs.repairs_for(conn, container["id"])
                if row["started_at"] <= as_of_utc
            ]
            invoice_rows = {
                r["charge_id"]: r
                for r in conn.execute(
                    "SELECT i.* FROM invoices i JOIN charges c ON c.id = i.charge_id"
                    " JOIN events e ON e.id = c.issue_event_id"
                    " WHERE e.container_id = ?",
                    (container["id"],),
                ).fetchall()
            }
            document_rows = (
                documents.list_documents(conn, container["id"], as_of_utc)
                if user["role"] in ("manager", "accountant") else []
            )
        finally:
            conn.close()
        evts = [events.Event.from_row(r) for r in ev_rows]
        state = events.reduce(evts, as_of_utc)
        has_damage_inspection = any(
            ev.kind == "INSPECTED" and ev.payload.get("damaged")
            and ev.occurred_at <= as_of_utc
            for ev in evts
        )
        show_finance = user["role"] in ("manager", "accountant")
        returned = not state.rent_open and any(
            e.kind == "RETURNED" and e.occurred_at <= as_of_utc for e in evts
        )
        inspection_available = state.status != "unknown"
        history = [
            {
                "id": ev.id,
                "kind": ev.kind,
                "at": to_msk(ev.occurred_at),
                "actor": r["actor"],
                "reason": ev.reason,
                "before": state_line(before),
                "after": state_line(after),
                "after_slice": ev.occurred_at > as_of_utc,
            }
            for (ev, before, after), r in zip(
                events.reduce_history(evts), ev_rows
            )
        ]
        moves = [
            {
                "location": ev.payload.get("location") or "—",
                "at": to_msk(ev.occurred_at),
                "kind": ev.kind,
                "after_slice": ev.occurred_at > as_of_utc,
            }
            for ev in evts
            if ev.kind in ("ARRIVED", "RETURNED")
        ]
        charges = [
            {
                "id": c["id"],
                "total_days": c["total_days"],
                "free_used": c["free_used"],
                "paid_days": c["paid_days"],
                "rate": billing.format_rub(c["rate_kop"]),
                "amount": billing.format_rub(c["amount_kop"]),
                "issue_event_id": c["issue_event_id"],
                "return_event_id": c["return_event_id"],
                "invoice": invoice_rows.get(c["id"]),
            }
            for c in charge_rows
        ]
        repairs_list = [
            {
                "contractor": r["contractor"],
                "started_at": to_msk(r["started_at"]),
                "finished_at": (
                    to_msk(r["finished_at"])
                    if r["finished_at"] and r["finished_at"] <= as_of_utc
                    else None
                ),
                "cost": billing.format_rub(r["cost_kop"])
                if (
                    r["finished_at"] and r["finished_at"] <= as_of_utc
                    and r["cost_kop"] is not None
                )
                else None,
            }
            for r in repair_rows
        ]
        return templates.TemplateResponse(
            request,
            "container.html",
            {
                "user": user,
                "csrf": user["csrf"],
                "container": container,
                "state": state,
                "state_ru": STATUS_RU[state.status],
                "status_word": messages.STATUS_WORDS[state.status],
                "load_word": messages.LOAD_WORDS.get(
                    state.load, state.load or "—"
                ),
                "msg": messages,
                "load_ru": LOAD_RU.get(state.load, state.load or "—"),
                "history": history,
                "moves": moves,
                "charges": charges,
                "rent_forecast": rent_forecast if show_finance else None,
                "error": error,
                "ok": (
                    messages.ok_message(ok)
                    if ok in messages.OK_KIND_RU
                    else ok
                ) if ok else None,
                "kinds": DISPATCHER_KINDS,
                "keys": {kind: secrets.token_urlsafe(16) for kind in DISPATCHER_KINDS},
                "returned": returned,
                "inspection_available": inspection_available,
                "has_damage_inspection": has_damage_inspection,
                "rent_keys": {
                    action: secrets.token_urlsafe(16)
                    for action in ("issue", "return")
                },
                "repairs_list": repairs_list,
                "container_documents": [
                    {**item, "date_msk": to_msk(item["date"])}
                    for item in document_rows
                ],
                "show_finance": show_finance,
                "next_step": workflow.next_step(
                    state, user["role"], has_damage_inspection,
                    container["number"], len(document_rows),
                ),
                "repair_keys": {
                    action: secrets.token_urlsafe(16)
                    for action in ("start", "finish")
                },
                "as_of": as_of_param,
                "at_msk": to_msk(as_of_utc),
                "errors": [slice_error] if slice_error else [],
            },
            status_code=status_code,
        )

    @app.get("/containers/{number}", response_class=HTMLResponse)
    def container_card(
        request: Request, number: str, ok: str | None = None,
        error: str | None = None, as_of: str | None = None,
    ):
        user = current_user(request)
        if user is None:
            return login_redirect()
        refusal = messages.refusal_from_error(error, number=iso.normalize(number)) if error else None
        return render_card(
            request, user, number, error=refusal, ok=ok, as_of_param=as_of
        )

    async def charge_exchange(request: Request, charge_id: int, action: str):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "accountant"):
            return HTMLResponse(
                messages.forbidden("обмен со счетами в заглушке 1С:Фреш", ("accountant",)),
                status_code=403,
            )
        form = await request.form()
        if not auth.check_csrf(user, form.get("csrf")):
            return HTMLResponse("Неверный CSRF-токен", status_code=403)
        conn = db.connect(cfg["db_path"])
        try:
            number = exchange.container_number_for_charge(conn, charge_id)
        finally:
            conn.close()
        if number is None:
            return HTMLResponse("Начисление не найдено", status_code=404)
        cookie = request.cookies.get(auth.SESSION_COOKIE)
        if action == "send":
            invoice_number, error = await exchange.send_invoice(
                app, cfg["db_path"], user, cookie, charge_id
            )
            ok = f"счёт {invoice_number} отправлен" if invoice_number else None
        else:
            status, error = await exchange.refresh_status(
                app, cfg["db_path"], user, cookie, charge_id
            )
            ok = f"статус счёта: {status}" if status else None
        destination = "/documents" if form.get("return_to") == "documents" else f"/containers/{number}"
        if error:
            return RedirectResponse(
                f"{destination}?error={quote(error)}", status_code=303
            )
        return RedirectResponse(
            f"{destination}?ok={quote(ok)}", status_code=303
        )

    @app.post("/charges/{charge_id}/send", response_class=HTMLResponse)
    async def charge_send(request: Request, charge_id: int):
        return await charge_exchange(request, charge_id, "send")

    @app.post("/charges/{charge_id}/refresh", response_class=HTMLResponse)
    async def charge_refresh(request: Request, charge_id: int):
        return await charge_exchange(request, charge_id, "refresh")

    @app.get("/documents", response_class=HTMLResponse)
    def documents_page(
        request: Request, type: str = "", status: str = "", container: str = "",
        ok: str | None = None, error: str | None = None,
    ):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "manager", "accountant"):
            return HTMLResponse("Доступно менеджеру и бухгалтеру", status_code=403)
        conn = db.connect(cfg["db_path"])
        try:
            rows = documents.list_documents(conn)
        finally:
            conn.close()
        items = [
            {**item, "date_msk": to_msk(item["date"])}
            for item in rows
            if (not type or item["kind"] == type)
            and (not status or item["status"] == status)
            and (not container or item["container"] == iso.normalize(container))
        ]
        def filter_url(kind=None, exchange_status=None):
            params = {
                "type": type if kind is None else kind,
                "status": status if exchange_status is None else exchange_status,
                "container": container,
            }
            query = urlencode({key: value for key, value in params.items() if value})
            return "/documents" + (f"?{query}" if query else "")
        return templates.TemplateResponse(
            request,
            "documents.html",
            {
                "user": user,
                "csrf": user["csrf"],
                "msg": messages,
                "documents": items,
                "selected_type": type,
                "selected_status": status,
                "selected_container": iso.normalize(container) if container else "",
                "filter_url": filter_url,
                "type_ru": documents.TYPE_RU,
                "status_ru": documents.STATUS_RU,
                "ok": ok,
                "error": error,
            },
        )

    @app.get("/documents/statement", response_class=HTMLResponse)
    def documents_statement(
        request: Request,
        tenant: str = "",
        period_from: str | None = None,
        period_to: str | None = None,
        format: str | None = None,
    ):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "manager", "accountant"):
            return HTMLResponse(
                "Акт сверки доступен менеджеру и бухгалтеру", status_code=403
            )
        today = events.parse_utc(events.utc_now()).astimezone(MSK).date()
        period, period_error = summary.resolve_period(
            period_from, period_to, today
        )
        tenant = tenant.strip()
        from_utc = msk_date_to_utc(period.start.isoformat())
        to_utc = msk_date_to_utc((period.end + timedelta(days=1)).isoformat())
        conn = db.connect(cfg["db_path"])
        try:
            tenants = documents.tenant_names(conn)
            rows = (
                documents.tenant_statement(conn, tenant, from_utc, to_utc)
                if tenant
                else []
            )
        finally:
            conn.close()
        total_kop = sum(row["amount_kop"] for row in rows)
        total_rub = billing.format_rub(total_kop)
        base_query = urlencode({
            "tenant": tenant,
            "period_from": period.start.isoformat(),
            "period_to": period.end.isoformat(),
        })
        if format:
            if format not in ("csv", "xlsx"):
                return HTMLResponse("Формат экспорта: csv или xlsx", status_code=400)
            if not tenant:
                return HTMLResponse("Укажите арендатора", status_code=400)
            export_rows = [
                {**row, "issued_msk": to_msk(row["issued_at"]),
                 "returned_msk": to_msk(row["returned_at"])}
                for row in rows
            ]
            content, media_type = exports.statement_export(
                tenant, export_rows, total_rub, format
            )
            return Response(
                content, media_type=media_type,
                headers={
                    "Content-Disposition":
                        f'attachment; filename="statement.{format}"'
                },
            )
        return templates.TemplateResponse(
            request,
            "statement.html",
            {
                "user": user,
                "csrf": user["csrf"],
                "msg": messages,
                "tenant": tenant,
                "tenants": tenants,
                "rows": [
                    {**row, "issued_msk": to_msk(row["issued_at"]),
                     "returned_msk": to_msk(row["returned_at"])}
                    for row in rows
                ],
                "total_rub": total_rub,
                "period_from": period.start.isoformat(),
                "period_to": period.end.isoformat(),
                "period_start_msk": period.start.strftime("%d.%m.%Y"),
                "period_end_msk": period.end.strftime("%d.%m.%Y"),
                "errors": [period_error] if period_error else [],
                "export_urls": {
                    fmt: f"/documents/statement?{base_query}&format={fmt}"
                    for fmt in ("csv", "xlsx")
                },
            },
        )

    @app.get("/documents/{doc_key}", response_class=HTMLResponse)
    def document_view(request: Request, doc_key: str):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "manager", "accountant"):
            return HTMLResponse("Доступно менеджеру и бухгалтеру", status_code=403)
        conn = db.connect(cfg["db_path"])
        try:
            item = documents.get_document(conn, doc_key)
            if item is None:
                return HTMLResponse("Документ не найден", status_code=404)
            details = []
            if item["kind"] in ("invoice", "rent_act"):
                row = conn.execute(
                    "SELECT c.total_days, c.free_used, c.paid_days, c.rate_kop,"
                    " issue.occurred_at AS issued_at, returned.occurred_at AS returned_at"
                    " FROM charges c JOIN events issue ON issue.id = c.issue_event_id"
                    " JOIN events returned ON returned.id = c.return_event_id"
                    " WHERE c.id = ?",
                    (item["source_id"],),
                ).fetchone()
                details = [
                    ("Выдан", to_msk(row["issued_at"])),
                    ("Возвращён", to_msk(row["returned_at"])),
                    ("Дней всего", row["total_days"]),
                    ("Льготных дней", row["free_used"]),
                    ("Платных дней", row["paid_days"]),
                    ("Ставка, руб./сутки", billing.format_rub(row["rate_kop"])),
                ]
            else:
                row = conn.execute(
                    "SELECT started.occurred_at AS started_at,"
                    " finished.occurred_at AS finished_at, i.description"
                    " FROM repairs r JOIN events started ON started.id = r.start_event_id"
                    " JOIN events finished ON finished.id = r.finish_event_id"
                    " JOIN inspections i ON i.id = r.inspection_id WHERE r.id = ?",
                    (item["source_id"],),
                ).fetchone()
                details = [
                    ("Ремонт начат", to_msk(row["started_at"])),
                    ("Ремонт завершён", to_msk(row["finished_at"])),
                    ("Описание работ", row["description"]),
                ]
        finally:
            conn.close()
        return templates.TemplateResponse(
            request, "document.html",
            {
                "user": user, "csrf": user["csrf"], "msg": messages,
                "doc": {**item, "date_msk": to_msk(item["date"])},
                "details": details,
                "back_url": "/documents?" + urlencode({"container": item["container"]}),
            },
        )

    async def document_exchange(request: Request, doc_key: str, action: str):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "accountant"):
            return HTMLResponse("Обмен с Диадок доступен бухгалтеру", status_code=403)
        form = await request.form()
        if not auth.check_csrf(user, form.get("csrf")):
            return HTMLResponse("Неверный CSRF-токен", status_code=403)
        cookie = request.cookies.get(auth.SESSION_COOKIE)
        if action == "send":
            number, error = await diadoc.send_document(
                app, cfg["db_path"], user, cookie, doc_key
            )
            ok = f"документ {number} отправлен" if number else None
        else:
            status, error = await diadoc.refresh_document(
                app, cfg["db_path"], user, cookie, doc_key
            )
            ok = f"статус документа: {documents.STATUS_RU.get(status, status)}" if status else None
        if error:
            return RedirectResponse(f"/documents?error={quote(error)}", status_code=303)
        return RedirectResponse(f"/documents?ok={quote(ok)}", status_code=303)

    @app.post("/documents/{doc_key}/send", response_class=HTMLResponse)
    async def document_send(request: Request, doc_key: str):
        return await document_exchange(request, doc_key, "send")

    @app.post("/documents/{doc_key}/refresh", response_class=HTMLResponse)
    async def document_refresh(request: Request, doc_key: str):
        return await document_exchange(request, doc_key, "refresh")

    @app.get("/integrations", response_class=HTMLResponse)
    def integrations_page(request: Request):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "manager", "accountant"):
            return HTMLResponse("Доступно менеджеру и бухгалтеру", status_code=403)
        conn = db.connect(cfg["db_path"])
        try:
            registry = integrations.build_registry(conn)
        finally:
            conn.close()
        return templates.TemplateResponse(
            request,
            "integrations.html",
            {"user": user, "csrf": user["csrf"], "msg": messages, "providers": registry},
        )

    @app.post("/mock/diadoc/documents")
    async def mock_diadoc_create(request: Request):
        user = current_user(request)
        if user is None:
            return JSONResponse({"error": "требуется вход"}, status_code=401)
        if require_role(user, "accountant"):
            return JSONResponse({"error": "доступ запрещён"}, status_code=403)
        if not auth.check_csrf(user, request.headers.get("x-csrf-token")):
            return JSONResponse({"error": "неверный CSRF-токен"}, status_code=403)
        key = request.headers.get("idempotency-key", "").strip()
        if not key:
            return JSONResponse({"error": "нужен заголовок Idempotency-Key"}, status_code=400)
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": "нужен JSON"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "нужен JSON-объект"}, status_code=400)
        conn = db.connect(cfg["db_path"])
        try:
            with db.operation(conn):
                result, status = diadoc.create_document(conn, key, body)
        except diadoc.DiadocError as exc:
            return JSONResponse({"error": str(exc)}, status_code=exc.status)
        finally:
            conn.close()
        return JSONResponse(result, status_code=status)

    @app.get("/mock/diadoc/documents/{number}")
    def mock_diadoc_status(request: Request, number: str):
        user = current_user(request)
        if user is None:
            return JSONResponse({"error": "требуется вход"}, status_code=401)
        if require_role(user, "accountant"):
            return JSONResponse({"error": "доступ запрещён"}, status_code=403)
        conn = db.connect(cfg["db_path"])
        try:
            result = diadoc.get_document_status(conn, number)
        finally:
            conn.close()
        if result is None:
            return JSONResponse({"error": "документ не найден"}, status_code=404)
        return JSONResponse(result)

    @app.post("/containers/{number}/events", response_class=HTMLResponse)
    async def container_event(request: Request, number: str):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "dispatcher"):
            return HTMLResponse(
                messages.forbidden(
                    "ввод событий движения (прибытие, рейс, загрузка)",
                    ("dispatcher",),
                ),
                status_code=403,
            )
        form = await request.form()
        if not auth.check_csrf(user, form.get("csrf")):
            return HTMLResponse("Неверный CSRF-токен", status_code=403)
        kind = str(form.get("kind", ""))
        if kind not in DISPATCHER_KINDS:
            return HTMLResponse(
                "Диспетчеру доступны только события: "
                + ", ".join(DISPATCHER_KINDS),
                status_code=400,
            )
        try:
            occurred_at = msk_to_utc(str(form.get("occurred_at", "")))
        except ValueError:
            return render_card(
                request, user, number,
                error=messages.refusal_from_error(
                    "Неверное время события: укажите дату и время по Москве.",
                    number=iso.normalize(number),
                ),
            )
        data: dict = {}
        if kind in ("ARRIVED", "LOAD_SET"):
            data["load"] = str(form.get("load", ""))
        if kind == "ARRIVED":
            data["location"] = str(form.get("location", ""))
            data["condition"] = str(form.get("condition", ""))
        if kind == "ASSIGNED":
            data["trip"] = str(form.get("trip", ""))
        reason = str(form.get("reason", "")).strip() or None
        request_key = str(form.get("request_key", "")).strip() or None
        conn = db.connect(cfg["db_path"])
        try:
            container = conn.execute(
                "SELECT id FROM containers WHERE number = ?",
                (iso.normalize(number),),
            ).fetchone()
            if container is None:
                return HTMLResponse("Контейнер не найден", status_code=404)
            try:
                with db.operation(conn):
                    events.append(
                        conn,
                        container["id"],
                        kind,
                        occurred_at,
                        user["id"],
                        data,
                        reason=reason,
                        request_key=request_key,
                    )
            except events.KeyConflictError:
                return render_card(
                    request, user, number,
                    error=messages.refusal_duplicate_key(iso.normalize(number)),
                    status_code=409,
                )
            except events.EventError as exc:
                return render_card(
                    request, user, number,
                    error=messages.refusal_from_error(
                        str(exc), number=iso.normalize(number)
                    ),
                )
        finally:
            conn.close()
        return RedirectResponse(
            f"/containers/{iso.normalize(number)}?ok={kind}", status_code=303
        )

    @app.post("/containers/bulk", response_class=HTMLResponse)
    async def containers_bulk(request: Request):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "dispatcher"):
            return HTMLResponse(
                messages.forbidden(
                    "групповые операции на доске (рейс, прибытие)",
                    ("dispatcher",),
                ),
                status_code=403,
            )
        form = await request.form()
        if not auth.check_csrf(user, form.get("csrf")):
            return HTMLResponse("Неверный CSRF-токен", status_code=403)
        action = str(form.get("action", ""))
        if action not in ("assign", "arrived"):
            return HTMLResponse("Неизвестная групповая операция", status_code=400)
        token = str(form.get("bulk_token", "")).strip()
        numbers = [
            iso.normalize(str(value))
            for value in form.getlist("number")
            if str(value).strip()
        ]
        if not numbers:
            return RedirectResponse(
                "/?"
                + urlencode(
                    {"bulk_saved": 0, "bulk_failed": 0, "bulk_errors": "не выбрано ни одного контейнера"}
                ),
                status_code=303,
            )
        try:
            occurred_at = msk_to_utc(str(form.get("occurred_at", "")))
        except ValueError:
            return HTMLResponse(
                "Неверное время события: укажите дату и время по Москве.",
                status_code=400,
            )
        if action == "assign":
            kind = "ASSIGNED"
            data = {"trip": str(form.get("trip", ""))}
        else:
            kind = "ARRIVED"
            data = {
                "location": str(form.get("location", "")),
                "load": str(form.get("load", "")),
                "condition": str(form.get("condition", "")),
            }
        reason = str(form.get("reason", "")).strip() or None
        saved = 0
        rejected: list[str] = []
        conn = db.connect(cfg["db_path"])
        try:
            for number in numbers:
                container = conn.execute(
                    "SELECT id FROM containers WHERE number = ?", (number,)
                ).fetchone()
                if container is None:
                    rejected.append(f"{number}: контейнер не найден")
                    continue
                request_key = f"bulk-{token}-{number}" if token else None
                try:
                    with db.operation(conn):
                        events.append(
                            conn,
                            container["id"],
                            kind,
                            occurred_at,
                            user["id"],
                            data,
                            reason=reason,
                            request_key=request_key,
                        )
                except events.KeyConflictError:
                    rejected.append(f"{number}: ключ операции уже использован с другими данными")
                except events.EventError as exc:
                    rejected.append(f"{number}: {exc}")
                else:
                    saved += 1
        finally:
            conn.close()
        params = {"bulk_saved": saved, "bulk_failed": len(rejected)}
        if rejected:
            params["bulk_errors"] = "; ".join(rejected)
        return RedirectResponse("/?" + urlencode(params), status_code=303)

    @app.post("/containers/{number}/rent", response_class=HTMLResponse)
    async def container_rent(request: Request, number: str):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "manager"):
            return HTMLResponse(
                messages.forbidden("выдача и возврат аренды", ("manager",)),
                status_code=403,
            )
        form = await request.form()
        if not auth.check_csrf(user, form.get("csrf")):
            return HTMLResponse("Неверный CSRF-токен", status_code=403)
        action = str(form.get("action", ""))
        if action not in ("issue", "return"):
            return HTMLResponse("Неизвестная операция аренды", status_code=400)
        try:
            occurred_at = msk_to_utc(str(form.get("occurred_at", "")))
        except ValueError:
            return render_card(
                request, user, number,
                error=messages.refusal_from_error(
                    "Неверное время события: укажите дату и время по Москве.",
                    number=iso.normalize(number),
                ),
            )
        try:
            expected_date = ""
            if action == "issue":
                kind = "ISSUED"
                try:
                    free_days = int(str(form.get("free_days", "")))
                    if free_days > events.MAX_FREE_DAYS:
                        raise events.EventError(
                            "бесплатные дни: не больше 3650"
                        )
                except ValueError:
                    raise events.EventError("бесплатные дни: нужно целое число")
                expected_date = str(form.get("expected_date", "")).strip()
                if expected_date:
                    try:
                        parsed = datetime.strptime(expected_date, "%Y-%m-%d").date()
                        if parsed.isoformat() != expected_date:
                            raise ValueError
                    except ValueError:
                        raise events.EventError(
                            "ожидаемая дата возврата: формат ГГГГ-ММ-ДД"
                        )
                data = {
                    "tenant": str(form.get("tenant", "")),
                    "rate_kop": parse_rate_kop(str(form.get("rate", ""))),
                    "free_days": free_days,
                }
            else:
                kind = "RETURNED"
                data = {
                    "location": str(form.get("location", "")),
                    "load": str(form.get("load", "")),
                }
        except events.EventError as exc:
            return render_card(
                request, user, number,
                error=messages.refusal_from_error(
                    str(exc), number=iso.normalize(number)
                ),
            )
        reason = str(form.get("reason", "")).strip() or None
        request_key = str(form.get("request_key", "")).strip() or None
        conn = db.connect(cfg["db_path"])
        try:
            container = conn.execute(
                "SELECT id FROM containers WHERE number = ?",
                (iso.normalize(number),),
            ).fetchone()
            if container is None:
                return HTMLResponse("Контейнер не найден", status_code=404)
            try:
                with db.operation(conn):
                    previous_issue = None
                    if kind == "ISSUED" and request_key:
                        previous_issue = conn.execute(
                            "SELECT id FROM events WHERE request_key = ?",
                            (request_key,),
                        ).fetchone()
                    saved = events.append(
                        conn,
                        container["id"],
                        kind,
                        occurred_at,
                        user["id"],
                        data,
                        reason=reason,
                        request_key=request_key,
                    )
                    if kind == "ISSUED" and previous_issue is not None:
                        previous_date = conn.execute(
                            "SELECT expected_date FROM rent_expectations"
                            " WHERE issue_event_id = ?",
                            (saved.id,),
                        ).fetchone()
                        if (previous_date["expected_date"] if previous_date else "") != expected_date:
                            raise events.KeyConflictError(
                                "ключ уже использован с другой ожидаемой датой возврата"
                            )
                    elif kind == "ISSUED" and expected_date:
                        billing.save_expectation(conn, saved.id, expected_date)
                    if kind == "RETURNED" and billing.charge_for_return(
                        conn, saved.id
                    ) is None:
                        issue_event = billing.latest_issue(conn, container["id"])
                        billing.record_charge(conn, issue_event, saved)
            except events.KeyConflictError:
                return render_card(
                    request, user, number,
                    error=messages.refusal_duplicate_key(iso.normalize(number)),
                    status_code=409,
                )
            except events.EventError as exc:
                return render_card(
                    request, user, number,
                    error=messages.refusal_from_error(
                        str(exc), number=iso.normalize(number)
                    ),
                )
        finally:
            conn.close()
        return RedirectResponse(
            f"/containers/{iso.normalize(number)}?ok={kind}", status_code=303
        )

    @app.post("/containers/{number}/repair", response_class=HTMLResponse)
    async def container_repair(request: Request, number: str):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "terminal"):
            return HTMLResponse(
                messages.forbidden("осмотр, начало и завершение ремонта", ("terminal",)),
                status_code=403,
            )
        form = await request.form()
        if not auth.check_csrf(user, form.get("csrf")):
            return HTMLResponse("Неверный CSRF-токен", status_code=403)
        action = str(form.get("action", ""))
        if action not in ("start", "finish"):
            return HTMLResponse("Неизвестная операция ремонта", status_code=400)
        try:
            occurred_at = msk_to_utc(str(form.get("occurred_at", "")))
        except ValueError:
            return render_card(
                request, user, number,
                error=messages.refusal_from_error(
                    "Неверное время события: укажите дату и время по Москве.",
                    number=iso.normalize(number),
                ),
            )
        try:
            cost_kop = None
            contractor = None
            if action == "start":
                contractor = str(form.get("contractor", "")).strip()
                if not contractor:
                    raise events.EventError("нужен подрядчик")
            else:
                cost_kop = repairs.parse_cost_kop(str(form.get("cost", "")))
        except events.EventError as exc:
            return render_card(
                request, user, number,
                error=messages.refusal_from_error(
                    str(exc), number=iso.normalize(number)
                ),
            )
        reason = str(form.get("reason", "")).strip() or None
        request_key = str(form.get("request_key", "")).strip() or None
        conn = db.connect(cfg["db_path"])
        try:
            container = conn.execute(
                "SELECT id FROM containers WHERE number = ?",
                (iso.normalize(number),),
            ).fetchone()
            if container is None:
                return HTMLResponse("Контейнер не найден", status_code=404)
            try:
                with db.operation(conn):
                    if action == "start":
                        repairs.start_repair(
                            conn,
                            container["id"],
                            occurred_at,
                            user["id"],
                            contractor,
                            reason=reason,
                            request_key=request_key,
                        )
                    else:
                        repairs.finish_repair(
                            conn,
                            container["id"],
                            occurred_at,
                            user["id"],
                            cost_kop,
                            reason=reason,
                            request_key=request_key,
                        )
            except events.KeyConflictError:
                return render_card(
                    request, user, number,
                    error=messages.refusal_duplicate_key(iso.normalize(number)),
                    status_code=409,
                )
            except events.EventError as exc:
                return render_card(
                    request, user, number,
                    error=messages.refusal_from_error(
                        str(exc), number=iso.normalize(number)
                    ),
                )
        finally:
            conn.close()
        return RedirectResponse(
            f"/containers/{iso.normalize(number)}?ok=REPAIR", status_code=303
        )

    def render_inspection(request, user, number, error=None):
        conn = db.connect(cfg["db_path"])
        try:
            container = conn.execute(
                "SELECT id, number, type FROM containers WHERE number = ?",
                (iso.normalize(number),),
            ).fetchone()
            if container is None:
                return HTMLResponse("Контейнер не найден", status_code=404)
            rows = conn.execute(
                "SELECT i.id, i.description, i.photo_key, e.occurred_at,"
                " json_extract(e.payload_json, '$.damaged') AS damaged"
                " FROM inspections i JOIN events e ON e.id = i.event_id"
                " WHERE e.container_id = ? ORDER BY e.occurred_at, e.id",
                (container["id"],),
            ).fetchall()
        finally:
            conn.close()
        items = [
            {
                "id": r["id"],
                "at": to_msk(r["occurred_at"]),
                "description": r["description"],
                "photo_key": r["photo_key"],
                "damaged": bool(r["damaged"]),
            }
            for r in rows
        ]
        return templates.TemplateResponse(
            request,
            "inspection.html",
            {
                "user": user,
                "csrf": user["csrf"],
                "container": container,
                "inspections": items,
                "msg": messages,
                "error": error,
                "request_key": secrets.token_urlsafe(16),
            },
        )

    @app.get("/containers/{number}/inspection", response_class=HTMLResponse)
    def inspection_form(request: Request, number: str):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "terminal", "dispatcher"):
            return HTMLResponse(
                messages.forbidden("просмотр осмотров и фото", ("terminal", "dispatcher")),
                status_code=403,
            )
        return render_inspection(request, user, number)

    @app.post("/containers/{number}/inspection", response_class=HTMLResponse)
    async def inspection_post(request: Request, number: str):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "terminal"):
            return HTMLResponse(
                messages.forbidden("осмотр, начало и завершение ремонта", ("terminal",)),
                status_code=403,
            )
        form = await request.form()
        if not auth.check_csrf(user, form.get("csrf")):
            return HTMLResponse("Неверный CSRF-токен", status_code=403)
        try:
            occurred_at = msk_to_utc(str(form.get("occurred_at", "")))
        except ValueError:
            return render_inspection(
                request, user, number, error="Неверное время события"
            )
        description = str(form.get("description", "")).strip()
        damaged = str(form.get("damaged", "")) in ("on", "true", "1")
        reason = str(form.get("reason", "")).strip() or None
        request_key = str(form.get("request_key", "")).strip() or None
        if request_key:
            conn = db.connect(cfg["db_path"])
            try:
                container = conn.execute(
                    "SELECT id FROM containers WHERE number = ?",
                    (iso.normalize(number),),
                ).fetchone()
                if container is None:
                    return HTMLResponse("Контейнер не найден", status_code=404)
                try:
                    with db.operation(conn):
                        previous = events.replay(
                            conn, container["id"], "INSPECTED", occurred_at,
                            {"description": description, "damaged": damaged},
                            request_key, reason=reason,
                        )
                except events.KeyConflictError:
                    return HTMLResponse(
                        messages.refusal_page(
                            messages.refusal_duplicate_key(iso.normalize(number))
                        ),
                        status_code=409,
                    )
                except events.EventError as exc:
                    return render_inspection(request, user, number, error=str(exc))
            finally:
                conn.close()
            if previous is not None:
                return RedirectResponse(
                    f"/containers/{iso.normalize(number)}?ok=INSPECTED",
                    status_code=303,
                )
        photo = form.get("photo")
        has_photo = hasattr(photo, "filename") and bool(photo.filename)
        if damaged and not description:
            return render_inspection(
                request, user, number, error="нужно описание дефекта"
            )
        if damaged and not has_photo:
            return render_inspection(
                request, user, number, error="к дефекту нужно приложить фото"
            )
        stored_key = None
        digest = None
        if has_photo:
            try:
                photos.check_declared_type(photo.content_type, photo.filename)
            except photos.PhotoError as exc:
                return render_inspection(request, user, number, error=str(exc))
            raw = await photo.read(photos.MAX_BYTES + 1)
            try:
                stored_key, digest = photos.store_photo(
                    raw, cfg["photos_dir"], photo.filename
                )
            except photos.PhotoError as exc:
                return render_inspection(request, user, number, error=str(exc))
        conn = db.connect(cfg["db_path"])
        try:
            container = conn.execute(
                "SELECT id FROM containers WHERE number = ?",
                (iso.normalize(number),),
            ).fetchone()
            if container is None:
                photos.drop_photo(cfg["photos_dir"], stored_key)
                return HTMLResponse("Контейнер не найден", status_code=404)
            try:
                with db.operation(conn):
                    saved = events.append(
                        conn,
                        container["id"],
                        "INSPECTED",
                        occurred_at,
                        user["id"],
                        {"description": description, "damaged": damaged},
                        reason=reason,
                        request_key=request_key,
                    )
                    linked = conn.execute(
                        "SELECT id FROM inspections WHERE event_id = ?",
                        (saved.id,),
                    ).fetchone()
                    if linked is None:
                        conn.execute(
                            "INSERT INTO inspections"
                            " (event_id, description, photo_key, sha256)"
                            " VALUES (?, ?, ?, ?)",
                            (saved.id, description, stored_key, digest),
                        )
                        stored_key = None
            except events.KeyConflictError:
                photos.drop_photo(cfg["photos_dir"], stored_key)
                return HTMLResponse(
                    messages.refusal_page(
                        messages.refusal_duplicate_key(iso.normalize(number))
                    ),
                    status_code=409,
                )
            except events.EventError as exc:
                photos.drop_photo(cfg["photos_dir"], stored_key)
                return render_inspection(
                    request, user, number,
                    error=messages.refusal_from_error(
                        str(exc), number=iso.normalize(number)
                    ).reason,
                )
            except Exception:
                photos.drop_photo(cfg["photos_dir"], stored_key)
                raise
        finally:
            conn.close()
        photos.drop_photo(cfg["photos_dir"], stored_key)
        return RedirectResponse(
            f"/containers/{iso.normalize(number)}?ok=INSPECTED", status_code=303
        )

    @app.get("/containers/{number}/photos/{photo_id}", response_class=HTMLResponse)
    def photo_page(request: Request, number: str, photo_id: int):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "terminal", "dispatcher"):
            return HTMLResponse(
                messages.forbidden("просмотр осмотров и фото", ("terminal", "dispatcher")),
                status_code=403,
            )
        conn = db.connect(cfg["db_path"])
        try:
            container = conn.execute(
                "SELECT id, number FROM containers WHERE number = ?",
                (iso.normalize(number),),
            ).fetchone()
            if container is None:
                return HTMLResponse("Контейнер не найден", status_code=404)
            row = conn.execute(
                "SELECT i.id, i.description, i.photo_key, e.occurred_at, u.login"
                " FROM inspections i"
                " JOIN events e ON e.id = i.event_id"
                " JOIN users u ON u.id = e.actor_id"
                " WHERE i.id = ? AND e.container_id = ?",
                (photo_id, container["id"]),
            ).fetchone()
        finally:
            conn.close()
        if row is None or not row["photo_key"]:
            return HTMLResponse("Фото не найдено", status_code=404)
        return templates.TemplateResponse(
            request,
            "photo.html",
            {
                "user": user,
                "csrf": user["csrf"],
                "container": container,
                "photo": {
                    "id": row["id"],
                    "key": row["photo_key"],
                    "description": row["description"],
                    "at": to_msk(row["occurred_at"]),
                    "author": row["login"],
                },
                "msg": messages,
            },
        )

    @app.get("/photos/{key}")
    def photo_file(request: Request, key: str):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "terminal", "dispatcher"):
            return HTMLResponse(
                messages.forbidden("просмотр осмотров и фото", ("terminal", "dispatcher")),
                status_code=403,
            )
        if not photos.KEY_RE.match(key):
            return HTMLResponse("Фото не найдено", status_code=404)
        conn = db.connect(cfg["db_path"])
        try:
            row = conn.execute(
                "SELECT id FROM inspections WHERE photo_key = ?", (key,)
            ).fetchone()
        finally:
            conn.close()
        path = cfg["photos_dir"] / key
        if row is None or not path.is_file():
            return HTMLResponse("Фото не найдено", status_code=404)
        return FileResponse(path, media_type="image/jpeg")

    @app.get("/import", response_class=HTMLResponse)
    def import_page(request: Request):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "dispatcher"):
            return HTMLResponse(
                messages.forbidden("импорт реестра и книги оборудования", ("dispatcher",)),
                status_code=403,
            )
        return templates.TemplateResponse(
            request,
            "import.html",
            {"user": user, "csrf": user["csrf"], "msg": messages},
        )

    @app.get("/import/example")
    def import_example(request: Request):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "dispatcher"):
            return HTMLResponse(
                messages.forbidden("импорт реестра и книги оборудования", ("dispatcher",)),
                status_code=403,
            )
        path = BASE_DIR.parent / "fixtures" / "demo.xlsx"
        if not path.is_file():
            return HTMLResponse("Пример не найден", status_code=404)
        return FileResponse(
            path,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            filename="demo.xlsx",
        )

    @app.get("/import/example-events")
    def import_example_events(request: Request):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "dispatcher"):
            return HTMLResponse(
                messages.forbidden("импорт реестра и книги оборудования", ("dispatcher",)),
                status_code=403,
            )
        return Response(
            imports.sample_events_bytes(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="events-demo.xlsx"'},
        )

    @app.post("/imports/preview", response_class=HTMLResponse)
    async def imports_preview(
        request: Request,
        csrf: str = Form(...),
        profile: str = Form("auto"),
        file: UploadFile = File(...),
    ):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "dispatcher"):
            return HTMLResponse(
                messages.forbidden("импорт реестра и книги оборудования", ("dispatcher",)),
                status_code=403,
            )
        if not auth.check_csrf(user, csrf):
            return HTMLResponse("Неверный CSRF-токен", status_code=403)
        if profile not in (
            imports.PROFILE_AUTO,
            imports.PROFILE_REGISTRY,
            imports.PROFILE_BOOK,
            imports.PROFILE_EQUIPMENT,
            imports.PROFILE_EVENTS,
        ):
            return HTMLResponse("Неизвестный профиль импорта", status_code=400)
        if not (file.filename or "").lower().endswith(".xlsx"):
            return HTMLResponse(
                "Принимаются только файлы XLSX", status_code=400
            )
        data = await file.read(imports.MAX_FILE_BYTES + 1)
        try:
            if profile == imports.PROFILE_AUTO:
                profile = imports.detect_profile(data)
            if profile == imports.PROFILE_EVENTS:
                rows = imports.parse_events(data)
            elif profile == imports.PROFILE_BOOK:
                rows = imports.parse_book(data)
            elif profile == imports.PROFILE_EQUIPMENT:
                rows = imports.parse_equipment(data)
            else:
                rows = imports.parse_registry(data)
        except imports.ImportError400 as exc:
            return HTMLResponse(f"Файл отклонён: {exc}", status_code=400)
        conn = db.connect(cfg["db_path"])
        try:
            with db.operation(conn):
                if profile == imports.PROFILE_EVENTS:
                    import_id = imports.save_event_import(
                        conn, data, rows, user["id"]
                    )
                else:
                    import_id = imports.save_import(
                        conn, data, rows, user["id"], profile=profile
                    )
        finally:
            conn.close()
        return RedirectResponse(f"/imports/{import_id}", status_code=303)

    @app.post("/imports/sample", response_class=HTMLResponse)
    async def imports_sample(request: Request, csrf: str = Form(...)):
        """Пример реестра из памяти через обычный предпросмотр, без файла на диске."""
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "dispatcher"):
            return HTMLResponse(
                messages.forbidden("импорт реестра и книги оборудования", ("dispatcher",)),
                status_code=403,
            )
        if not auth.check_csrf(user, csrf):
            return HTMLResponse("Неверный CSRF-токен", status_code=403)
        data = imports.sample_registry_bytes()
        rows = imports.parse_registry(data)
        conn = db.connect(cfg["db_path"])
        try:
            with db.operation(conn):
                import_id = imports.save_import(conn, data, rows, user["id"])
        finally:
            conn.close()
        return RedirectResponse(f"/imports/{import_id}", status_code=303)

    @app.get("/imports/{import_id}", response_class=HTMLResponse)
    def imports_show(
        request: Request, import_id: int, created: int | None = None,
        q: str = "", result: str = "", page: int = 1,
    ):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "dispatcher"):
            return HTMLResponse(
                messages.forbidden("импорт реестра и книги оборудования", ("dispatcher",)),
                status_code=403,
            )
        conn = db.connect(cfg["db_path"])
        try:
            imp = conn.execute(
                "SELECT state, profile, actor_id FROM imports WHERE id = ?", (import_id,)
            ).fetchone()
            if imp is None:
                return HTMLResponse("Пакет не найден", status_code=404)
            if imp["actor_id"] != user["id"]:
                return HTMLResponse(
                    "Пакет принадлежит другому пользователю", status_code=403
                )
            if imp["profile"] == imports.PROFILE_EVENTS:
                shown = imports.read_event_rows(conn, import_id)
            else:
                shown = imports.read_rows(conn, import_id)
        finally:
            conn.close()
        for row in shown:
            if row["result"] == "CHECK_DIGIT" and "expected_digit" in row:
                row["reason"] = messages.check_digit_reason(row["expected_digit"])
        total_rows = len(shown)
        result_options = sorted({row["result"] for row in shown})
        needle = q.strip().lower()
        if needle:
            shown = [
                row for row in shown
                if needle in " ".join(
                    str(row[key] or "") for key in ("sheet", "raw", "normalized")
                ).lower()
            ]
        if result:
            shown = [row for row in shown if row["result"] == result]
        page = max(page, 1)
        filtered_total = len(shown)
        page_size = imports.page_size_for(request.headers.get("user-agent"))
        start = page_size * (page - 1)
        page_rows = shown[start:start + page_size]

        def import_page_url(page_number):
            params = {"q": q, "result": result, "page": page_number}
            return f"/imports/{import_id}?" + urlencode(
                {key: value for key, value in params.items() if value}
            )

        return templates.TemplateResponse(
            request,
            "import_preview.html",
            {
                "user": user,
                "csrf": user["csrf"],
                "import_id": import_id,
                "msg": messages,
                "rows": page_rows,
                "profile": imp["profile"],
                "confirmed": imp["state"] == "confirmed",
                "created": created,
                "q": q,
                "selected_result": result,
                "result_options": result_options,
                "total_rows": total_rows,
                "filtered_total": filtered_total,
                "page": page,
                "has_previous": page > 1,
                "has_next": start + page_size < filtered_total,
                "import_page_url": import_page_url,
            },
        )

    @app.post("/imports/{import_id}/confirm", response_class=HTMLResponse)
    async def imports_confirm(request: Request, import_id: int, csrf: str = Form(...)):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "dispatcher"):
            return HTMLResponse(
                messages.forbidden("импорт реестра и книги оборудования", ("dispatcher",)),
                status_code=403,
            )
        if not auth.check_csrf(user, csrf):
            return HTMLResponse("Неверный CSRF-токен", status_code=403)
        conn = db.connect(cfg["db_path"])
        try:
            try:
                with db.operation(conn):
                    profile = conn.execute(
                        "SELECT profile FROM imports WHERE id = ?", (import_id,)
                    ).fetchone()
                    if profile is not None and profile["profile"] == imports.PROFILE_EVENTS:
                        created = imports.confirm_event_import(
                            conn, import_id, user["id"]
                        )
                    else:
                        created = imports.confirm_import(
                            conn, import_id, user["id"]
                        )
            except imports.ImportError400 as exc:
                status = 404 if str(exc) == "Пакет не найден" else 400
                return HTMLResponse(str(exc), status_code=status)
            except PermissionError:
                return HTMLResponse("Пакет принадлежит другому пользователю", status_code=403)
        finally:
            conn.close()
        return RedirectResponse(
            f"/imports/{import_id}?created={created}", status_code=303
        )

    @app.post("/mock/fresh/invoices")
    async def mock_fresh_create(request: Request):
        user = current_user(request)
        if user is None:
            return JSONResponse({"error": "требуется вход"}, status_code=401)
        if require_role(user, "accountant"):
            return JSONResponse({"error": "доступ запрещён"}, status_code=403)
        if not auth.check_csrf(user, request.headers.get("x-csrf-token")):
            return JSONResponse({"error": "неверный CSRF-токен"}, status_code=403)
        key = request.headers.get("idempotency-key", "").strip()
        if not key:
            return JSONResponse(
                {"error": "нужен заголовок Idempotency-Key"}, status_code=400
            )
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": "нужен JSON"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "нужен JSON-объект"}, status_code=400)
        conn = db.connect(cfg["db_path"])
        try:
            with db.operation(conn):
                result, status = fresh.create_invoice(conn, key, body)
        except fresh.FreshError as exc:
            return JSONResponse({"error": str(exc)}, status_code=exc.status)
        finally:
            conn.close()
        return JSONResponse(result, status_code=status)

    @app.get("/mock/fresh/invoices/{number}")
    def mock_fresh_status(request: Request, number: str):
        user = current_user(request)
        if user is None:
            return JSONResponse({"error": "требуется вход"}, status_code=401)
        if require_role(user, "accountant"):
            return JSONResponse({"error": "доступ запрещён"}, status_code=403)
        conn = db.connect(cfg["db_path"])
        try:
            result = fresh.get_invoice(conn, number)
        finally:
            conn.close()
        if result is None:
            return JSONResponse({"error": "счёт не найден"}, status_code=404)
        return JSONResponse(result)

    return app


app = create_app()
