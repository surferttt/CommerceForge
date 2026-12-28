# 输入为商品名、资料片段或查询句。
# 输出为用于本机召回和精排的文本特征。
# 位置为独立离线特征编码器。
import math
import re
import unicodedata
from collections import Counter
from functools import lru_cache
from hashlib import blake2b


def normal(text):
    return unicodedata.normalize("NFKC", text).casefold().strip()


def terms(text):
    """连续汉字保留单字和相邻二元组，型号保留整体，避免数字被拆散。"""
    for match in re.finditer(
        r"[\u3400-\u9fff]+|[a-z0-9]+(?:[._/-][a-z0-9]+)*", normal(text)
    ):
        word = match.group()
        if "\u3400" <= word[0] <= "\u9fff":
            yield from word
            for i in range(len(word) - 1):
                yield word[i : i + 2]
        else:
            yield word


@lru_cache(maxsize=8192)
def feature_id(word):
    return int.from_bytes(blake2b(word.encode(), digest_size=8).digest(), "big")


def encode(text):
    """符号哈希投影用于余弦检索，非负词频向量用于稀疏内积。"""
    projected = [0.0] * 1024
    sparse = Counter()
    for term, freq in Counter(terms(text)).items():
        code = feature_id(term)
        weight = math.log1p(freq) * (1.6 if len(term) > 1 else 1)
        projected[code % 1024] += weight if code & 1024 else -weight
        sparse[code % 1_000_000 + 1] += weight
    if not any(projected):
        raise ValueError("请提供包含可检索文字的商品名、资料和问题。")
    dense_text = "[" + ",".join(format(v, ".7g") for v in projected) + "]"
    # pgvector 文本形式的稀疏坐标从 1 开始。
    sparse_text = (
        "{" + ",".join(f"{i}:{v:.7g}" for i, v in sorted(sparse.items())) + "}/1000000"
    )
    return dense_text, sparse_text


def passages(text):
    """按章节聚合，遇到超长行优先沿句末断开。位置用导入顺序标识。"""
    section = ""
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        heading = re.fullmatch(r"#{1,6}\s+(.{1,100})", line)
        if heading:
            if lines:
                yield section, "\n".join(lines)
            section, lines = heading[1].strip(), []
            continue
        for sentence in re.split(r"(?<=[。；！？])", line):
            for index in range(0, len(sentence), 420):
                part = sentence[index : index + 420]
                if lines and len("\n".join(lines)) + len(part) >= 420:
                    yield section, "\n".join(lines)
                    lines = []
                lines.append(part)
    if lines:
        yield section, "\n".join(lines)
