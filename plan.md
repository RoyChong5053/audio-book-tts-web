# 听书 · AudioBook Web —— 完善计划

> 本文件是项目的「事实源」。每完成一项就勾选并 commit+push。
> 上下文被压缩后，先读这里恢复进度，再读对应代码文件动手。

## 项目速览

- Android [audio-book-tts](../audio-book-tts) 的桌面 Web 版：FastAPI 后端 + 无构建 vanilla JS 前端。
- 远程仓库：`https://github.com/RoyChong5053/audio-book-tts-web.git`（公开，已建好，origin 已配）。
- 运行：`./run.sh`（首启自动建 venv）或 `.venv/bin/python -m app.main --port 8790`，默认 `http://127.0.0.1:8790`。
- 数据目录：`~/.local/share/audio-book-tts-web/`（`AUDIOBOOK_DATA` 可改）。
- 测试：`.venv/bin/python -m pytest tests/ -q`（基线 58 passed）。
- 端口：8790；CLI：`abook`（`app/cli.py`，走 HTTP 连本机服务）。

## 架构要点（改代码前必读）

- `app/api.py`：全部路由。`create_app()` 工厂；模块级单例 `get_store/get_settings/get_audio/get_reading`，共用一把 `RLock`。
- `app/reading.py`：`ReadingService` 核心。会话 `_Session`（epoch 作废机制）、预取 worker（2 路）、按需合成 `_synth_lock(key)` 去重、播放归档 `SessionArchive`、进度 frontier。
- `app/audio_store.py`：`BookAudioStore`（chunk 缓存 SHA-1 key、归档目录）、`AudioMeta`（WAV/PCM 解析包装）、`SessionArchive`（WAV 头重写 append）。
- `app/store.py`：`BookStore`（index.json 索引、books/<id>.json 正文、progress.json、bookmarks.json）。
- `app/models.py`：`Book/Chapter/Sentence/Position/Bookmark/SpeechChunk` + `SpeechChunker`（每章首块 ≤80 字）。
- `app/parser.py`：TXT/MD/HTML/EPUB/PDF 解析 + `repair_chapter_offsets`。
- `app/settings.py`：`AppSettings/TtsConfig/TtsProfile`、4 套主题、分块预设、`SettingsStore`（config.json）。
- `web/app.js`（1400+ 行）：书架/阅读器/设置/快捷键/Media Session 全部 UI 逻辑，全局状态 `S`，`window.__S` 调试钩子。
- `web/player.js`：`AudioBookPlayer` Web Audio 引擎（无缝排程、playbackRate 变速、字符权重 KTV、预加载）。
- `web/style.css`：主题色由 JS 注入 CSS 变量（`applyTheme`）。
- 前端轮询 `/api/state`（2s）拿服务端状态 + CLI 命令（`cmds` 字段）。
- 提交信息风格：中文、动词开头，如「修复段落偏移错位导致 chunk 文本被切碎 + 真正无缝的下一块预排程」。

## 工作方式

1. 一次只做一项（或一小组强相关项），做完跑测试。
2. 每完成一项较大功能：`git add -A && git commit && git push`，然后更新本文件勾选 `[x]`。
3. 不动 `.venv/`、`__pycache__/`、`.pytest_cache/`（.gitignore 已覆盖）。
4. 改后端务必补/跑对应测试；改前端至少手动验证逻辑自洽。

---

## 阶段 0 · 基础设施

- [x] 创建 GitHub 公开仓库 `RoyChong5053/audio-book-tts-web` + 配置 origin
- [x] 写本 plan.md（固化所有改进细节，防上下文压缩丢失）

---

## 阶段 1 · Bug / 性能修复（最高优先）

### 1.1 `/api/import` 阻塞事件循环 🔴 ✅已完成
- **位置**：`app/api.py:99` `async def import_book`
- **问题**：声明为 `async`，但 `get_store().import_file()` 是同步 CPU/IO 密集（大 PDF/EPUB 解析几秒~几十秒），阻塞整个 event loop，期间所有请求（状态轮询、播放控制）卡死。
- **修法**：把解析放进线程池——改成普通 `def`（FastAPI 自动丢线程池），或保留 async 但用 `fastapi.concurrency.run_in_threadpool` 包裹 `import_file` + `open_book`。`/api/import-path`（`api.py:196`）已是 `def`，没问题。
- **验证**：导入大文件时另开请求 `/api/state` 应不卡。

### 1.2 `/api/state` 每 2 秒 os.walk 整个音频目录 🔴 ✅已完成
- **位置**：`app/reading.py:160`（`"cacheBytes": self.audio.total_bytes()`）→ `app/audio_store.py:218` `total_bytes()` 遍历整棵 audio 树。前端 `web/app.js:717` 每 2s 轮询一次 `/api/state`。
- **问题**：缓存几 GB / 几千文件时，每次轮询都全量遍历文件系统，拖慢响应、抖动磁盘。
- **修法**：`BookAudioStore` 里缓存 `total_bytes`（带 TTL，如 30s，或写操作时失效）；或 `state()` 不再返回 cacheBytes，前端只在设置页用 `/api/storage` 真算。推荐：加缓存 + 失效钩子（put/clear_chunks 时清缓存）。
- **验证**：`/api/state` 响应时间稳定；多 book 大缓存下无磁盘抖动。

### 1.3 书架进度 N+1 请求 🟠 ✅已完成
- **位置**：`web/app.js:216` `loadProgresses()`——对每本书发一个 `GET /api/progress/{id}`（最多 60 并发）；服务端每次又全量读 `progress.json`（`app/store.py:197`）。
- **修法**：后端加批量端点 `GET /api/progress`（一次读 progress.json 返回 `{bookId: Position}`）；前端 `loadProgresses` 改调一次。顺带 `store.library()` 排序复用同一次读取（见 1.6）。
- **验证**：书架加载请求数从 N+1 降到 1~2。

### 1.4 `chunk_manifest` 每块读 3 个文件 + 全量读音频字节 🔴 ✅已完成
- **位置**：`app/reading.py:175-208` `chunk_manifest()`：每块调 `self.audio.get(book_id, key)`（`audio_store.py:174`：exists×2 + **把整个 .audio 读进内存**）+ `self._cached_duration()`（`reading.py:485`：再读一次 .json）。
- **问题**：1000 块的书 = 3000 次文件操作 + 上百 MB 读盘。打开书/换章都触发。
- **修法**：
  1. `BookAudioStore` 加 `list_cached_keys(book_id) -> set[str]`（一次 `os.listdir(chunks_dir)` 过滤 `.audio`）和 `get_meta(book_id, key) -> dict|None`（只读 .json，不读 .audio）。
  2. `chunk_manifest` 用 listdir 得 key 集合；命中的块用 `get_meta` 拿 durationMs/content_type，**不再读音频字节**（manifest 不需要字节，只需 cached 标记 + 时长 + 类型）。
  3. 未命中块 duration 用 `estimate_chunk_ms`。
- **验证**：打开大书 manifest 耗时显著下降；`tests/test_audio_store.py` 补 list_cached_keys/get_meta 用例。

### 1.5 书签点击（暂停/未播放时）不定位 🟡 ✅已完成
- **位置**：`web/app.js:779-784` `refreshBookmarks()` 里 `ch.onclick`：只有 `if (wasPlaying) startPlayback(...)`，无 else 分支。
- **问题**：暂停/未播放时点书签只 `renderChapter` 切章，不跳到书签句、不调 `/api/open`，与 `seekToPercent`（`app.js:564`，有 else 分支）行为不一致。
- **修法**：仿照 `seekToPercent` 的 else 分支——未播放时：`api.send("/api/open", {bookId, chapter:b.c, sentence:b.s})` + `markReadUpTo(b.s)` + 高亮当前句 + `autoScrollTo` + 更新 `S.lastSentence/S.lastHighlight`。
- **验证**：暂停时点书签应跳到对应句并高亮。

### 1.6 `library()` 排序每本书重读整个 progress.json 🟡 ✅已完成
- **位置**：`app/store.py:102` `_sort_key()` 对每本调 `self.progress(b.id)`，每次都 `_read_json(self.progress_file)` 全量读文件（`store.py:198`）。
- **修法**：`library()` 里读一次 progress.json 成 dict，传给排序键函数；或 `progress()` 内部加进程内缓存（progress.json mtime 变化才重读）。推荐后者，`save_progress/_remove_progress` 时失效。
- **验证**：`/api/library` 在大书架下文件读取次数 = 1。

### 1.7 KTV 高亮每帧重建 DOM 🟢 ✅已完成
- **位置**：`web/app.js:404-414` `onHighlight()`：hotIdx 变化时 `p.textContent = ""` 销毁全部子节点再重建 span + textNode。
- **修法**：复用已有 `.hot-part` span——若存在只改 `span.textContent` 和尾随 textNode 的 `nodeValue`，避免销毁重建。注意换句时（`app.js:386-397`）已有展平逻辑，保留。
- **验证**：播放时长句高亮流畅，无闪烁。

---

## 阶段 2 · 功能缺口（后端已做、前端没接）

### 2.1 归档文件 UI 🔴（最明显的半成品） ✅已完成
- **现状**：后端 `app/api.py:406-415` 已有 `GET /api/archives/{book_id}`（列表：model/name/size/mtime）和 `GET /api/archives/{book_id}/file?name=`（下载）；`SessionArchive` 每次播放周期落盘 WAV/压缩文件。但前端 **零调用**（grep `archives` 在 web/ 无结果）。
- **修法**：
  1. 阅读器 header 加「归档」按钮（或书架卡片菜单），弹侧边面板/弹窗列出本书归档。
  2. 列表项：时间、模型、大小；操作：播放（内嵌 `<audio controls>` 或复用 player）、下载（`<a download>` 指向 file 端点）、删除（需后端补 `DELETE /api/archives/{book_id}/file`）。
  3. 后端补删除端点（`audio_store.py` 加 `delete_archive(book_id, name)`，注意 basename 防穿越）。
- **验证**：播放一段→暂停→归档面板能看到新文件并能播放/下载/删除。

### 2.2 书架搜索 🟠 ✅已完成
- **修法**：书架 header 加搜索框（`<input>`），前端过滤 `S.library`（按 title/author 包含匹配，大小写不敏感），重渲染 grid。数据已全在内存，无需后端。Esc 清空。
- **验证**：多本书时输入关键字即时过滤。

### 2.3 书籍编辑 / 重新解析 🟠 ✅已完成
- **现状**：书名来自文件名，不能改；`sources/<id>.<ext>` 留着原文件「便于以后重新解析」但无入口（`store.py:166 source_file` 已有）。
- **修法**：
  1. 后端：`PATCH /api/book/{id}`（改 title/author）；`POST /api/book/{id}/reparse`（从 source_file 重新解析，重建 chapters，**保留进度/书签/ID**，清 chunk 缓存可选）。
  2. 前端：书架卡片 hover 菜单或阅读器里加「编辑书名」「重新解析」。
- **验证**：改名后书架即时更新；重解析后章节正常、进度保留。

### 2.4 Profile 增删改的 prompt() 弹窗替换 🟡 ✅已完成
- **位置**：`web/app.js:996`（新增 `prompt`）、`app.js:1006`（重命名 `prompt`）；删除书籍用 `confirm`（`app.js:192`）可保留或一并美化。
- **修法**：改成内联小表单（设置弹窗内展开一行 input+确定/取消），风格与现有设置一致。README 提过「去掉 prompt 弹窗」的方向（模型列表已改 datalist），保持一致。
- **验证**：新增/重命名 Profile 不再出现浏览器原生弹窗。

---

## 阶段 3 · 界面 / 体验改进

### 3.1 播放条「剩余时间」 🟠 ✅已完成
- **数据**：`chunks[].durationMs`（manifest 已有，含估算值）；`S.chunks` 全在前端。
- **修法**：累加当前 chunk 之后所有 hasText 块的 durationMs（已缓存用真值，未缓存用估算），除以 speed，显示「还剩 X 分 X 秒」。放在 `#progress-chapter` 旁或进度条 label 区。每次 highlight 更新（节流）。
- **验证**：播放中剩余时间合理递减，变速后重算。

### 3.2 快捷键帮助面板 🟡 ✅已完成
- **修法**：`?` 键（或 header 一个 `?` 按钮）弹出浮层，列出 README「快捷键」表格内容（Space/←→/PageUp/Down/b/o/i/Esc）。样式复用 `.modal`。
- **验证**：阅读器/书架按 `?` 弹出，Esc 关闭。

### 3.3 书架卡片「正在播放」指示 🟢 ✅已完成
- **修法**：`renderLibrary` 时若 `info.id === S.lastPlayed?.id` 或服务端 `bookId` 匹配，卡片加播放中角标/边框高亮。
- **验证**：打开书后回书架，该卡片有标识。

### 3.4 导入大文件进度/提示 🟡 ✅已完成
- **现状**：`importFiles`（`app.js:239`）只有「导入中… 1/3：文件名」，大 PDF 解析几十秒像卡死。
- **修法**：loading 文案加「大文件解析可能需数十秒」提示 + 已耗时计时（setInterval 每秒更新）；单文件也显示文件名。后端若 1.1 修了线程池，UI 不会因阻塞而假死。
- **验证**：导入大 PDF 时 overlay 有计时且在走。

### 3.5 主题跟随系统 🟢 ✅已完成
- **修法**：设置加「跟随系统」主题选项（第 5 个 theme id=`auto`）；`applyTheme` 里若 `auto` 则按 `matchMedia("(prefers-color-scheme: light)")` 选 paper/dark；监听 change 事件实时切换。后端 THEMES 加 auto 项或前端特判。
- **验证**：切系统主题页面跟随。

### 3.6 缓冲失败「重试」按钮 🟡 ✅已完成
- **现状**：`player.js` `fetchChunk` 重试 3 次后 emit error，只 toast（`app.js:1252`），用户得手动切章才能重试。
- **修法**：error 时 buffer-status 区显示「重试」按钮，点击重新 `playFrom` 当前位置（或重新 fetch 当前 chunk）。
- **验证**：断网→播放→报错→恢复网络→点重试能续播。

### 3.7 api_key 明文回传 + --host 安全警告 🟡 ✅已完成
- **位置**：`app/settings.py:190` `to_json()` 含 `api_key`；`GET /api/settings` 回传明文；`app/main.py:45` `--host` 可绑 0.0.0.0 无鉴权。
- **修法**：
  1. `GET /api/settings` 返回 `tts.hasKey: true/false` 替代明文 key（前端设置页 key 输入框 placeholder 显示「已配置」，留空=不改）；`PUT` 时 key 为空串则保留原值。
  2. `main.py` 当 host 非 127.0.0.1/localhost 时打印醒目警告「API 无鉴权，局域网可控播放/读配置」。
  3. README 补安全说明。
- **验证**：GET settings 不再含明文 key；改其它字段不会清掉 key。

---

## 阶段 4 · 新功能

### 4.1 单句循环 / AB 重复 🟠 ✅已完成（单句循环；跨句/AB 留二期）
- **修法**：播放器加 `loopSentence` 开关（UI：播放条一个循环按钮）。`player.js` `_onChunkEnded`/tick 里：若开启且当前句播完（position 越过句子末尾），回绕到句首重播（用 `charToChunkOffset` 定位）。跨句循环（连播 N 句）可作为二期。
- **验证**：开循环后单句反复朗读。

### 4.2 首尾静音裁剪 🟡 ✅已完成
- **修法**：`player.js` `fetchChunk` 解码后分析 AudioBuffer 首尾（RMS 阈值），裁掉静音段，调整 `charToChunkOffset` 的映射（记录裁剪偏移）。或后端合成后裁（影响缓存 key 一致性，慎）。前端裁更安全。
- **验证**：块间停顿感减轻。

### 4.3 响度归一化 🟢 ✅已完成
- **修法**：解码后按 peak/RMS 归一到目标电平（如 -14 LUFS 近似：peak 归一即可），`_keepBuffer` 前处理。注意变速不影响。
- **验证**：不同块音量一致。

### 4.4 TXT 封面生成 🟢 ✅已完成
- **现状**：TXT 无封面，书架用首字渐变占位（`app.js:162 placeholder()`）。
- **修法**：导入 TXT/MD 且无封面时，后端用 PIL（需加依赖）或前端 canvas 生成书名封面图存 covers/；或纯前端：书架占位already好看，可选生成真图。优先级低。
- **验证**：无封面 TXT 导入后书架有图。

### 4.5 导入去重提示 🟡 ✅已完成
- **修法**：导入时计算源文件 hash（md5/sha1），`BookStore` 索引记录 sourceHash；重复时返回提示（或覆盖/跳过/另存选项）。前端 toast「已存在《同名》」。
- **验证**：同一文件导入两次有提示。

### 4.6 收听统计 🟢 ✅已完成
- **修法**：`progress.json` 或新 `stats.json` 记录每书累计收听 ms、每日收听 ms；设置页或书架显示「今日收听 X 分钟」。`report_progress` 时累加（按时间差）。
- **验证**：听一段后统计增加。

---

## 阶段 5 · 工程化

### 5.1 API 集成测试 🟠 ✅已完成
- **现状**：58 个测试全是单元级（parser/chunker/store/tts/audio_store/deadlocks），无路由测试。
- **修法**：加 `tests/test_api.py`，用 `fastapi.testclient.TestClient` + 临时数据目录（monkeypatch `AUDIOBOOK_DATA`）覆盖：import（txt）→ library → open → play → report → state → progress → bookmarks → archives → settings → storage/clear。用现有测试 fixture 风格（`tests/conftest.py`）。
- **验证**：`pytest tests/ -q` 全过且覆盖主要路由。

### 5.2 app.js 拆模块 🟢 ✅已完成（core/shelf/reader/settings/app 五个经典脚本，按序加载）
- **修法**：拆 `web/shelf.js / reader.js / settings.js / player.js(已有)`，`<script type="module">` 或保持全局函数挂 window。无构建步骤。非紧急，放最后。
- **验证**：页面功能不变。

### 5.3 README 截图 / GIF 🟢 ✅已完成（docs/screenshots 四张：书架/阅读器/设置/快捷键）
- **修法**：跑起来截书架/阅读器/KTV 高亮/设置图，放 `docs/` 或 GitHub，README 引用。需要手动截图（agent 可生成占位说明）。
- **验证**：README 渲染有图。

---

## 进度日志（每次 commit 追加一行）

| 日期 | 项 | commit |
|---|---|---|
| 2026-12-27 | 阶段0：建仓 + plan.md | 80412d8 |
| 2026-12-27 | 1.1 import 阻塞 event loop → 线程池 | 33d6c59 |
| 2026-12-27 | 1.2 state 轮询 os.walk → total_bytes TTL 缓存 | 16a74cc |
| 2026-12-27 | 1.3 书架进度 N+1 → 批量端点 /api/progress | 199eff9 |
| 2026-12-27 | 1.4 chunk_manifest 读盘优化（list_cached 只读 meta） | 7f6e17c |
| 2026-12-27 | 1.5 书签暂停时点击不定位 → 补 else 分支 | 06ca014 |
| 2026-12-27 | 1.6 library() 排序读盘 → _progress_raw 缓存 | a07eef0 |
| 2026-12-27 | 1.7 KTV 高亮复用 span/textNode | 7960efb |
| 2026-12-27 | 2.1 归档 UI（侧栏列表/试听/下载/删除 + DELETE 端点） | a8596f5 |
| 2026-12-27 | 2.2 书架搜索（书名/作者过滤 + / 聚焦） | dd46e1f |
| 2026-12-27 | 2.3 书籍编辑 + 重新解析（PATCH/reparse + 编辑弹窗） | 85ed77a |
| 2026-12-27 | 2.4 Profile 新建/重命名改内联表单（去 prompt） | e07336c |
| 2026-12-27 | 3.1 播放条剩余时间 | d8286e2 |
| 2026-12-27 | 3.2 快捷键帮助面板 | fddf84b |
| 2026-12-27 | 3.3 书架卡片「继续收听」高亮与角标 | 88c7551 |
| 2026-12-27 | 3.4 导入加载提示（大小/耗时/大文件说明）+ accept 补 xhtml | 0c79b77 |
| 2026-12-27 | 3.5 主题跟随系统（theme=auto） | aec78b0 |
| 2026-12-27 | 3.6 缓冲失败重试按钮 + player 统一失败处理 | 32ab6ff |
| 2026-12-27 | 3.7 api_key 明文回传 + --host 安全警告 | 5d33748 |
| 2026-12-27 | 4.1 单句循环 | 6b42c22 |
| 2026-12-27 | 4.2 首尾静音裁剪（前端解码后 RMS 帧裁剪） | 0819f34 |
| 2026-12-27 | 4.3 响度归一化（峰值 -1 dBFS） | 5c66fc9 |
| 2026-12-27 | 4.4 TXT/MD SVG 封面生成（随书名/作者更新） | 870eb91 |
| 2026-12-27 | 4.5 导入去重（SHA-1 + duplicate 标记 + toast） | fd42482 |
| 2026-12-27 | 4.6 收听统计（stats.json + /api/stats + 书架今日收听） | 260e4c7 |
| 2026-12-27 | 5.1 API 集成测试（tests/test_api.py，81 passed） | aebc02c |
| 2026-12-27 | 5.2 app.js 拆分为 core/shelf/reader/settings/app | 026e41f |
| 2026-12-27 | 5.3 README 截图（书架/阅读器/设置/快捷键） | 6cf3313 |