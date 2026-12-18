"""听书 · AudioBook Web —— 入口。

用法：
  python -m app.main            # 启动服务并打开浏览器
  python -m app.main --no-open  # 只启动服务
  python -m app.main --port 9000
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import webbrowser

HOST = "127.0.0.1"
PORT = 8765


def main() -> None:
    ap = argparse.ArgumentParser(description="听书 · AudioBook Web")
    ap.add_argument("--host", default=HOST)
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    args = ap.parse_args()

    # 确保数据目录存在，并把配置打印到日志（不打印 key）
    from .settings import data_dir
    os.makedirs(data_dir(), exist_ok=True)

    import uvicorn

    url = f"http://{args.host}:{args.port}"
    if not args.no_open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    print(f"听书 · AudioBook Web → {url}")
    print(f"数据目录：{data_dir()}")
    uvicorn.run("app.api:create_app", host=args.host, port=args.port, factory=True, log_level="warning")


if __name__ == "__main__":
    sys.exit(main())