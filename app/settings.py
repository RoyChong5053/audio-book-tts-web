"""设置模型：TTS 配置 / Profile / 主题 / 分块预设。

移植自 Android 版 AppSettings.kt。config.json 持久化在数据目录。
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass, field

DEFAULT_DATA_DIR = os.path.expanduser("~/.local/share/audio-book-tts-web")


def data_dir() -> str:
    return os.environ.get("AUDIOBOOK_DATA") or DEFAULT_DATA_DIR


# ---- 主题（色值照搬 Android ReaderTheme，前端用 CSS 变量渲染） ----

@dataclass(frozen=True)
class ReaderTheme:
    id: str
    label: str
    bg: str
    panel: str
    text: str
    dim: str
    accent: str
    hot: str
    sentence_bg: str
    field_bg: str
    field_border: str

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "bg": self.bg,
            "panel": self.panel,
            "text": self.text,
            "dim": self.dim,
            "accent": self.accent,
            "hot": self.hot,
            "sentenceBg": self.sentence_bg,
            "fieldBg": self.field_bg,
            "fieldBorder": self.field_border,
        }


THEMES: list[ReaderTheme] = [
    ReaderTheme("dark", "暗色", "#101317", "#1B2027", "#D9E2EC", "#6E7F93",
                "#7CC7FF", "#FFD166", "rgba(53,160,216,0.13)", "rgba(255,255,255,0.10)", "rgba(255,255,255,0.25)"),
    ReaderTheme("paper", "纸质", "#F4ECD8", "#EADFC4", "#3B3126", "#8C7B64",
                "#8C5A2B", "#A8320F", "rgba(201,162,39,0.20)", "#EFE3C8", "#CDBD9E"),
    ReaderTheme("night", "夜间纯黑", "#000000", "#0B0B0B", "#C9CED6", "#4A5058",
                "#5AA9E6", "#FFC857", "rgba(44,74,102,0.35)", "#111111", "#333333"),
    ReaderTheme("green", "护眼绿", "#DDEBDD", "#CFE3CF", "#26382A", "#7B947F",
                "#2F6B45", "#B3541E", "rgba(167,201,87,0.20)", "#E7F2E4", "#A9C6AA"),
    # 「跟随系统」：实际配色由前端按 prefers-color-scheme 选 dark/paper，这里仅作后备
    ReaderTheme("auto", "跟随系统（亮/暗自动）", "#101317", "#1B2027", "#D9E2EC", "#6E7F93",
                "#7CC7FF", "#FFD166", "rgba(53,160,216,0.13)", "rgba(255,255,255,0.10)", "rgba(255,255,255,0.25)"),
]


def theme_of(theme_id: str | None) -> ReaderTheme:
    for t in THEMES:
        if t.id == theme_id:
            return t
    return THEMES[0]


# ---- 分块预设 ----

@dataclass(frozen=True)
class ChunkPreset:
    id: str
    label: str
    chars: int


CHUNK_PRESETS: list[ChunkPreset] = [
    ChunkPreset("small", "小 · 80 字（CPU / Kokoro）", 80),
    ChunkPreset("medium", "中 · 300 字（本地 GPU）", 300),
    ChunkPreset("large", "大 · 2000 字（云端大模型）", 2000),
    ChunkPreset("custom", "自定义", 0),
]

# ---- 请求音频格式 ----

@dataclass(frozen=True)
class TtsFormat:
    id: str
    label: str
    request_value: str


TTS_FORMATS: list[TtsFormat] = [
    TtsFormat("auto", "自动（服务端默认，多为 PCM）", ""),
    TtsFormat("opus", "Opus 32k（约省 92% 流量）", "opus"),
    TtsFormat("flac", "FLAC 无损（约省 50% 流量）", "flac"),
    TtsFormat("mp3", "MP3（约 64–100kbps）", "mp3"),
    TtsFormat("aac", "AAC 48k", "aac"),
]


def format_of(fmt_id: str | None) -> TtsFormat:
    for f in TTS_FORMATS:
        if f.id == fmt_id:
            return f
    return TTS_FORMATS[0]


# ---- TTS 配置 ----

DEFAULT_BASE = "http://192.168.10.2:3000/v1"  # m64 one-api（kokoro-tts 渠道）
DEFAULT_MODEL = "kokoro-tts"
DEFAULT_VOICE = "zf_043"


@dataclass
class TtsConfig:
    base_url: str = DEFAULT_BASE
    api_key: str = ""
    model: str = DEFAULT_MODEL
    voice: str = DEFAULT_VOICE
    speed: float = 1.0
    timeout_sec: int = 300  # one-api RELAY_TIMEOUT=300，慢节点单块可能 100s+
    format: str = "auto"

    @property
    def configured(self) -> bool:
        return bool(self.base_url.strip() and self.model.strip())


@dataclass
class TtsProfile:
    name: str = "默认"
    base_url: str = DEFAULT_BASE
    api_key: str = ""
    model: str = DEFAULT_MODEL
    voice: str = DEFAULT_VOICE

    def to_json(self) -> dict:
        return {"name": self.name, "base": self.base_url, "key": self.api_key,
                "model": self.model, "voice": self.voice}

    def to_public_json(self) -> dict:
        """返回给前端/API：不含明文 key，仅 hasKey。"""
        d = self.to_json()
        d.pop("key", None)
        d["hasKey"] = bool(self.api_key)
        return d

    @staticmethod
    def from_json(o: dict) -> "TtsProfile":
        return TtsProfile(
            name=o.get("name") or "默认",
            base_url=o.get("base", DEFAULT_BASE),
            api_key=o.get("key", ""),
            model=o.get("model", DEFAULT_MODEL),
            voice=o.get("voice", DEFAULT_VOICE),
        )


# ---- 应用设置 ----

@dataclass
class AppSettings:
    # TTS
    tts: TtsConfig = field(default_factory=TtsConfig)
    profiles: list[TtsProfile] = field(default_factory=lambda: [TtsProfile()])
    active_profile: int = 0
    # 阅读
    theme: str = "dark"
    font_size: int = 19
    line_height: float = 1.9
    margin: int = 24
    serif: bool = False
    auto_scroll: bool = True
    # 合成
    chunk_preset: str = "small"
    chunk_chars: int = 80
    prefetch_minutes: int = 5
    # 其它
    sleep_minutes: int = 0
    sleep_at: int = 0

    def chunk_max_chars(self) -> int:
        if self.chunk_preset == "custom":
            return max(40, min(self.chunk_chars, 5000))
        for p in CHUNK_PRESETS:
            if p.id == self.chunk_preset:
                return p.chars
        return 80

    def to_json(self) -> dict:
        return {
            "tts": asdict(self.tts),
            "profiles": [p.to_json() for p in self.profiles],
            "activeProfile": self.active_profile,
            "theme": self.theme,
            "fontSize": self.font_size,
            "lineHeight": self.line_height,
            "margin": self.margin,
            "serif": self.serif,
            "autoScroll": self.auto_scroll,
            "chunkPreset": self.chunk_preset,
            "chunkChars": self.chunk_chars,
            "prefetchMinutes": self.prefetch_minutes,
            "sleepMinutes": self.sleep_minutes,
            "sleepAt": self.sleep_at,
        }

    def to_public_json(self) -> dict:
        """返回给前端/API：tts 与 profiles 不含明文 api_key，仅 hasKey。"""
        d = self.to_json()
        key = d["tts"].pop("api_key", "")
        d["tts"]["hasKey"] = bool(key)
        d["profiles"] = [p.to_public_json() for p in self.profiles]
        return d

    @staticmethod
    def from_json(o: dict) -> "AppSettings":
        s = AppSettings()
        tts = o.get("tts") or {}
        s.tts = TtsConfig(
            base_url=tts.get("base_url", DEFAULT_BASE),
            api_key=tts.get("api_key", ""),
            model=tts.get("model", DEFAULT_MODEL),
            voice=tts.get("voice", DEFAULT_VOICE),
            speed=float(tts.get("speed", 1.0)),
            timeout_sec=int(tts.get("timeout_sec", 300)),
            format=tts.get("format", "auto"),
        )
        s.profiles = [TtsProfile.from_json(p) for p in o.get("profiles", [])] or [TtsProfile()]
        s.active_profile = max(0, min(int(o.get("activeProfile", 0)), len(s.profiles) - 1))
        s.theme = o.get("theme", "dark")
        s.font_size = int(o.get("fontSize", 19))
        s.line_height = float(o.get("lineHeight", 1.9))
        s.margin = int(o.get("margin", 24))
        s.serif = bool(o.get("serif", False))
        s.auto_scroll = bool(o.get("autoScroll", True))
        s.chunk_preset = o.get("chunkPreset", "small")
        s.chunk_chars = int(o.get("chunkChars", 80))
        s.prefetch_minutes = int(o.get("prefetchMinutes", 5))
        s.sleep_minutes = int(o.get("sleepMinutes", 0))
        s.sleep_at = int(o.get("sleepAt", 0))
        return s


class SettingsStore:
    """config.json 读写（线程安全）。"""

    def __init__(self, path: str | None = None):
        self.path = path or os.path.join(data_dir(), "config.json")
        # RLock：update() 持锁时会调 get()（同一把锁）
        self._lock = threading.RLock()
        self._settings = AppSettings()
        self.load()

    def load(self) -> AppSettings:
        with self._lock:
            try:
                with open(self.path, encoding="utf-8") as f:
                    self._settings = AppSettings.from_json(json.load(f))
            except (FileNotFoundError, json.JSONDecodeError, OSError):
                self._settings = AppSettings()
            return self._settings

    def get(self) -> AppSettings:
        with self._lock:
            return AppSettings.from_json(json.loads(json.dumps(self._settings.to_json())))

    def save(self, s: AppSettings) -> None:
        with self._lock:
            self._settings = s
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(s.to_json(), f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)

    def update(self, patch: dict) -> AppSettings:
        """部分更新：patch 是 to_json() 形态的 dict。

        tts.api_key / profiles[i].key 缺失、为空串或 hasKey 等公开字段
        不覆盖原值（前端拿不到明文 key，留空表示保留）。
        """
        with self._lock:
            cur = json.loads(json.dumps(self._settings.to_json()))
            patch = dict(patch)
            tts_patch = patch.pop("tts", None)
            if isinstance(tts_patch, dict):
                merged = dict(cur.get("tts", {}))
                for k, v in tts_patch.items():
                    if k == "hasKey":
                        continue
                    if k == "api_key" and not v:
                        continue
                    merged[k] = v
                cur["tts"] = merged
            profiles_patch = patch.pop("profiles", None)
            if isinstance(profiles_patch, list):
                old_profiles = cur.get("profiles", [])
                new_profiles = []
                for i, p in enumerate(profiles_patch):
                    if not isinstance(p, dict):
                        continue
                    p = {k: v for k, v in p.items() if k != "hasKey"}
                    if not p.get("key") and i < len(old_profiles):
                        p["key"] = old_profiles[i].get("key", "")
                    new_profiles.append(p)
                if new_profiles:
                    cur["profiles"] = new_profiles
            cur.update(patch)
            self._settings = AppSettings.from_json(cur)
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._settings.to_json(), f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
            return self.get()