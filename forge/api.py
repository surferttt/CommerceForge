# 输入为同源页面提交的本机文本资料和问题。
# 输出为资料状态、流式回答与逐轮引用。
# 位置为本机 HTTP 接口与独立前端。
import json
from typing import Literal

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from . import VERSION
from .answer import safe_events
from .bailian import Bailian
from .db import ROOT, connect, ingest, library
from .features import tokenizer
from .policy import INDEX, Problem, Settings, charge_state, check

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


@app.exception_handler(Problem)
async def controlled(request, exc):
    return error(str(exc), exc.status)


def provider(consent):
    settings = Settings.load()
    tokenizer()
    check(
        consent is True,
        "此操作会向百炼发送资料或问题并可能计费，请先授权本次调用。",
        403,
    )
    return Bailian(settings)


class Document(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    consent: bool = Field(default=False, strict=True)
    brand: str = Field(default="", max_length=80)
    model: str = Field(default="", max_length=80)
    category: str = Field(default="", max_length=80)
    product: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=100)
    content: str = Field(min_length=1, max_length=150000)


class RequestTurn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    consent: bool = Field(default=False, strict=True)
    session_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,96}$")
    query: str = Field(min_length=1, max_length=4096)
    arm: Literal["R02"] = "R02"
    top_k: Literal[5] = 5
    stream: bool = True


@app.get("/")
def index():
    return FileResponse(web / "index.html")


@app.get("/health")
def health():
    docs = library()
    reason = ""
    try:
        settings = Settings.load()
        tokenizer()
        with connect() as cx:
            state = charge_state(cx)
        check(
            not state["blocked"],
            "存在进行中或待核对的百炼用量，请稍后刷新或联系管理员。",
            409,
        )
        check(state["total"] < settings.budget, "本机预算已用完。", 409)
    except Problem as exc:
        reason = str(exc)
    return {
        "arm": "R02",
        "mode": "bailian",
        "ready": not reason,
        "reason": reason,
        "index_version": INDEX,
        "documents": len(docs),
        "chunks": sum(d["chunks"] for d in docs),
    }


@app.get("/documents")
def documents():
    return library()


@app.post("/documents")
def add(document: Document):
    try:
        return ingest(
            provider(document.consent), **document.model_dump(exclude={"consent"})
        )
    except (ValueError, IndexError, KeyError, TypeError, AttributeError, OverflowError):
        return error("向量响应异常，未写入资料，请检查用量。", 502)


def event(kind, payload):
    return f"event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def stream(source):
    for name, data in source:
        yield event(name, data)


@app.post("/query")
def query(turn: RequestTurn):
    source = safe_events(provider(turn.consent), turn.session_id, turn.query)
    if turn.stream:
        return StreamingResponse(
            stream(source),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no"},
        )
    for name, data in source:
        if name == "error":
            return error(data["detail"], data["code"])
        if name == "final":
            return data
    return error("缺少问答终态。", 502)


app.mount("/web", StaticFiles(directory=web), name="web")
