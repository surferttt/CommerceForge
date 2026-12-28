# 输入为提问、最近会话中的商品与本机资料。
# 输出为精排片段及可逐条对照的原文摘录。
# 位置为R02 问答流程。
import re
from collections import OrderedDict
from threading import Lock
from time import monotonic

from .db import lookup
from .features import normal, terms

# 仅记忆有引用的最近商品。进程重启即清空，不记录问题和答案。
_recent = OrderedDict()
_guard = Lock()


def prior(session):
    with _guard:
        name, then = _recent.get(session, ("", 0))
        return name if monotonic() - then < 3600 else ""


def remember(session, product):
    with _guard:
        _recent[session] = (product, monotonic())
        _recent.move_to_end(session)
        if len(_recent) > 256:
            _recent.popitem(last=False)


def keywords(text):
    cleaned = re.sub(
        r"请问|请告诉我|这款|这个|它的|是多少|如何|怎么|什么|多久|多少|能否|可以|是否|哪里|哪个|几个|需要",
        " ",
        text,
    )
    return {
        s
        for s in terms(cleaned)
        if s not in set("呢吗啊的了它我么请有多是和用在要会啥")
    }


def respond(session, question):
    # 只对明确承前的问题补商品名，首轮召回后不再改写或补检。
    text = normal(question)
    follow = re.match(r"^(那|它|这款|该款|这个|该产品|还有)", text)
    prefix = prior(session) if follow else ""
    if re.search(r"[a-z]+[-_]?\d", text):
        prefix = ""
    rows, counts = lookup((prefix + " " + text).strip())
    names = {normal(row["product"]) for row in rows}
    explicit = sorted((name for name in names if name in text), key=len, reverse=True)
    product = explicit[0] if explicit else normal(prefix)
    target = keywords(text.replace(product, " ") if product else text)
    models = set(re.findall(r"\b[a-z]+[-_]?\d+[a-z0-9]*", text, re.ASCII))

    def quality(row):
        source = normal(row["product"])
        passage = normal(row["section"] + " " + row["content"])
        title = normal(row["title"])
        if product and source != product:
            return -1
        if models and not any(token in set(terms(source)) for token in models):
            return -1
        interest = target - set(terms(source))
        available = set(terms(passage))
        shared = interest & available
        if not shared:
            return 0

        # 对完整词组加权，避免仅有一个常用字就引用整段。
        def weight(item):
            return 3 if len(item) > 1 else 1

        coverage = sum(map(weight, shared)) / sum(map(weight, interest))
        if (
            not any(len(w) > 1 for w in shared)
            and len(shared) < 2
            and len(interest) > 1
        ):
            return 0
        if coverage < 0.24:
            return 0
        return coverage + 0.15 * len(interest & set(terms(title))) / len(interest)

    ranked = sorted(((quality(r), r) for r in rows), key=lambda pair: -pair[0])
    context = [r for _, r in ranked[:5]]
    best = context[0] if context else None
    status, answer, cited = (
        "abstain",
        "没有找到足以回答的原文。请核对商品名称和问题中的关键词。",
        [],
    )
    if not context:
        answer = "资料库为空，请先导入商品资料。"
    elif len(models) > 1 or (
        len(explicit) > 1 and any(name not in explicit[0] for name in explicit[1:])
    ):
        status, answer = "clarify", "请每次指定一款商品，以便核对原文。"
    elif ranked[0][0] > 0:
        if not product and any(
            score >= ranked[0][0] - 0.03 and other["product_id"] != best["product_id"]
            for score, other in ranked[1:]
        ):
            status, answer = (
                "clarify",
                "有多个商品的资料与问题相关，请补充商品名或型号。",
            )
        else:
            status, answer, cited = "answer", best["content"], [best]
            remember(session, best["product"])
    return {
        "status": status,
        "answer": answer,
        "citations": [r["chunk_id"] for r in cited],
        "product_ids": [r["product_id"] for r in cited],
        "contexts": context,
        "context_ids": [r["chunk_id"] for r in context],
        "retrieved_ids": [row["chunk_id"] for _, row in ranked],
        "trace": {
            "arm": "R02",
            "mode": "offline",
            "routes": counts,
            "rrf_k": 60,
            "rerank_candidates_count": len(rows),
            "top_k": 5,
            "tools_used": 0,
            "paid_calls": 0,
        },
    }
