import os
from pathlib import Path

from fastapi import FastAPI


def create_app(config: dict | None = None) -> FastAPI:
    cfg = {
        "env": os.environ.get("APP_ENV", "demo"),
        "data_dir": Path(os.environ.get("APP_DATA_DIR", "var")),
    }
    if config:
        cfg.update(config)
    cfg["data_dir"] = Path(cfg["data_dir"])
    cfg["data_dir"].mkdir(parents=True, exist_ok=True)

    app = FastAPI(title="Где мой контейнер?")
    app.state.config = cfg

    @app.get("/health")
    def health():
        return {"ok": True}

    return app


app = create_app()
