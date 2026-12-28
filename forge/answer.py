# 输入为授权的本轮原问、服务端会话与本机百炼索引。
# 输出为通过控制头和证据位置校验的增量及终态。
# 位置为R02 主链，无自动补检和模型回退。
import json
from collections import OrderedDict
from threading import Lock
from time import monotonic

from .db import library, lookup
from .features import context
from .policy import INDEX, Problem, check, protect

_recent = OrderedDict()
_guard = Lock()
_busy = set()


def begin(session):
    with _guard:
        check(session not in _busy, "当前会话尚有未完成的提问。", 409)
        previous, updated = _recent.get(session, ([], 0))
        _busy.add(session)
        return previous[-10:] if monotonic() - updated < 3600 else []


def finish(session, history):
    with _guard:
        _busy.discard(session)
        if history:
            _recent[session] = (history[-10:], monotonic())
            _recent.move_to_end(session)
            while len(_recent) > 256:
                _recent.popitem(last=False)


def unique_object(items):
    data = dict(items)
    check(len(data) == len(items), "回答控制头字段重复。")
    return data


def header(buffer, size):
    check(buffer.startswith("{"), "回答缺少控制头。")
    try:
        data, end = json.JSONDecoder(object_pairs_hook=unique_object).raw_decode(buffer)
    except json.JSONDecodeError:
        check(len(buffer) <= 4096, "回答控制头过长。")
        return None
    check(end <= 4096)
    tail = buffer[end:]
    if tail in ("", "\r"):
        return None
    check(
        tail.startswith(("\n", "\r\n"))
        and set(data) == {"status", "refs", "query"}
        and data["query"] == "",
        "回答控制头格式无效。",
    )
    status, refs = data["status"], data["refs"]
    check(status in ("answer", "clarify", "abstain"), "模型请求了未允许的操作。")
    check(
        isinstance(refs, list)
        and all(type(i) is int and 0 <= i < size for i in refs)
        and len(refs) == len(set(refs))
        and (status != "answer" or refs),
        "回答缺少有效引用或引用位置无效。",
    )
    return status, refs, tail.partition("\n")[2]


def generate(client, payload):
    buffer = ""
    validated = False
    stream = client.stream(payload)
    try:
        for delta in stream:
            if not validated:
                buffer += delta
                parsed = header(buffer, len(payload["evidence"]))
                if not parsed:
                    continue
                status, refs, delta = parsed
                validated = True
                yield "decision", {"status": status, "refs": refs}
            if delta:
                yield "delta", {"text": delta}
        check(validated, "回答缺少完整的控制头。")
    finally:
        # 控制头失败也读到同一次响应的用量尾帧，不另发请求。
        for _ in stream:
            pass


def events(client, session, question):
    history = begin(session)
    completed = None
    try:
        check(library(), "百炼资料库为空，请先导入已获授权的商品资料。", 409)
        for line in [question] + [m["content"] for m in history]:
            protect(line, exact=True)
        yield "progress", {"stage": "rewrite"}
        info = client.rewrite(question, history)
        query = info["query"].strip()
        yield "progress", {"stage": "retrieval"}
        candidates, routes = lookup(client.embed([query], "query")[0])
        check(candidates, "未检索到可用片段。", 409)
        yield "progress", {"stage": "rerank"}
        ranked = client.rank(query, candidates)
        selected, visible, units = context(ranked)
        payload = {
            "question": question,
            "history": history,
            "analysis": info,
            "tools": [],
            "evidence": visible,
        }
        answer = []
        decision = None
        for kind, data in generate(client, payload):
            if kind == "decision":
                decision = data
                yield "decision", {"status": decision["status"]}
            else:
                text = data["text"] if answer else data["text"].lstrip()
                if text:
                    answer.append(text)
                    yield "delta", {"text": text}
        check(decision and answer, "模型未返回正文。")
        cited = [selected[i] for i in decision["refs"]]
        refs = [c["chunk_id"] for c in cited]
        result = {
            "status": decision["status"],
            "answer": "".join(answer),
            "citations": refs,
            "product_ids": list(dict.fromkeys(c["product_id"] for c in cited)),
            "contexts": selected,
            "context_ids": [c["chunk_id"] for c in selected],
            "retrieved_ids": [r["chunk_id"] for r in ranked],
            "trace": {
                "arm": "R02",
                "mode": "bailian",
                "index_version": INDEX,
                "routes": routes,
                "rrf_k": 60,
                "rerank_candidates_count": len(ranked),
                "top_k": 5,
                "context_tokens": units,
                "history_count": len(history),
                "tools_used": 0,
                "model_requests": client.calls,
            },
        }
        yield "citations", refs
        completed = history + [
            {"role": "user", "content": question},
            {"role": "assistant", "content": result["answer"]},
        ]
    finally:
        finish(session, completed)
    yield "final", result


def safe_events(*args):
    try:
        yield from events(*args)
    except Problem as exc:
        yield "error", {"detail": str(exc), "code": exc.status}
    except Exception:  # noqa: BLE001 - SSE 已发头后只允许固定错误消息，不能泄漏异常正文。
        yield (
            "error",
            {
                "detail": "模型响应或资料库异常，已停止本轮，请检查配置及用量。",
                "code": 502,
            },
        )
