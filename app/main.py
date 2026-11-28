"""HTTP-слой. Вся логика — в agent.py / jobs.py, здесь только маршруты."""
from __future__ import annotations

import json
import os

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import agent, files, sandbox
from .config import settings
from .jobs import JobManager
from .llm import make_llm

MAX_TEXT = 200_000

app = FastAPI(title="CounterTest AI backend", version="0.1")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
manager = JobManager(make_llm())


class AnalyzeRequest(BaseModel):
    language: str = Field(..., examples=["cpp"])
    statement: str = Field(..., min_length=1, max_length=MAX_TEXT)
    code: str = Field(..., min_length=1, max_length=MAX_TEXT)


def _job_view(job) -> dict:
    return {"id": job.id, "status": job.status, "result": job.result, "error": job.error}


def _check_language(lang: str) -> None:
    if lang not in sandbox.LANGS:
        raise HTTPException(400, f"Язык «{lang}» не поддерживается. Доступны: {', '.join(sandbox.LANGS)}")


@app.get("/api/health")
def health():
    return {"ok": True, "llm": settings.llm_provider}


@app.get("/api/meta")
def meta():
    """Фронтенд берёт отсюда названия шагов и языки (вместо захардкоженных)."""
    return {"steps": [s.name for s in agent.default_pipeline()], "languages": list(sandbox.LANGS)}


@app.post("/api/jobs", status_code=202)
async def create_job(req: AnalyzeRequest):
    _check_language(req.language)
    job = manager.create(req.language, req.statement, req.code)
    return {"id": job.id}


@app.post("/api/jobs/upload", status_code=202)
async def create_job_upload(
    language: str = Form(...),
    statement_text: str = Form(""), statement_file: UploadFile | None = File(None),
    code_text: str = Form(""), code_file: UploadFile | None = File(None),
):
    """Вариант с файлами (multipart) — для режима «Загрузить файл» во фронтенде."""
    _check_language(language)
    try:
        statement = files.extract_text(statement_file.filename, await statement_file.read()) if statement_file else statement_text
        code = files.extract_text(code_file.filename, await code_file.read()) if code_file else code_text
    except files.FileError as e:
        raise HTTPException(400, str(e))
    if not statement.strip() or not code.strip():
        raise HTTPException(400, "Нужны и условие, и код")
    if len(statement) > MAX_TEXT or len(code) > MAX_TEXT:
        raise HTTPException(413, "Слишком большой текст")
    return {"id": manager.create(language, statement, code).id}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    job = manager.get(job_id)
    if not job:
        raise HTTPException(404, "Задача не найдена")
    return _job_view(job)


@app.get("/api/jobs/{job_id}/test")
def job_test(job_id: str):
    """Полный текст найденного контртеста (для кнопки «Скачать тест»)."""
    job = manager.get(job_id)
    if not job or not job.test_input:
        raise HTTPException(404, "Контртест не найден")
    return PlainTextResponse(job.test_input, headers={"Content-Disposition": 'attachment; filename="countertest.txt"'})


@app.get("/api/jobs/{job_id}/events")
async def job_events(job_id: str):
    """Server-Sent Events: step / log / result / error / cancelled."""
    job = manager.get(job_id)
    if not job:
        raise HTTPException(404, "Задача не найдена")

    async def gen():
        async for idx, ev in manager.stream(job):
            if ev is None:
                yield ": keep-alive\n\n"
            else:
                yield f"id: {idx}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    job = manager.get(job_id)
    if not job:
        raise HTTPException(404, "Задача не найдена")
    manager.cancel(job)
    return {"ok": True}


@app.post("/api/solve")
async def solve(req: AnalyzeRequest):
    """Синхронный вариант «условие + код -> контртест». Удобен, если организаторы
    автопроверки будут дёргать агента напрямую (подправить под их формат)."""
    _check_language(req.language)
    job = await manager.wait(manager.create(req.language, req.statement, req.code))
    if job.status == "error":
        raise HTTPException(422, job.error)
    return job.result


# Необязательно: отдавать фронтенд с этого же сервера (должно идти ПОСЛЕ API-маршрутов)
if settings.frontend_dir and os.path.isdir(settings.frontend_dir):
    app.mount("/", StaticFiles(directory=settings.frontend_dir, html=True), name="frontend")
