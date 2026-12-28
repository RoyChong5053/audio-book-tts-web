# 听书 · AudioBook Web

Android [audio-book-tts](../audio-book-tts) 的桌面 Web 版：FastAPI 后端 + 无构建 vanilla JS 前端。

导入 TXT / Markdown / HTML / EPUB / PDF，后台经 OpenAI 兼容的 `/audio/speech` 接口
（one-api / kokoro-tts / 任意 TTS 网关）合成语音，浏览器内 Web Audio 无缝连播，
KTV 逐字高亮，进度/书签/归档持久化。

## 界面预览

| 书架 | 阅读器（KTV 逐字高亮） |
|---|---|
| ![书架](docs/screenshots/shelf.png) | ![阅读器](docs/screenshots/reader.png) |

| 设置（API Key 不回显） | 快捷键帮助 |
|---|---|
| ![设置](docs/screenshots/settings.png) | ![快捷键](docs/screenshots/help.png) |

## 快速开始

```bash
./run.sh                # 首次自动建 venv、装依赖，然后启动并打开浏览器
# 或手动：
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/python -m app.main --port 8790
```

默认 `http://127.0.0.1:8790`。数据目录 `~/.local/share/audio-book-tts-web/`
（环境变量 `AUDIOBOOK_DATA` 可改）：

```
config.json                    TTS 配置 / 主题 / 分块（含 API key，不进仓库）
audiobook/books/<id>.json      解析后的正文
audiobook/sources/             原始文件
audiobook/covers/              封面
audiobook/progress.json        每本书进度
audiobook/bookmarks.json       书签
audiobook/stats.json           收听统计（每书累计 / 每日累计）
audio/books/<id>/chunks/       句子块缓存（SHA-1 key，永不自动删除）
audio/books/<id>/audio/<model>/  播放归档（每个播放周期一个 WAV）
```

## 设置

打开页面右上角 ⚙：

- **TTS 服务**：Base URL（如 `http://192.168.10.2:3000/v1`）、API Key、Model、Voice、
  音频格式（auto/opus/flac/mp3/aac）、合成超时。支持多 Profile 一键切换。
- **分块**：小 80 字（CPU/Kokoro）/ 中 300 字 / 大 2000 字 / 自定义 40–5000。
  每章第一块压到 80 字以内，先快速开口。
- **预读领先**：后台最多提前合成 N 分钟的音频（默认 5 分钟，2 路并行 worker，
  失败自动退避重试，只有 4xx 配置错误才判致命）。
- **阅读**：4 套主题（暗色/纸质/夜间纯黑/护眼绿，色值与 Android 版一致）、
  字号/行距/页边距/衬线/自动滚动。

请求里**从不带 speed 参数**（audio.cpp / kokoro 会拒绝）；变速在浏览器本机做
（0.5×–2×，Web Audio playbackRate）。

## 安全说明

- `GET /api/settings` 不返回明文 API key（`tts.hasKey` / 各 Profile 的 `hasKey` 代替 `key`）；
  设置页 API Key 留空即不修改。
- 默认 `--host 127.0.0.1`；若用 `--host 0.0.0.0` 等非回环值启动，服务会打印警告
  （API 无鉴权，局域网可控播放/读取配置）。

## 快捷键

| 键 | 功能 |
|---|---|
| `Space` | 播放 / 暂停（书架上 = 继续收听上次） |
| `←` / `h` | 上一句 |
| `→` / `l` | 下一句 |
| `PageUp` / `k` | 上一章 |
| `PageDown` / `j` | 下一章 |
| `b` | 书签面板 |
| `o` | 目录面板 |
| `i`（书架） | 导入 |
| `/`（书架） | 聚焦搜索框 |
| `?` | 快捷键帮助 |
| `Esc` | 关面板 |

进度条可点击/拖动跳转；书架底部有「继续收听」浮层（记录上次位置，刷新后仍在）；
也支持 Media Session（耳机/系统媒体键）与拖拽导入。

## abook CLI（Hyprland 快捷键）

```bash
abook list                 # 书架
abook open <书名或id>      # 打开（浏览器开着会自动跳转）
abook import <文件>        # 导入
abook toggle               # 播放/暂停（也可 play/pause/stop）
abook next / prev          # 下一句/上一句（nextch/prevch 切章）
abook status               # 状态
abook clear                # 清音频缓存（归档保留）
```

Hyprland 示例（`~/.config/hypr/hyprland.conf`）：

```
bindel = , code: XF86AudioPlay, dispatch, exec, abook toggle
bindel = , code: XF86AudioNext, dispatch, exec, abook next
bindel = , code: XF86AudioPrev, dispatch, exec, abook prev
```

## 测试

```bash
.venv/bin/python -m pytest tests/ -q
```

覆盖：解析器（TXT/MD/HTML/EPUB/PDF/GB18030/BOM）、分块器（首块 80 字、
不跨章、覆盖不重叠）、chunk 缓存、WAV 包装/归档头重写、书库/进度/书签、
朗读会话、endpoint 归一化。Android 版 BookParserTest/SpeechChunkerTest 的等价移植。

## 与 Android 版的差异

- 播放在浏览器（Web Audio 排程 + 本机变速），服务端只管解析/合成/缓存/归档/进度。
- KTV 高亮在 JS 里按字符权重算（句末标点 +3.5，逗号类 +1.5，与 Android 一致）。
- 浏览器播放到某块时经 `POST /api/report` 告诉服务端，服务端把它追加进本次
  播放周期的归档 WAV（与手机 App 的 SessionArchive 对应）。
- 无系统托盘（Wayland）；用 PWA + `abook` CLI 代替。