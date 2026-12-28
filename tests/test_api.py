"""阶段 5.1：API 集成测试（FastAPI TestClient + 临时数据目录）。"""

import io
import os

import pytest
from fastapi.testclient import TestClient

TXT = "第一章 开始\n\n第一段。第二句。\n\n第二章 结束\n\n最后一段。"


@pytest.fixture()
def client(data_dir, monkeypatch):
    import app.api as api

    # 重置模块级单例，让每次测试用独立的临时数据目录
    monkeypatch.setattr(api, "_store", None)
    monkeypatch.setattr(api, "_settings", None)
    monkeypatch.setattr(api, "_audio", None)
    monkeypatch.setattr(api, "_reading", None)
    with TestClient(api.create_app()) as c:
        # 指向不可达端口，避免后台预取打真实 TTS 网络
        r = c.put("/api/settings", json={"tts": {"base_url": "http://127.0.0.1:9/v1"}})
        assert r.status_code == 200
        yield c
    try:
        api.get_reading().stop()
    except Exception:
        pass


def _import(c, name="测试.txt", content=TXT):
    return c.post(
        "/api/import",
        files={"file": (name, content.encode("utf-8"), "text/plain")},
    )


def test_import_library_open_play_report_progress_bookmarks(client, data_dir):
    r = _import(client)
    assert r.status_code == 200
    info = r.json()
    bid = info["id"]
    assert info["title"] == "测试"
    assert info["chapters"] == 2
    assert info["cover"]

    # 重复导入：不新建，返回 duplicate 标记与已有书
    r2 = _import(client, name="另一个名字.txt")
    assert r2.status_code == 200
    assert r2.json()["duplicate"] is True
    assert r2.json()["id"] == bid

    lib = client.get("/api/library").json()
    assert [b["id"] for b in lib] == [bid]

    # 封面（自动生成的 SVG）
    cov = client.get(f"/api/book/{bid}/cover")
    assert cov.status_code == 200
    assert cov.headers["content-type"].startswith("image/svg+xml")
    assert cov.content.lstrip().startswith(b"<svg")

    book = client.get(f"/api/book/{bid}").json()
    assert len(book["chapters"]) == 2

    # 打开 / 播放 / 上报 / 状态
    r = client.post("/api/open", json={"bookId": bid, "chapter": 0, "sentence": 0})
    assert r.status_code == 200
    assert r.json()["bookId"] == bid
    st = client.get("/api/state").json()
    assert st["bookId"] == bid

    r = client.post("/api/play", json={"chapter": 0, "sentence": 0, "charOffset": -1})
    assert r.status_code == 200
    assert r.json()["playing"] is True

    r = client.post("/api/report", json={
        "chapter": 1, "sentence": 0, "fraction": 0.25, "charOffset": -1,
        "percent": 66, "chunkIndex": 0,
    })
    assert r.status_code == 200

    prog = client.get(f"/api/progress/{bid}").json()
    assert prog["c"] == 1 and prog["pc"] == 66
    allp = client.get("/api/progress").json()
    assert bid in allp

    # 书签
    r = client.post("/api/bookmarks", json={
        "bookId": bid, "chapter": 0, "sentence": 1,
        "chapterTitle": "第一章 开始", "note": "备注",
    })
    assert r.status_code == 200
    bm_id = r.json()["id"]
    bms = client.get(f"/api/bookmarks?bookId={bid}").json()
    assert len(bms) == 1 and bms[0]["note"] == "备注"
    assert client.delete(f"/api/bookmark/{bm_id}").status_code == 200
    assert client.get(f"/api/bookmarks?bookId={bid}").json() == []

    # 暂停 / 停止
    assert client.post("/api/pause").status_code == 200
    assert client.post("/api/stop").status_code == 200

    # 编辑书名/作者 + 重新解析
    r = client.patch(f"/api/book/{bid}", json={"title": "改名后", "author": "作者甲"})
    assert r.status_code == 200
    assert r.json()["title"] == "改名后" and r.json()["author"] == "作者甲"
    r = client.post(f"/api/book/{bid}/reparse")
    assert r.status_code == 200
    assert r.json()["title"] == "改名后" and r.json()["chapters"] == 2

    # 404 场景
    assert client.patch("/api/book/nope", json={"title": "x"}).status_code == 404
    assert client.post("/api/book/nope/reparse").status_code == 404
    assert client.get("/api/book/nope").status_code == 404

    # 删除
    assert client.delete(f"/api/book/{bid}").status_code == 200
    assert client.get("/api/library").json() == []


def test_archives_storage_and_stats(client, data_dir):
    info = _import(client).json()
    bid = info["id"]

    # 手动放一个归档文件，验证列表 / 内联 / 下载 / 删除
    model_dir = os.path.join(data_dir, "audio", "books", bid, "audio", "kokoro-tts")
    os.makedirs(model_dir, exist_ok=True)
    arch = os.path.join(model_dir, "cycle.wav")
    with open(arch, "wb") as f:
        f.write(b"RIFF....WAVE")
    lst = client.get(f"/api/archives/{bid}").json()
    assert len(lst) == 1 and lst[0]["name"] == "cycle.wav"
    r = client.get(f"/api/archives/{bid}/file?name=cycle.wav&inline=1")
    assert r.status_code == 200 and r.content == b"RIFF....WAVE"
    assert client.delete(f"/api/archives/{bid}/file?name=cycle.wav").status_code == 200
    assert client.get(f"/api/archives/{bid}").json() == []
    assert client.delete(f"/api/archives/{bid}/file?name=cycle.wav").status_code == 404

    # 存储统计 / 清理
    st = client.get("/api/storage").json()
    assert st["bytes"] >= 0 and st["path"]
    r = client.post("/api/storage/clear", json={"scope": "chunks"})
    assert r.status_code == 200 and r.json()["ok"] is True

    # 收听统计
    stats = client.get("/api/stats").json()
    assert stats["todayMs"] == 0 and stats["totalMs"] == 0


def test_settings_redaction_profiles_and_meta(client):
    # 取 meta
    meta = client.get("/api/meta").json()
    assert any(t["id"] == "auto" for t in meta["themes"])
    assert meta["chunkPresets"]

    # 写入 key 后，GET 不再回传明文
    r = client.put("/api/settings", json={
        "tts": {"base_url": "http://127.0.0.1:9/v1", "api_key": "sk-secret", "model": "m1"},
    })
    assert r.status_code == 200
    assert "api_key" not in r.json()["tts"]
    assert r.json()["tts"]["hasKey"] is True
    got = client.get("/api/settings").json()
    assert "api_key" not in got["tts"] and got["tts"]["hasKey"] is True
    assert "sk-secret" not in str(got)

    # 改其它字段不清 key；空 key 也不清
    client.put("/api/settings", json={"tts": {"model": "m2"}})
    client.put("/api/settings", json={"tts": {"api_key": ""}})
    import app.api as api
    assert api.get_settings().get().tts.api_key == "sk-secret"

    # Profile 增删改 + 激活（响应均不含明文 key）
    r = client.post("/api/profiles", json={
        "name": "P2", "base": "http://127.0.0.1:9/v1", "key": "sk-p2",
        "model": "m2", "voice": "v2",
    })
    assert r.status_code == 200
    profs = r.json()["profiles"]
    assert len(profs) == 2
    assert "key" not in profs[1] and profs[1]["hasKey"] is True
    # 重命名不带 key：保留原 key
    client.put("/api/profiles/1", json={"name": "P2改", "base": "http://127.0.0.1:9/v1", "model": "m2", "voice": "v2"})
    assert api.get_settings().get().profiles[1].api_key == "sk-p2"
    assert api.get_settings().get().profiles[1].name == "P2改"
    r = client.post("/api/profiles/1/activate")
    assert r.status_code == 200
    assert "api_key" not in r.json()["tts"] and r.json()["tts"]["hasKey"] is True
    assert api.get_settings().get().tts.api_key == "sk-p2"
    r = client.delete("/api/profiles/1")
    assert r.status_code == 200 and len(r.json()["profiles"]) == 1
    assert client.delete("/api/profiles/0").status_code == 400
