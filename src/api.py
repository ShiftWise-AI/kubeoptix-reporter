import asyncio
from urllib.parse import quote

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response

from src.pdf_report.models import RenderRequest
from src.pdf_report.renderer import render_pdf


app = FastAPI(title="kubeoptix-reporter")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/render", response_class=Response)
async def render(request: RenderRequest) -> Response:
    try:
        result = await asyncio.to_thread(render_pdf, request)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    filename = quote(result.filename)
    return Response(
        content=result.content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )
