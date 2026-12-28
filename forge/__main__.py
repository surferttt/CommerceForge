# 输入为端口配置及数据库初始化指令。
# 输出为本地回环 HTTP 服务或空库。
# 位置为命令行启动入口。
import argparse
import os
import subprocess
from secrets import token_hex

import psycopg
import uvicorn

from .db import ROOT, connect, managed


def start_database():
    if managed():
        folder = ROOT / ".state"
        folder.mkdir(mode=0o700, exist_ok=True)
        password = folder / "pg.pass"
        if not password.exists():
            # 仅新环境创建一次。已有卷必须沿用原来的口令。
            with password.open("x", encoding="ascii") as stream:
                password.chmod(0o600)
                stream.write(token_hex(32))
        project = os.getenv("R02_PROJECT", "commerceforge_r02")
        subprocess.run(
            [
                "docker",
                "compose",
                "--env-file",
                os.devnull,
                "-p",
                project,
                "-f",
                str(ROOT / "compose.yaml"),
                "up",
                "--pull",
                "never",
                "--no-recreate",
                "--wait",
                "-d",
                "db",
            ],
            cwd=ROOT,
            # Compose 只需端口和本机容器环境，不继承模型凭据。
            env={
                k: v
                for k, v in os.environ.items()
                if not k.upper().startswith(("OPENAI_", "BAILIAN_", "R02_"))
                or k.upper() == "R02_PG_PORT"
            },
            check=True,
        )
    with connect() as db:
        db.execute((ROOT / "schema.sql").read_text(encoding="utf-8"))


def main():
    parser = argparse.ArgumentParser(description="掌柜智库")
    parser.add_argument("--init-only", action="store_true", help="仅初始化资料库")
    parser.add_argument("--port", type=int, default=int(os.getenv("R02_PORT", "8188")))
    args = parser.parse_args()
    try:
        start_database()
    except (OSError, subprocess.CalledProcessError, psycopg.Error, ValueError) as exc:
        parser.exit(
            1,
            f"资料库初始化失败（{type(exc).__name__}），请检查 Docker、镜像、端口与本机数据库权限。\n",
        )
    if not args.init_only:
        uvicorn.run(
            "forge.api:app",
            host="127.0.0.1",
            port=args.port,
            access_log=False,
            proxy_headers=False,
        )


if __name__ == "__main__":
    main()
