# 输入为受保护的进程环境与当次外发许可。
# 输出为固定目的地、文本保护与持久费用预留。
# 位置为百炼请求的本机发送边界。
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from uuid import uuid4

EMBED = "qwen3.7-text-embedding"
RANK = "qwen3.7-text-rerank"
CHAT = "qwen3.7-flash"
INDEX = "r02-bailian-1024-sparse-v1"


class Problem(Exception):
    """只向页面返回固定说明，禁止拼入上游报文、密钥或本机路径。"""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def check(condition, message="百炼响应不符合接口约定，本次请求已停止。", status=502):
    if not condition:
        raise Problem(message, status)


遮蔽 = re.compile(
    r"(?i)(?:https?://|www\.)[^\s\]）)<>]+|[\w.+-]{1,128}@[\w.-]{1,254}\.\w+|(?:\d[ -]?){11,}"
)
拒绝 = re.compile(
    r"(?i)sk-[\w.-]{10,}|bearer\s+\S+|身份证|收货地址|订单号|验证码|"
    r"(?<!\w)[a-f\d]{32,}(?!\w)|[a-z]:[\\/]|(?:^|\s)(?:author|posted by|written by)\s*:|"
    r"(?<!\w)/(?:Users|home|root|etc|var|mnt)/|\\\\[^\\]+\\|(?:api[_-]?key|password|token)\s*[:=]"
)


def protect(text, *, exact=False):
    masked = 遮蔽.sub("[已隐去]", text)
    if (
        拒绝.search(masked)
        or (exact and masked != text)
        or re.search(r"(?i)sk-[\w.-]{10,}", text)
    ):
        raise Problem(
            "检测到敏感信息或链接，请移除后再试。历史中有此类信息时请新建会话。"
        )
    return masked


def today():
    return datetime.now(timezone(timedelta(hours=8))).date().isoformat()


def amount(name, scale):
    raw = os.getenv(name, "").strip()
    try:
        if not re.fullmatch(r"\d{1,7}(?:\.\d{1,9})?", raw):
            raise ValueError
        value = Decimal(raw)
        if (
            not value.is_finite()
            or not 0 < value <= 1_000_000
            or value * scale != int(value * scale)
        ):
            raise ValueError
        return int(value * scale)
    except (ValueError, InvalidOperation, OverflowError):
        raise Problem("请在服务器配置有效的累计预算和四项百炼最高单价。", 503) from None


@dataclass(frozen=True, repr=False)
class Settings:
    key: str = field(repr=False)
    base: str
    native: str
    date: str
    budget: int
    prices: dict

    @classmethod
    def load(cls):
        key = os.getenv("OPENAI_API_KEY", "").strip()
        workspace = os.getenv("BAILIAN_WORKSPACE_ID", "").strip()
        base = os.getenv("OPENAI_BASE_URL", "").strip().rstrip("/")
        check(
            re.fullmatch(r"sk-[A-Za-z0-9._-]{10,}", key),
            "请在服务器配置百炼 API 密钥。",
            503,
        )
        check(
            re.fullmatch(r"[a-z0-9][a-z0-9-]{0,61}[a-z0-9]", workspace),
            "请在服务器配置北京业务空间 ID。",
            503,
        )
        native = f"https://{workspace}.cn-beijing.maas.aliyuncs.com"
        check(
            base
            in tuple(
                host + "/compatible-mode/v1"
                for host in ("https://dashscope.aliyuncs.com", native)
            ),
            "请使用百炼北京兼容接口地址。",
            503,
        )
        check(
            os.getenv("R02_MODE", "bailian") == "bailian"
            and os.getenv("R02_ALLOW_BAILIAN") == "1",
            "服务器尚未授权百炼外发和计费。",
            503,
        )
        date = os.getenv("R02_PRICE_DATE", "")
        check(date == today(), "请在服务器核对并确认当日百炼最高单价。", 503)
        # 每百万 token 的元数乘以 1000 即每 token 的纳元数。
        prices = {
            EMBED: (amount("R02_EMBED_RATE", 1000), 0),
            RANK: (amount("R02_RERANK_RATE", 1000), 0),
            CHAT: (amount("R02_INPUT_RATE", 1000), amount("R02_OUTPUT_RATE", 1000)),
        }
        return cls(key, base, native, date, amount("R02_BUDGET_CNY", 10**9), prices)


def charge_state(cx):
    return cx.execute("""
        SELECT COALESCE(sum(cost),0) AS total, bool_or(state='pending') AS blocked
        FROM shop_r02_cloud.charges
    """).fetchone()


def reserve(settings, model, n):
    from .db import connect

    check(settings.date == today(), "已跨日，请重新确认费率。", 503)
    # 不把本机分词计数当成计费上界，聊天仍按完整窗口兜底。
    inputs, outputs = {
        EMBED: (131072 * n, 0),
        RANK: (65536 * n, 0),
        CHAT: (1000000, 131072),
    }[model]
    a, b = settings.prices[model]
    ceiling = inputs * a + outputs * b
    key = uuid4()
    with connect() as cx:
        cx.execute("SELECT pg_advisory_xact_lock(81760201)")
        state = charge_state(cx)
        check(not state["blocked"], "上一笔用量待确认，请稍后重试或由管理员核账。", 409)
        check(
            state["total"] + ceiling <= settings.budget,
            "本机预算不足以预留本次请求，已停止发送。",
            409,
        )
        cx.execute(
            "INSERT INTO shop_r02_cloud.charges(id,model,cost) VALUES (%s,%s,%s)",
            (key, model, ceiling),
        )
    return key, inputs, outputs


def settle(settings, reservation, model, usage):
    from .db import connect

    key, bound_in, bound_out = reservation
    check(isinstance(usage, dict))
    total = usage.get("total_tokens")
    check(type(total) is int and total > 0)
    used_in, used_out = total, 0
    if model == CHAT:
        used_in, used_out = usage.get("prompt_tokens"), usage.get("completion_tokens")
        check(
            type(used_in) is int
            and type(used_out) is int
            and used_in + used_out == total
        )
    check(0 < used_in <= bound_in and 0 <= used_out <= bound_out)
    a, b = settings.prices[model]
    with connect() as cx:
        row = cx.execute(
            """UPDATE shop_r02_cloud.charges SET cost=%s, state='measured'
                            WHERE id=%s AND state='pending' RETURNING id""",
            (used_in * a + used_out * b, key),
        ).fetchone()
        check(row is not None)
