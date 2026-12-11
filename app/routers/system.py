from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse

router = APIRouter()
WORKER = Path(__file__).resolve().parents[1] / "static" / "service-worker.js"


@router.get("/manifest.json", include_in_schema=False)
def manifest() -> JSONResponse:
    return JSONResponse(
        {
            "id": "/",
            "name": "Home OS",
            "short_name": "Home OS",
            "description": "Рецепты, покупки, бюджет и домашние планы",
            "lang": "ru",
            "start_url": "/today",
            "scope": "/",
            "display": "standalone",
            "orientation": "any",
            "background_color": "#f6f7f9",
            "theme_color": "#f6f7f9",
            "icons": [
                {"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
            ],
            "shortcuts": [
                {"name": "Покупки", "url": "/shopping"},
                {"name": "Планировщик", "url": "/planner"},
                {"name": "Траты", "url": "/expenses"},
            ],
        },
        media_type="application/manifest+json",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/service-worker.js", include_in_schema=False)
def service_worker() -> FileResponse:
    return FileResponse(
        WORKER,
        media_type="application/javascript",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )
