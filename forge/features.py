# 输入为本地分词器、商品元数据与有权使用的正文。
# 输出为标题感知的 512 单位片段和受限证据。
# 位置为建库与问答共用的文本处理。
import json
import os
import re
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from tokenizers import Tokenizer

from .policy import Problem, protect

# 分词器只约束文本长度，向量全部由百炼生成。
TOKENIZER_SHA256 = "6710678b12670bc442b99edc952c4d996ae309a7020c1fa0096dd245c2faf790"


@lru_cache(maxsize=1)
def tokenizer():
    path = Path(
        os.environ.get("R02_TOKENIZER")
        or Path(__file__).resolve().parents[1] / ".state/tokenizer.json"
    )
    try:
        data = path.read_bytes()
        if sha256(data).hexdigest() != TOKENIZER_SHA256:
            raise ValueError
        engine = Tokenizer.from_str(data.decode("utf-8"))
        return engine.compile() if hasattr(engine, "compile") else engine
    except Exception:  # noqa: BLE001 - 分词后端异常可能带有本地文件路径。
        raise Problem("服务器缺少指定版本的本地分词器或文件校验失败。", 503) from None


def count(value):
    return len(tokenizer().encode(value, add_special_tokens=False).ids)


def fit(text, budget, suffix=False):
    if budget <= 0:
        return ""
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if count(text[-mid:] if suffix else text[:mid]) <= budget:
            low = mid
        else:
            high = mid - 1
    if low == 0:
        return ""
    return text[-low:] if suffix else text[:low]


def windows(lines):
    buf = ""
    for line in lines:
        if count(line) > 512:
            if buf:
                yield buf
                buf = ""
            while count(line) > 512:
                part = fit(line, 512)
                if len(part) > 3000:
                    raise Problem("单行内容过长，请分段后导入。")
                yield part
                overlap = fit(part, 64, True)
                if len(overlap) >= len(part):
                    raise Problem("文本无法安全切分。")
                line = overlap + line[len(part) :]
        combined = (buf + "\n" + line).strip()
        if count(combined) > 512:
            yield buf
            tail = fit(buf, min(64, 511 - count(line)), True)
            if (
                tail
                and tail != buf
                and not buf.endswith("\n" + tail)
                and re.search(r"(?m)^(?:-|\d+[.)、]|步骤)", buf)
            ):
                tail = tail.partition("\n")[2]
            combined = (tail + "\n" + line).strip()
            if count(combined) > 512:
                combined = line
        buf = combined
    if buf:
        yield buf


def passages(text):
    headings, lines = [], []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        heading = re.fullmatch(r"(#{1,6})\s+(.+)", line)
        if not heading:
            lines.append(line)
            continue
        section = " / ".join(t for _, t in headings)
        for body in windows(lines):
            yield section, body
        level = len(heading[1])
        headings = [item for item in headings if item[0] < level]
        headings.append((level, heading[2]))
        lines = []
    section = " / ".join(t for _, t in headings)
    for body in windows(lines):
        yield section, body


def view(row):
    return {
        k: row[k]
        for k in ("title", "brand", "model", "category", "section", "content")
        if row[k]
    }


def context(ranked):
    selected, units = [], 0
    for row in ranked:
        trial = selected + [row]
        size = count(json.dumps([view(x) for x in trial], ensure_ascii=False))
        if size <= 4096:
            selected, units = trial, size
            if len(selected) == 5:
                break
    if not selected:
        raise Problem("没有符合证据长度限制的片段，未请求生成。")
    visible = [{key: protect(v) for key, v in view(x).items()} for x in selected]
    return selected, visible, units
