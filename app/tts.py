"""TTS 客户端：OpenAI 兼容的 /audio/speech。

移植自 Android 版 tts/TtsClient.kt + tts/Http.kt：
  - 流式接收（对「算完一次性返回」的服务端自然退化为整段）
  - Canceller 可从别的线程掐断在途请求
  - 传输层失败且未喂出任何一块时重试一次
  - 不在请求里带 speed（audio.cpp / qwen3-tts / kokoro 会拒绝该参数）
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

import httpx

CONNECT_TIMEOUT_SEC = 20
DEFAULT_READ_TIMEOUT_SEC = 300
BLOCK = 8192


class TtsError(Exception):
    pass


def endpoint(base: str, marker: str, path: str) -> str:
    """智能拼端点：纯域名 / 带 /v1 / 完整端点三种形态都支持。"""
    b = (base or "").strip().rstrip("/")
    if not b:
        return ""
    if marker in b:
        return b
    return b + path if b.endswith("/v1") else f"{b}/v1{path}"


def api_root(base: str) -> str:
    """把任意形态归一成 http://host:port（截掉 /v1 及之后）。"""
    b = (base or "").strip()
    if not b:
        return ""
    i = b.find("/v1")
    head = b[:i] if i >= 0 else b
    return head.rstrip("/")


def is_transport_error(e: Exception) -> bool:
    """只有传输层错（连不上/超时/对端重置）才值得换连接重试。"""
    return isinstance(e, (httpx.TransportError, OSError))


@dataclass
class Audio:
    content_type: str
    data: bytes


class Canceller:
    """让别的线程把正在等结果的连接直接掐断。"""

    def __init__(self):
        self._cancelled = False
        self._response: httpx.Response | None = None
        self._lock = threading.Lock()

    def attach(self, resp: httpx.Response | None) -> None:
        with self._lock:
            if self._cancelled:
                if resp is not None:
                    try:
                        resp.close()
                    except Exception:
                        pass
                return
            self._response = resp

    def cancel(self) -> None:
        self._cancelled = True
        with self._lock:
            resp = self._response
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass

    @property
    def is_cancelled(self) -> bool:
        return self._cancelled


def _timeout(read_sec: int) -> httpx.Timeout:
    return httpx.Timeout(connect=CONNECT_TIMEOUT_SEC, read=read_sec,
                         write=30.0, pool=CONNECT_TIMEOUT_SEC)


def synthesize(
    base: str,
    key: str,
    model: str,
    voice: str,
    text: str,
    read_timeout_sec: int = DEFAULT_READ_TIMEOUT_SEC,
    canceller: Canceller | None = None,
    response_format: str = "",
) -> Audio:
    """一次性合成，返回音频字节。"""
    out = bytearray()
    ct = _synthesize_inner(base, key, model, voice, text, read_timeout_sec,
                           canceller, response_format, out.extend)
    return Audio(ct, bytes(out))


def _synthesize_inner(base, key, model, voice, text, read_timeout_sec,
                      canceller, response_format, sink) -> str:
    url = endpoint(base, "audio/speech", "/audio/speech")
    if not url:
        raise TtsError("TTS Base URL 为空")
    if not (model or "").strip():
        raise TtsError("TTS Model 为空")
    canceller = canceller or Canceller()

    payload: dict = {"model": model, "input": text}
    if (voice or "").strip():
        payload["voice"] = voice
    if response_format:
        payload["response_format"] = response_format

    headers = {"Content-Type": "application/json", "Connection": "close"}
    if (key or "").strip():
        headers["Authorization"] = f"Bearer {key.strip()}"

    delivered = 0
    attempt = 0
    while True:
        try:
            with httpx.Client(timeout=_timeout(read_timeout_sec), headers=headers) as client:
                with client.stream("POST", url, json=payload) as resp:
                    canceller.attach(resp)
                    try:
                        content_type = (resp.headers.get("content-type") or "").lower()
                        if resp.status_code not in range(200, 300):
                            try:
                                body = resp.read()
                            except Exception:
                                body = b""
                            raise TtsError(
                                f"TTS HTTP {resp.status_code}: {body[:200].decode('utf-8', 'replace')}")
                        if "json" in content_type or "text" in content_type:
                            try:
                                body = resp.read()
                            except Exception:
                                body = b""
                            raise TtsError(f"TTS 返回非音频: {body[:200].decode('utf-8', 'replace')}")
                        total = 0
                        for chunk in resp.iter_bytes(BLOCK):
                            if canceller.is_cancelled:
                                raise TtsError("已取消")
                            if not chunk:
                                continue
                            sink(chunk)
                            total += len(chunk)
                            delivered += len(chunk)
                        if total == 0:
                            raise TtsError("TTS 返回空音频")
                        return content_type
                    finally:
                        canceller.attach(None)
        except Exception as e:
            if canceller.is_cancelled:
                raise TtsError("已取消") from e
            if attempt >= 1 or delivered > 0 or not is_transport_error(e):
                if isinstance(e, TtsError):
                    raise
                raise TtsError(f"{type(e).__name__}: {e}") from e
            attempt += 1


def list_models(base: str, key: str, read_timeout_sec: int = 30) -> list[str]:
    """GET /v1/models，返回模型 id 列表。"""
    root = api_root(base)
    if not root:
        raise TtsError("TTS Base URL 为空")
    url = f"{root}/v1/models"
    headers = {"Connection": "close"}
    if (key or "").strip():
        headers["Authorization"] = f"Bearer {key.strip()}"
    try:
        with httpx.Client(timeout=_timeout(read_timeout_sec), headers=headers) as client:
            resp = client.get(url)
    except Exception as e:
        raise TtsError(f"拉取模型列表失败: {type(e).__name__}: {e}") from e
    if resp.status_code != 200:
        raise TtsError(f"拉取模型列表失败: HTTP {resp.status_code}: {resp.text[:200]}")
    try:
        data = resp.json()
        return [m.get("id", "") for m in data.get("data", []) if m.get("id")]
    except Exception as e:
        raise TtsError(f"模型列表解析失败: {e}") from e