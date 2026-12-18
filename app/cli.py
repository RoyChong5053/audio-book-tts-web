"""abook —— 命令行控制（Hyprland 快捷键 / 脚本用）。

通过 HTTP 与本机听书服务通信：
  abook list                     列出书架
  abook open <书名或id>          打开某本书（浏览器打开时会自动跳转）
  abook import <文件路径>        导入书籍
  abook play / pause / toggle    播放控制
  abook next / prev              下一句 / 上一句
  abook nextch / prevch          下一章 / 上一章
  abook stop                     停止并关闭
  abook status                   打印当前状态
  abook clear                    清空音频缓存（归档保留）

环境变量 AUDIOBOOK_URL 可改服务地址（默认 http://127.0.0.1:8765）。
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("AUDIOBOOK_URL", "http://127.0.0.1:8765").rstrip("/")


def req(method: str, path: str, body: dict | None = None) -> dict | list:
    url = f"{BASE}{path}"
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    r = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            ctype = resp.headers.get("content-type", "")
            raw = resp.read()
            return json.loads(raw) if "json" in ctype else raw
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read()).get("detail", str(e))
        except Exception:
            detail = str(e)
        print(f"错误: {detail}", file=sys.stderr)
        sys.exit(1)
    except urllib.error.URLError as e:
        print(f"连不上听书服务（{BASE}）：{e.reason}\n先运行 ./run.sh 启动服务。", file=sys.stderr)
        sys.exit(1)


def cmd_list() -> None:
    books = req("GET", "/api/library")
    if not books:
        print("书架是空的。用 abook import <文件> 导入。")
        return
    for b in books:
        print(f"{b['id'][:8]}  {b['title']}  · {b['chapters']} 章 · {b['chars']} 字")


def cmd_open(query: str) -> None:
    books = req("GET", "/api/library")
    if not books:
        print("书架是空的。", file=sys.stderr)
        sys.exit(1)
    hit = None
    q = query.lower()
    for b in books:
        if b["id"] == query or b["id"].startswith(query):
            hit = b
            break
    if hit is None:
        for b in books:
            if q in b["title"].lower():
                hit = b
                break
    if hit is None:
        print(f"没找到《{query}》。abook list 查看书架。", file=sys.stderr)
        sys.exit(1)
    req("POST", "/api/open", {"bookId": hit["id"]})
    print(f"已打开《{hit['title']}》")


def cmd_import(path: str) -> None:
    path = os.path.expanduser(path)
    if not os.path.isfile(path):
        print(f"文件不存在: {path}", file=sys.stderr)
        sys.exit(1)
    info = req("POST", "/api/import-path", {"path": path})
    print(f"已导入《{info['title']}》")


def cmd(name: str) -> None:
    req("POST", "/api/cmd", {"cmd": name})
    labels = {"play": "播放", "pause": "暂停", "toggle": "切换播放/暂停", "stop": "停止",
              "next": "下一句", "prev": "上一句", "nextch": "下一章", "prevch": "上一章"}
    print(labels.get(name, name))


def cmd_status() -> None:
    st = req("GET", "/api/state")
    if not st.get("bookId"):
        print("没有打开的书。abook open <书名>")
        return
    line = f"《{st['bookTitle']}》"
    if st.get("chapterTitle"):
        line += f" · {st['chapterTitle']}"
    line += " · " + ("播放中" if st.get("playing") else "暂停")
    if st.get("prefetching"):
        line += " · 预读中"
    if st.get("error"):
        line += f" · 错误: {st['error']}"
    print(line)


def cmd_clear() -> None:
    r = req("POST", "/api/storage/clear", {"scope": "chunks"})
    mb = r.get("removedBytes", 0) / (1 << 20)
    print(f"已清空音频缓存，释放 {mb:.1f} MB（归档保留）")


def main(argv: list[str] | None = None) -> None:
    argv = argv if argv is not None else sys.argv[1:]
    if not argv:
        print(__doc__)
        return
    name, *rest = argv
    if name == "list":
        cmd_list()
    elif name == "open":
        if not rest:
            print("用法: abook open <书名或id>", file=sys.stderr)
            sys.exit(1)
        cmd_open(" ".join(rest))
    elif name == "import":
        if not rest:
            print("用法: abook import <文件路径>", file=sys.stderr)
            sys.exit(1)
        cmd_import(rest[0])
    elif name in ("play", "pause", "toggle", "stop", "next", "prev", "nextch", "prevch"):
        cmd(name)
    elif name == "status":
        cmd_status()
    elif name == "clear":
        cmd_clear()
    else:
        print(f"未知命令: {name}\n\n{__doc__}")
        sys.exit(1)


if __name__ == "__main__":
    main()