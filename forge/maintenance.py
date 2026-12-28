# 输入为明确选择的本地维护操作。
# 输出为旧库只读导出或待核费用的保守确认。
# 位置为独立维护入口，不加载百炼客户端。
import argparse
import json
from uuid import UUID

from .db import ROOT, connect


def export():
    with connect() as cx:
        cx.execute("SET TRANSACTION READ ONLY")
        if not cx.execute("SELECT to_regclass('shop_r02.document') AS src").fetchone()[
            "src"
        ]:
            print("本机没有旧版资料库。")
            return
        items = cx.execute("""
            SELECT d.id,p.name,d.title,c.section,c.body,c.position
            FROM shop_r02.document d JOIN shop_r02.product p ON d.product=p.id
            JOIN shop_r02.passage c ON c.document=d.id ORDER BY d.id,c.position
        """).fetchall()
    target = ROOT / ".state" / "legacy"
    target.mkdir(mode=0o700, parents=True, exist_ok=False)
    labels = {}
    for row in items:
        key = row["id"]
        if len(key) != 64 or any(ch not in "0123456789abcdef" for ch in key):
            raise ValueError("资料标识无效。")
        labels[key] = {"product": row["name"], "title": row["title"]}
        with (target / (key + ".md")).open("a", encoding="utf-8") as f:
            if row["section"]:
                f.write("# " + row["section"] + "\n")
            f.write(row["body"] + "\n\n")
    (target / "catalog.json").write_text(
        json.dumps(labels, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"已从旧库导出 {len(labels)} 份本机片段，请核对后自行选择要重新导入的文件。")


def main():
    p = argparse.ArgumentParser(
        description="本机资料与费用维护，核账前请停止问答服务。"
    )
    args = p.add_mutually_exclusive_group(required=True)
    args.add_argument("--export-legacy", action="store_true")
    args.add_argument("--charges", action="store_true")
    args.add_argument("--retain", type=UUID)
    op = p.parse_args()
    if op.export_legacy:
        export()
        return
    with connect() as cx:
        if op.retain:
            updated = cx.execute(
                """UPDATE shop_r02_cloud.charges SET state='retained'
                WHERE id=%s AND state='pending'""",
                (op.retain,),
            )
            print(f"已保留全额预留 {updated.rowcount} 笔。")
        else:
            for row in cx.execute(
                "SELECT id,model,state,cost,requested FROM shop_r02_cloud.charges ORDER BY requested"
            ):
                print(
                    row["id"], row["model"], row["state"], row["cost"], row["requested"]
                )


if __name__ == "__main__":
    main()
