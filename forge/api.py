# 输入为同源页面提交的本机文本资料和问题。
# 输出为资料状态、流式回答与逐轮引用。
# 位置为本机 HTTP 接口与独立前端。
import json
import os
from typing import Literal

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from . import VERSION
from .answer import respond
from .db import ROOT, ingest, library

if os.getenv("R02_MODE", "offline") != "offline":
    raise RuntimeError("此版本仅允许离线运行。")

web = ROOT / "web"
app = FastAPI(
    title="掌柜智库", version=VERSION, docs_url=None, redoc_url=None, openapi_url=None
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])


def error(message, code):
    return JSONResponse({"detail": message}, status_code=code)


@app.middleware("http")
async def restrict(request: Request, call_next):
    headers = request.headers
    if request.method == "POST":
        origin = headers.get("origin")
        if origin and origin != "http://" + headers.get("host", ""):
            return error("只接受本站操作。", 403)
        if (
            headers.get("content-type", "").split(";")[0].strip().lower()
            != "application/json"
        ):
            return error("需要 JSON 请求。", 415)
        length = headers.get("content-length", "")
        if not length.isdigit() or len(length) > 7 or int(length) > 1_500_000:
            return error("请求过大或缺少长度。", 413)
    response = await call_next(request)
    response.headers.update(
        {
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
        }
    )
    return response


@app.exception_handler(RequestValidationError)
async def invalid(request, exc):
    return error("请检查请求字段和文字长度。", 422)


@app.exception_handler(psycopg.Error)
async def unavailable(request, exc):
    return error("暂时无法读取资料库，请检查数据库后重试。", 503)


class Document(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    product: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=100)
    content: str = Field(min_length=1, max_length=150000)


class RequestTurn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    session_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,96}$")
    query: str = Field(min_length=1, max_length=512)
    arm: Literal["R02"] = "R02"
    top_k: Literal[5] = 5
    stream: bool = True


@app.get("/")
def index():
    return FileResponse(web / "index.html")


@app.get("/health")
def health():
    docs = library()
    return {
        "arm": "R02",
        "mode": "offline",
        "documents": len(docs),
        "chunks": sum(d["chunks"] for d in docs),
    }


@app.get("/documents")
def documents():
    return library()


@app.post("/documents")
def add(document: Document):
    try:
        return ingest(document.product, document.title, document.content)
    except ValueError as exc:
        return error(str(exc), 400)


def event(kind, payload):
    return f"event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def stream(turn):
    yield event("progress", {"stage": "retrieval"})
    try:
        result = respond(turn.session_id, turn.query)
    except (ValueError, psycopg.Error):
        yield event("error", {"detail": "检索失败，请检查问题和资料库连接。"})
        return
    yield event("decision", {"status": result["status"]})
    content = result["answer"]
    for start in range(0, len(content), 18):
        yield event("delta", {"text": content[start : start + 18]})
    yield event("citations", result["citations"])
    yield event("final", result)


@app.post("/query")
def query(turn: RequestTurn):
    if turn.stream:
        return StreamingResponse(
            stream(turn),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no"},
        )
    try:
        return respond(turn.session_id, turn.query)
    except ValueError as exc:
        return error(str(exc), 400)


app.mount("/web", StaticFiles(directory=web), name="web")
