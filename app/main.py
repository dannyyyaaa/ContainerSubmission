import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import db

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

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return templates.TemplateResponse(
            request, "index.html", {"containers": []}
        )

    return app


app = create_app()
