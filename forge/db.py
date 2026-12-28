# 输入为本机连接参数、商品资料或查询向量。
# 输出为事务化导入与按片段对齐的四路结果。
# 位置为独立资料库访问层。
import os
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from .features import encode, normal, passages, terms

ROOT = Path(__file__).resolve().parents[1]


def managed():
    mode = os.getenv("R02_MANAGED", "1")
    if mode not in ("0", "1"):
        raise ValueError("数据库模式无效。")
    return mode == "1"


def connect():
    if managed():
        password = (ROOT / ".state/pg.pass").read_text(encoding="ascii").strip()
        user = database = "forge"
    else:
        user = os.getenv("R02_USER", "forge")
        database = os.getenv("R02_DB", "forge")
        password = os.getenv("R02_PASSWORD", "")
    if not password:
        raise ValueError("未配置本机数据库密码。")
    return psycopg.connect(
        host="127.0.0.1",
        hostaddr="127.0.0.1",
        port=int(os.getenv("R02_PG_PORT", "55439")),
        user=user,
        dbname=database,
        password=password,
        connect_timeout=4,
        options="-c statement_timeout=20000 -c lock_timeout=5000",
        row_factory=dict_row,
    )


def library():
    with connect() as cx:
        return cx.execute("""
            SELECT d.id, p.name AS product, d.title, count(*) AS chunks
            FROM shop_r02.document d JOIN shop_r02.product p ON p.id=d.product
            JOIN shop_r02.passage c ON c.document=d.id
            GROUP BY d.id, p.name ORDER BY d.imported DESC, d.id
        """).fetchall()


def identity(*values):
    return sha256("\0".join(values).encode()).hexdigest()


def ingest(product, title, content):
    if "\0" in product + title + content:
        raise ValueError("文件含无效字符，请使用 UTF-8 纯文本。")
    product, title = product.strip(), title.strip()
    if not product or not title or "\n" in product + title or "\r" in product + title:
        raise ValueError("请填写单行商品名称和资料标题。")
    pid, did = identity(normal(product)), identity(normal(product), normal(title))
    sections = [(s, b) for s, b in passages(content) if next(terms(b), None)]
    if not sections:
        raise ValueError("没有可检索的正文，请检查文件内容。")
    if len(sections) > 1000:
        raise ValueError("片段超过 1000 个，请拆分资料后导入。")
    product_vector = encode(product)
    rows = [
        (
            identity(did, str(n), section, body),
            did,
            n,
            section,
            body,
            *encode(f"{product} {title} {section} {body}"),
        )
        for n, (section, body) in enumerate(sections, start=1)
    ]
    with connect() as cx:
        cx.execute("SELECT pg_advisory_xact_lock(2026122802)")
        cx.execute(
            """
            INSERT INTO shop_r02.product VALUES (%s,%s,%s::vector,%s::sparsevec)
            ON CONFLICT (id) DO NOTHING
        """,
            (pid, product, *product_vector),
        )
        ids = cx.execute(
            """
            SELECT id FROM shop_r02.passage WHERE document=%s ORDER BY position
        """,
            (did,),
        ).fetchall()
        if ids and [x["id"] for x in ids] != [r[0] for r in rows]:
            raise ValueError("同一商品已有同名资料，请更换标题或标注版本。")
        if not ids:
            cx.execute(
                """
                INSERT INTO shop_r02.document (id, product, title) VALUES (%s,%s,%s)
            """,
                (did, pid, title),
            )
            with cx.cursor() as cursor:
                cursor.executemany(
                    """
                    INSERT INTO shop_r02.passage VALUES (%s,%s,%s,%s,%s,%s::vector,%s::sparsevec)
                """,
                    rows,
                )
    return {"id": did, "chunks": len(rows), "created": not ids}


def lookup(query):
    vectors = dict(zip(("dense", "sparse"), encode(query), strict=True))
    order = {"dense": "dense <=> %s::vector", "sparse": "sparse <#> %s::sparsevec"}

    def search(source):
        table, metric = source
        # 表名和距离表达式只来自内部常量。先取商品，再按名次轮流分配片段。
        selection = sql.SQL(
            "SELECT id FROM shop_r02.{} ORDER BY {}, id LIMIT 30"
        ).format(sql.Identifier(table), sql.SQL(order[metric]))
        with connect() as branch:
            keys = [
                item["id"] for item in branch.execute(selection, (vectors[metric],))
            ]
            if table == "passage" or not keys:
                return keys
            linked = branch.execute(
                """
                SELECT c.id FROM shop_r02.passage c
                JOIN shop_r02.document d ON d.id=c.document
                JOIN unnest(%s::text[]) WITH ORDINALITY AS hit(pid, priority)
                    ON hit.pid=d.product
                ORDER BY row_number() OVER (PARTITION BY hit.pid ORDER BY d.id, c.position),
                         hit.priority
                LIMIT 30
            """,
                (keys,),
            )
            return [item["id"] for item in linked]

    lanes = [(kind, metric) for kind in ("passage", "product") for metric in vectors]
    with connect() as cx:
        # 只在读取期间阻止本应用写入，避免同一轮看到不同批次的数据。
        cx.execute("SELECT pg_advisory_xact_lock_shared(2026122802)")
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(search, lanes))
        weights = {}
        for sequence in results:
            for rank, key in enumerate(sequence, start=1):
                weights[key] = weights.get(key, 0.0) + 1.0 / (60 + rank)
        keys = sorted(weights, key=lambda key: (-weights[key], key))[:30]
        rows = cx.execute(
            """
            SELECT c.id AS chunk_id, p.id AS product_id, p.name AS product,
                   d.title, c.section, c.position, c.body AS content
            FROM shop_r02.passage c JOIN shop_r02.document d ON d.id=c.document
            JOIN shop_r02.product p ON p.id=d.product
            WHERE c.id=ANY(%s::text[]) ORDER BY array_position(%s::text[], c.id)
        """,
            (keys, keys),
        ).fetchall()
        counts = {
            "_".join(source): len(seq)
            for source, seq in zip(lanes, results, strict=True)
        }
        return rows, counts
