"""听书 · AudioBook Web —— 入口。

用法：
  python -m app.main            # 启动服务并打开浏览器
  python -m app.main --no-open  # 只启动服务
  python -m app.main --port 9000
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import urllib.error
import urllib.request
import webbrowser

HOST = "127.0.0.1"
PORT = 8790


def _probe(url: str, timeout: float = 0.6) -> str:
    """探测端口状态：'ours' 已有本应用在跑 / 'other' 被别的程序占 / 'free' 空闲。"""
    try:
        with urllib.request.urlopen(url + "/api/state", timeout=timeout) as resp:
            data = json.loads(resp.read(8192) or b"{}")
        if isinstance(data, dict) and ("playing" in data or "bookId" in data):
            return "ours"
        return "other"
    except urllib.error.HTTPError:
        return "other"
    except urllib.error.URLError as e:
        # 连接被拒 = 端口空闲；超时等其他错误按占用处理，避免误判
        if isinstance(getattr(e, "reason", None), ConnectionRefusedError):
            return "free"
        return "other"
    except Exception:
        return "free"


def main() -> None:
    ap = argparse.ArgumentParser(description="听书 · AudioBook Web")
    ap.add_argument("--host", default=HOST)
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    args = ap.parse_args()

    # --host 越界时（非本地回环）打印醒目警告：API 无鉴权，局域网可控播放/读配置
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print(f"警告：--host {args.host} 将监听全网接口，API 无鉴权（局域网可控播放/读取配置）", file=sys.stderr)

    # 确保数据目录存在，并把配置打印到日志（不打印 key）
    from .settings import data_dir
    os.makedirs(data_dir(), exist_ok=True)

    import uvicorn

    url = f"http://{args.host}:{args.port}"

    # 已在运行：直接打开浏览器（启动器可重复点击，不报端口占用错误）
    status = _probe(url)
    if status == "ours":
        print(f"已在运行：{url}")
        if not args.no_open:
            webbrowser.open(url)
        return 0
    if status == "other":
        print(f"端口 {args.port} 被其他程序占用，请用 --port 指定其他端口。")
        return 1

    if not args.no_open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    print(f"听书 · AudioBook Web → {url}")
    print(f"数据目录：{data_dir()}")
    uvicorn.run("app.api:create_app", host=args.host, port=args.port, factory=True, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())