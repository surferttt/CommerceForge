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

from .features import passages
from .policy import EMBED, INDEX, check, protect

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


def verify_index(cx):
    row = cx.execute("""SELECT revision,model,dimensions,outputs
                      FROM shop_r02_cloud.catalog WHERE singleton""").fetchone()
    check(
        row
        == {
            "revision": INDEX,
            "model": EMBED,
            "dimensions": 1024,
            "outputs": "dense&sparse",
        },
        "索引标记不匹配，请用独立新库重新导入资料。",
        409,
    )


def library():
    with connect() as cx:
        verify_index(cx)
        return cx.execute(
            """
            SELECT d.id,p.name AS product,d.title,count(*) AS chunks
            FROM shop_r02_cloud.document d JOIN shop_r02_cloud.product p ON p.id=d.product
            JOIN shop_r02_cloud.passage c ON c.document=d.id
            WHERE d.revision=%s GROUP BY d.id,p.name ORDER BY d.imported DESC,d.id
        """,
            (INDEX,),
        ).fetchall()


def identity(*values):
    return sha256("\0".join(values).encode()).hexdigest()


def ingest(client, product, title, content, brand="", model="", category=""):
    fields = [product, title, brand, model, category]
    check(
        not any("\n" in s or "\r" in s for s in fields)
        and "\0" not in content + "".join(fields),
        "资料或商品信息含非法字符。",
        400,
    )
    model = model or product
    # 商品表示只使用品牌、型号和品类。未单填型号时沿用用户提供的商品名称。
    label = "\n".join(x for x in (brand, model, category) if x)
    for value in [*fields, content]:
        protect(value)
    pid = identity(INDEX, brand, model, category)
    did = identity(pid, title)
    fingerprint = identity(content)
    with connect() as cx:
        cx.execute("SELECT pg_advisory_xact_lock(81760202)")
        verify_index(cx)
        existing = cx.execute(
            """SELECT d.fingerprint,count(*) AS chunks
            FROM shop_r02_cloud.document d JOIN shop_r02_cloud.passage c ON c.document=d.id
            WHERE d.id=%s GROUP BY d.id""",
            (did,),
        ).fetchone()
        if existing:
            check(
                existing["fingerprint"] == fingerprint,
                "同一商品已有同名资料，请更换标题或标注版本。",
                409,
            )
            return {"id": did, "created": False, "chunks": existing["chunks"]}
        previous = cx.execute(
            "SELECT name FROM shop_r02_cloud.product WHERE id=%s", (pid,)
        ).fetchone()
        check(
            not previous or previous["name"] == product,
            "同一品牌、型号和品类已绑定其他商品名。",
            409,
        )
        items = list(passages(content))
        check(0 < len(items) <= 1000, "请提供有正文且不超过 1000 段的资料。", 400)
        inputs = [
            protect("\n".join(x for x in (label, section, body) if x))
            for section, body in items
        ]
        head = protect(label)
        unique = list(dict.fromkeys(([] if previous else [head]) + inputs))
        check(
            all(0 < len(x) <= 4096 for x in unique)
            and all(len(title) + len(s) + len(b) + 2 <= 4096 for s, b in items),
            "单段过长，请缩短标题或正文。",
            400,
        )
        vectors = {}
        for offset in range(0, len(unique), 16):
            batch = unique[offset : offset + 16]
            vectors.update(zip(batch, client.embed(batch, "document"), strict=True))
        # 仅落库时独占写锁，避免阻塞其他会话的查询。
        cx.execute("SELECT pg_advisory_xact_lock(2026122802)")
        verify_index(cx)
        if not previous:
            cx.execute(
                """INSERT INTO shop_r02_cloud.product
                        VALUES (%s,%s,%s,%s,%s,%s,%s::vector,%s::sparsevec)""",
                (pid, INDEX, product, brand, model, category, *vectors[head]),
            )
        cx.execute(
            """INSERT INTO shop_r02_cloud.document(id,revision,product,title,fingerprint)
                      VALUES (%s,%s,%s,%s,%s)""",
            (did, INDEX, pid, title, fingerprint),
        )
        with cx.cursor() as cur:
            cur.executemany(
                """INSERT INTO shop_r02_cloud.passage
                        VALUES (%s,%s,%s,%s,%s,%s,%s::vector,%s::sparsevec)""",
                [
                    (
                        identity(did, str(i), section, body),
                        INDEX,
                        did,
                        i,
                        section,
                        body,
                        *vectors[inputs[i - 1]],
                    )
                    for i, (section, body) in enumerate(items, 1)
                ],
            )
    return {"id": did, "chunks": len(items), "created": True}


def lookup(pair):
    vectors = dict(zip(("dense", "sparse"), pair, strict=True))
    order = {"dense": "dense <=> %s::vector", "sparse": "sparse <#> %s::sparsevec"}

    def search(source):
        table, metric = source
        # 表名和距离表达式只来自内部常量。先取商品，再按名次轮流分配片段。
        selection = sql.SQL(
            "SELECT id FROM shop_r02_cloud.{} WHERE revision=%s ORDER BY {}, id LIMIT 30"
        ).format(sql.Identifier(table), sql.SQL(order[metric]))
        with connect() as branch:
            keys = [
                item["id"]
                for item in branch.execute(selection, (INDEX, vectors[metric]))
            ]
            if table == "passage" or not keys:
                return keys
            linked = branch.execute(
                """
                SELECT c.id FROM shop_r02_cloud.passage c
                JOIN shop_r02_cloud.document d ON d.id=c.document
                JOIN unnest(%s::text[]) WITH ORDINALITY AS hit(pid, priority)
                    ON hit.pid=d.product
                WHERE d.revision=%s AND c.revision=%s
                ORDER BY row_number() OVER (PARTITION BY hit.pid ORDER BY d.id, c.position),
                         hit.priority
                LIMIT 30
            """,
                (keys, INDEX, INDEX),
            )
            return [item["id"] for item in linked]

    lanes = [(kind, metric) for kind in ("passage", "product") for metric in vectors]
    with connect() as cx:
        # 只在读取期间阻止本应用写入，避免同一轮看到不同批次的数据。
        cx.execute("SELECT pg_advisory_xact_lock_shared(2026122802)")
        verify_index(cx)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(search, lanes))
        weights = {}
        for sequence in results:
            for rank, key in enumerate(sequence, start=1):
                weights[key] = weights.get(key, 0.0) + 1.0 / (60 + rank)
        keys = sorted(weights, key=lambda key: (-weights[key], key))[:30]
        rows = cx.execute(
            """
            SELECT c.id AS chunk_id, p.id AS product_id, p.name AS product,p.brand,p.model,p.category,
                   d.title, c.section, c.position, c.body AS content
            FROM shop_r02_cloud.passage c JOIN shop_r02_cloud.document d ON d.id=c.document
            JOIN shop_r02_cloud.product p ON p.id=d.product
            WHERE c.revision=%s AND c.id=ANY(%s::text[]) ORDER BY array_position(%s::text[], c.id)
        """,
            (INDEX, keys, keys),
        ).fetchall()
        counts = {
            "_".join(source): len(seq)
            for source, seq in zip(lanes, results, strict=True)
        }
        return rows, counts
