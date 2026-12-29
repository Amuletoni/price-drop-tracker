"""Optional local preview FastAPI wrapper serving the v2 cloud dashboard and state.json."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv, set_key
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import notifier
import state_runner

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
DOCS_DIR = BASE_DIR / "docs"
STATE_PATH = Path(os.getenv("STATE_FILE_PATH", str(BASE_DIR / "data" / "state.json")))

app = FastAPI(title="PriceDropTracker ES", version="2.0.0")

if DOCS_DIR.exists():
    app.mount("/docs-static", StaticFiles(directory=str(DOCS_DIR)), name="docs-static")


class SimpleSettingsPayload(BaseModel):
    alert_email_to: str = ""
    resend_api_key: Optional[str] = None


def _env_file_path() -> Path:
    return Path(os.getenv("ENV_FILE_PATH", str(BASE_DIR / ".env")))


@app.get("/", include_in_schema=False)
def serve_dashboard() -> FileResponse:
    index_file = DOCS_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=500, detail="Dashboard frontend missing")
    return FileResponse(str(index_file))


@app.get("/app.js", include_in_schema=False)
def serve_app_js() -> FileResponse:
    js_file = DOCS_DIR / "app.js"
    if not js_file.exists():
        raise HTTPException(status_code=404, detail="app.js missing")
    return FileResponse(str(js_file), media_type="application/javascript")


@app.get("/api/state")
def get_state() -> dict[str, Any]:
    return state_runner.load_state(STATE_PATH)


@app.put("/api/state")
def put_state(payload: dict[str, Any]) -> dict[str, Any]:
    state_runner.save_state(payload, STATE_PATH)
    return state_runner.load_state(STATE_PATH)


@app.post("/api/check-all")
async def check_all() -> dict[str, Any]:
    results = await asyncio.to_thread(state_runner.check_all_products, STATE_PATH, None, True)
    updated = state_runner.apply_results_to_state(results, STATE_PATH)
    return {"results": results, "state": updated}


@app.get("/api/settings")
def get_settings() -> dict[str, Any]:
    return {
        "alert_email_to": os.getenv("ALERT_EMAIL_TO", ""),
        "channels": notifier.get_configured_channels(),
    }


@app.put("/api/settings")
def update_settings(payload: SimpleSettingsPayload) -> dict[str, Any]:
    env_path = _env_file_path()
    env_path.parent.mkdir(parents=True, exist_ok=True)
    if not env_path.exists():
        env_path.write_text("", encoding="utf-8")

    email = payload.alert_email_to.strip()
    set_key(str(env_path), "ALERT_EMAIL_TO", email, quote_mode="never")
    os.environ["ALERT_EMAIL_TO"] = email

    if payload.resend_api_key is not None:
        key = payload.resend_api_key.strip()
        set_key(str(env_path), "RESEND_API_KEY", key, quote_mode="never")
        os.environ["RESEND_API_KEY"] = key

    return {
        "alert_email_to": email,
        "channels": notifier.get_configured_channels(),
    }


@app.post("/api/test-notification")
def test_notification() -> JSONResponse:
    res = notifier.send_test_notification()
    if not res.get("configured"):
        return JSONResponse(status_code=400, content=res)
    return JSONResponse(status_code=200, content=res)


if __name__ == "__main__":
    import uvicorn

    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "8000"))
    uvicorn.run("app:app", host=host, port=port, reload=False)
