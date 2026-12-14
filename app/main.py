import os
import sqlite3
from pathlib import Path

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import auth, db, imports, iso

BASE_DIR = Path(__file__).resolve().parent


def create_app(config: dict | None = None) -> FastAPI:
    cfg = {
        "env": os.environ.get("APP_ENV", "demo"),
        "data_dir": Path(os.environ.get("APP_DATA_DIR", "var")),
    }
    if config:
        cfg.update(config)
    cfg["data_dir"] = Path(cfg["data_dir"])
    cfg["data_dir"].mkdir(parents=True, exist_ok=True)
    cfg["db_path"] = Path(cfg.get("db_path", cfg["data_dir"] / "demo.db"))
    db.init_db(cfg["db_path"])

    app = FastAPI(title="Где мой контейнер?")
    app.state.config = cfg
    templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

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
            auth.SESSION_COOKIE, token, httponly=True, samesite="lax"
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
        response.delete_cookie(auth.SESSION_COOKIE)
        return response

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request, q: str | None = None, page: int = 1):
        user = current_user(request)
        if user is None:
            return login_redirect()
        page = max(page, 1)
        norm = iso.normalize(q) if q else ""
        conn = db.connect(cfg["db_path"])
        try:
            where = "WHERE number LIKE ? ESCAPE '\\'" if norm else ""
            pattern = norm.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            params = (pattern,) if norm else ()
            total = conn.execute(
                f"SELECT COUNT(*) FROM containers {where}", params
            ).fetchone()[0]
            rows = conn.execute(
                f"SELECT number, type FROM containers {where}"
                " ORDER BY number LIMIT 50 OFFSET ?",
                params + (imports.PAGE_SIZE * (page - 1),),
            ).fetchall()
        finally:
            conn.close()
        return templates.TemplateResponse(
            request,
            "index.html",
            {
                "containers": rows,
                "user": user,
                "csrf": user["csrf"],
                "q": q or "",
                "page": page,
                "total": total,
                "has_next": imports.PAGE_SIZE * page < total,
            },
        )

    @app.get("/import", response_class=HTMLResponse)
    def import_page(request: Request):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "dispatcher"):
            return HTMLResponse("Доступ запрещён", status_code=403)
        return templates.TemplateResponse(
            request, "import.html", {"user": user, "csrf": user["csrf"]}
        )

    @app.post("/imports/preview", response_class=HTMLResponse)
    async def imports_preview(
        request: Request, csrf: str = Form(...), file: UploadFile = File(...)
    ):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "dispatcher"):
            return HTMLResponse("Доступ запрещён", status_code=403)
        if not auth.check_csrf(user, csrf):
            return HTMLResponse("Неверный CSRF-токен", status_code=403)
        if not (file.filename or "").lower().endswith(".xlsx"):
            return HTMLResponse(
                "Принимаются только файлы XLSX", status_code=400
            )
        data = await file.read(imports.MAX_FILE_BYTES + 1)
        try:
            rows = imports.parse_registry(data)
        except imports.ImportError400 as exc:
            return HTMLResponse(f"Файл отклонён: {exc}", status_code=400)
        conn = db.connect(cfg["db_path"])
        try:
            with db.operation(conn):
                import_id = imports.save_import(conn, data, rows, user["id"])
            shown = imports.read_rows(conn, import_id)
        finally:
            conn.close()
        return templates.TemplateResponse(
            request,
            "import_preview.html",
            {"user": user, "csrf": user["csrf"], "import_id": import_id, "rows": shown},
        )

    @app.post("/imports/{import_id}/confirm", response_class=HTMLResponse)
    async def imports_confirm(request: Request, import_id: int, csrf: str = Form(...)):
        user = current_user(request)
        if user is None:
            return login_redirect()
        if require_role(user, "dispatcher"):
            return HTMLResponse("Доступ запрещён", status_code=403)
        if not auth.check_csrf(user, csrf):
            return HTMLResponse("Неверный CSRF-токен", status_code=403)
        conn = db.connect(cfg["db_path"])
        try:
            try:
                with db.operation(conn):
                    created = imports.confirm_import(conn, import_id, user["id"])
            except imports.ImportError400:
                return HTMLResponse("Пакет не найден", status_code=404)
            except PermissionError:
                return HTMLResponse("Пакет принадлежит другому пользователю", status_code=403)
            shown = imports.read_rows(conn, import_id)
        finally:
            conn.close()
        return templates.TemplateResponse(
            request,
            "import_preview.html",
            {
                "user": user,
                "csrf": user["csrf"],
                "import_id": import_id,
                "rows": shown,
                "confirmed": True,
                "created": created,
            },
        )

    return app


app = create_app()
