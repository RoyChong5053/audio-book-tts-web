/* 听书 · AudioBook Web —— 播放引擎
 *
 * 浏览器侧的「连续播放通道」：按 chunk 顺序取音频、Web Audio 无缝排程、
 * playbackRate 本机变速、按字符权重把音频进度换算成 KTV 高亮位置。
 * 对应 Android 版 player/AudioPlayer.kt + ReadingController 的进度/权重部分。
 */

"use strict";

const WEIGHT_SENTENCE_END = 3.5; // 。！？!?\n
const WEIGHT_COMMA = 1.5;        // ，、；：,;:…
const INITIAL_PRELOAD_MS = 20_000; // 开口前至少缓冲这么多
const KEEP_BUFFERS = 6;
const LOOKAHEAD_SEC = 3.5; // 当前块还剩这么多秒时，提前取下一块并排进 Web Audio 时间轴

function charWeight(ch) {
  if ("。！？!?\n".includes(ch)) return WEIGHT_SENTENCE_END;
  if ("，、；：,;:…".includes(ch)) return WEIGHT_COMMA;
  return 0;
}

class AudioBookPlayer {
  constructor() {
    this.ctx = null;
    this.book = null;        // {chapters:[{title,text,sentences:[[t,s,e],...]}]}
    this.chunks = [];        // 服务端 manifest
    this.speed = 1;
    this.playing = false;
    this.paused = false;
    this._pausePos = null;
    this.currentChunk = -1;
    this.currentSource = null;
    this.currentBuffer = null;
    this.currentStartWhen = 0;   // ctx 时间轴上 source.start 的 when
    this.currentStartOffset = 0; // buffer 内偏移（秒）
    this.nextStartWhen = 0;
    this._scheduled = null;      // 已排进时间轴的下一块 { chunkIdx, buf, source, offset, startWhen, endWhen, epoch }
    this._scheduling = null;     // 正在提前取下一块的 token
    this.weightsCache = new Map();
    this.buffers = new Map();    // chunkIndex -> AudioBuffer
    this.pendingFetch = new Map();
    this.fetchFailures = new Map();
    this.listeners = {};         // 事件名 -> fn
    this._raf = 0;
    this._lastReport = 0;
    this._lastChapter = -1;
    this._epoch = 0;
    this.finished = false;
    this.error = null;
    this.loopSentence = false; // 单句循环：当前句播完回绕到句首重播
    this._loopPending = false;
  }

  on(name, fn) { this.listeners[name] = fn; }
  emit(name, ...args) { const f = this.listeners[name]; if (f) f(...args); }

  /* ---------------- 加载 ---------------- */

  async load(bookJson, chunks, bookId) {
    this.stopSources();
    this.book = bookJson;
    this.chunks = chunks;
    this._bookId = bookId || "";
    this.weightsCache.clear();
    this.buffers.clear();
    this.pendingFetch.clear();
    this.fetchFailures.clear();
    this.currentChunk = -1;
    this.finished = false;
    this.error = null;
    this._lastChapter = bookJson.chapters.length ? 0 : -1;
  }

  /* ---------------- 权重 / 位置换算 ---------------- */

  weights(chapterIndex) {
    let cum = this.weightsCache.get(chapterIndex);
    if (cum) return cum;
    const text = this.book.chapters[chapterIndex]?.text || "";
    cum = new Float64Array(text.length + 1);
    let acc = 0;
    for (let i = 0; i < text.length; i++) {
      acc += 1 + charWeight(text[i]);
      cum[i + 1] = acc;
    }
    this.weightsCache.set(chapterIndex, cum);
    return cum;
  }

  weightIndex(cum, target) {
    const n = cum.length - 1;
    if (n <= 0) return 0;
    let lo = 0, hi = n;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (cum[mid] < target) lo = mid + 1; else hi = mid;
    }
    return lo;
  }

  /** chunk 内音频进度 fraction(0..1) → 章节字符偏移 */
  chunkFractionToChar(chapterIndex, chunk, fraction) {
    const cum = this.weights(chapterIndex);
    const lo = cum[Math.min(chunk.start, cum.length - 1)] || 0;
    const hi = cum[Math.min(chunk.end, cum.length - 1)] ?? lo;
    const target = lo + (hi - lo) * Math.max(0, Math.min(1, fraction));
    return this.weightIndex(cum, target);
  }

  /** 字符偏移 → chunk 内音频偏移（秒，buffer 时间） */
  charToChunkOffset(chapterIndex, chunk, charIdx, bufferDuration) {
    const cum = this.weights(chapterIndex);
    const lo = cum[Math.min(chunk.start, cum.length - 1)] || 0;
    const hi = cum[Math.min(chunk.end, cum.length - 1)] ?? lo;
    const at = cum[Math.min(Math.max(charIdx, chunk.start), cum.length - 1)] ?? lo;
    const span = hi - lo;
    const f = span > 0 ? Math.max(0, Math.min(1, (at - lo) / span)) : 0;
    return f * bufferDuration;
  }

  sentenceAt(chapterIndex, charIdx) {
    const sents = this.book.chapters[chapterIndex]?.sentences || [];
    if (!sents.length) return { index: 0, fraction: 0 };
    let lo = 0, hi = sents.length - 1;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (sents[mid][1] <= charIdx) lo = mid; else hi = mid - 1;
    }
    const s = sents[lo];
    const span = Math.max(1, s[2] - s[1]);
    return { index: lo, fraction: Math.max(0, Math.min(1, (charIdx - s[1]) / span)) };
  }

  /** 句 → chunk 下标 */
  chunkForSentence(chapterIndex, sentenceIndex) {
    let best = -1;
    for (let i = 0; i < this.chunks.length; i++) {
      const c = this.chunks[i];
      if (c.chapter !== chapterIndex) continue;
      if (sentenceIndex >= c.ss && sentenceIndex <= c.se) return i;
      if (best < 0 || Math.abs(c.ss - sentenceIndex) < Math.abs(this.chunks[best].ss - sentenceIndex)) best = i;
    }
    return best;
  }

  nextPlayable(fromIdx) {
    for (let i = fromIdx; i < this.chunks.length; i++) {
      if (this.chunks[i].hasText) return i;
    }
    return -1;
  }

  /* ---------------- 播放控制 ---------------- */

  ensureContext() {
    if (!this.ctx) {
      this.ctx = new (window.AudioContext || window.webkitAudioContext)();
    }
    if (this.ctx.state === "suspended") this.ctx.resume();
    return this.ctx;
  }

  /**
   * 从（章，句，字符偏移）开始播放。charOffset >= 0 时优先按字符偏移恢复
   * （大块中间恢复，与 Android 一致）。
   */
  async playFrom(chapterIndex, sentenceIndex, charOffset) {
    this.ensureContext();
    this.playing = true;
    this.paused = false;
    this.finished = false;
    this.error = null;
    this._pausePos = null;
    const epoch = ++this._epoch;
    this.stopSource();
    this.nextStartWhen = 0;

    let startChunk = -1;
    let targetChar = -1;
    if (charOffset >= 0) {
      targetChar = charOffset;
      const { index } = this.sentenceAt(chapterIndex, charOffset);
      startChunk = this.chunkForSentence(chapterIndex, index);
    } else {
      startChunk = this.chunkForSentence(chapterIndex, sentenceIndex);
      const sents = this.book.chapters[chapterIndex]?.sentences || [];
      targetChar = sents[sentenceIndex] ? sents[sentenceIndex][1] : 0;
    }
    if (startChunk < 0) {
      this.emit("error", "找不到可播放的位置");
      return;
    }
    startChunk = this.nextPlayable(startChunk);
    if (startChunk < 0) {
      this.emit("finished");
      return;
    }

    // 预加载：缓冲够 INITIAL_PRELOAD_MS 再开口（与 Android 一致）
    this.emit("state", this.stateObj());
    try {
      await this.preload(startChunk, epoch);
    } catch (e) {
      if (epoch === this._epoch) {
        this.playing = false;
        this.emit("error", `预加载失败：${e.message || e}`);
        this.emit("state", this.stateObj());
      }
      return;
    }
    if (epoch !== this._epoch || !this.playing) return;

    this.currentChunk = startChunk;
    try {
      await this._playChunkAt(startChunk, targetChar, epoch);
    } catch (e) {
      if (epoch === this._epoch) {
        this.playing = false;
        this.emit("error", `播放失败：${e.message || e}`);
        this.emit("state", this.stateObj());
      }
      return;
    }
    this._startTick();
  }

  async preload(startChunk, epoch) {
    // 统计从头开始已缓存的连续时长
    let buffered = 0;
    let i = startChunk;
    const total = this.chunks.length;
    while (i < total) {
      const c = this.chunks[i];
      if (!c.hasText) { i++; continue; }
      if (!c.cached) break;
      buffered += c.durationMs || 0;
      i++;
      if (buffered >= INITIAL_PRELOAD_MS) break;
    }
    // 首块必须就绪才能开口（失败向上抛，由 playFrom 统一报错）
    const first = this.chunks[startChunk];
    if (first && !first.cached) {
      this.emit("preloading", { buffered, total: total - startChunk });
      await this.fetchChunk(startChunk, epoch);
      this.chunks[startChunk].cached = true;
    }
    if (epoch === this._epoch) {
      this.emit("preloading", { buffered: Math.max(buffered, first ? first.durationMs || 0 : 0), total: total - startChunk });
    }
  }

  /** 播放某 chunk；charIdx >= 0 时按权重 seek 到块内对应位置 */
  async _playChunkAt(chunkIdx, charIdx, epoch) {
    const chunk = this.chunks[chunkIdx];
    if (!chunk) return;
    if (chunk.chapter !== this._lastChapter) {
      this._lastChapter = chunk.chapter;
      this.emit("chapter", chunk.chapter);
    }
    const buf = await this.fetchChunk(chunkIdx, epoch);
    if (epoch !== this._epoch) return;
    let offset = 0;
    if (charIdx >= 0 && chunk.start <= charIdx && charIdx <= chunk.end) {
      offset = this.charToChunkOffset(chunk.chapter, chunk, charIdx, buf.duration);
      if (offset >= buf.duration - 0.05) offset = 0; // 块尾溢出：从头（下一块会接上）
    }
    this._startSource(chunkIdx, buf, offset, epoch);
    this.emit("chunkStarted", chunkIdx);
  }

  _startSource(chunkIdx, buf, offset, epoch) {
    this.stopSource();
    const ctx = this.ensureContext();
    const src = ctx.createBufferSource();
    src.buffer = buf;
    src.playbackRate.value = this.speed;
    src.connect(ctx.destination);
    const when = Math.max(ctx.currentTime + 0.03, this.nextStartWhen || 0);
    this.currentChunk = chunkIdx;
    this.currentBuffer = buf;
    this.currentSource = src;
    this.currentStartWhen = when;
    this.currentStartOffset = offset;
    this.nextStartWhen = when + (buf.duration - offset) / this.speed;
    src.onended = () => {
      if (epoch !== this._epoch || this.currentSource !== src) return;
      this._onChunkEnded(epoch);
    };
    try { src.start(when, offset); } catch (e) { this.emit("error", String(e)); }
  }

  /** 把下一块提前排进 Web Audio 时间轴（从当前块结束的瞬间开始，零间隙） */
  _scheduleNextSource(chunkIdx, buf, offset, epoch) {
    const ctx = this.ensureContext();
    const src = ctx.createBufferSource();
    src.buffer = buf;
    src.playbackRate.value = this.speed;
    src.connect(ctx.destination);
    const when = Math.max(ctx.currentTime + 0.02, this.nextStartWhen || 0);
    const endWhen = when + (buf.duration - offset) / this.speed;
    src.onended = () => {
      if (epoch !== this._epoch || this.currentSource !== src) return;
      this._onChunkEnded(epoch);
    };
    this._scheduled = {
      chunkIdx, buf, source: src, offset, startWhen: when, endWhen, epoch,
    };
    try { src.start(when, offset); } catch (e) {
      this._scheduled = null;
      this.emit("error", String(e));
    }
  }

  /** 当前块快播完时，提前取下一块并排程；每帧由 tick 轻量检查 */
  _maybeScheduleNext(epoch) {
    if (epoch !== this._epoch || !this.playing || this.paused) return;
    if (this.loopSentence) return; // 单句循环时不预排下一块（避免越过句尾）
    if (this._scheduled || this._scheduling || !this.currentSource || !this.ctx) return;
    const next = this.nextPlayable(this.currentChunk + 1);
    if (next < 0) return;
    const remaining = this.nextStartWhen - this.ctx.currentTime;
    if (remaining > LOOKAHEAD_SEC) return;
    const token = {};
    this._scheduling = token;
    this.fetchChunk(next, epoch).then((buf) => {
      if (this._scheduling === token) this._scheduling = null;
      if (epoch !== this._epoch || !this.playing || this.paused) return;
      if (this._scheduled) return;
      // 已经切走（例如等待期间被回退/拖动）就放弃
      if (this.currentChunk >= next) return;
      if (this.nextPlayable(this.currentChunk + 1) !== next) return;
      this._scheduleNextSource(next, buf, 0, epoch);
    }).catch(() => {
      if (this._scheduling === token) this._scheduling = null;
    });
  }

  async _onChunkEnded(epoch) {
    if (epoch !== this._epoch || !this.playing || this.paused) return;
    // 单句循环：块播完时也回绕到本块末句句首，不进入下一块
    if (this.loopSentence) {
      const pos = this.currentPosition();
      if (pos && this._maybeLoopSentence(pos)) return;
    }
    // 下一块已提前排好：无缝切到它（onended 由排程时挂的回调继续接力）
    if (this._scheduled) {
      const sch = this._scheduled;
      this._scheduled = null;
      this.currentChunk = sch.chunkIdx;
      this.currentBuffer = sch.buf;
      this.currentSource = sch.source;
      this.currentStartWhen = sch.startWhen;
      this.currentStartOffset = sch.offset;
      this.nextStartWhen = sch.endWhen;
      this.emit("chunkStarted", sch.chunkIdx);
      return;
    }
    const next = this.nextPlayable(this.currentChunk + 1);
    if (next < 0) {
      this.playing = false;
      this.finished = true;
      this.emit("finished");
      this.emit("state", this.stateObj());
      return;
    }
    // 下一块没来得及提前排程：边等边显示缓冲状态（回调式兜底，可能有间隙）
    this.currentChunk = next;
    this.nextStartWhen = 0;
    // 清掉结束的源：避免 tick 里的 _maybeScheduleNext 在缓冲失败时跳块续播
    this.currentSource = null;
    this.emit("buffering", true);
    try {
      await this._playChunkAt(next, -1, epoch);
    } catch (e) {
      this.emit("buffering", false);
      if (epoch === this._epoch) {
        this.playing = false;
        this.emit("error", `缓冲失败：${e.message || e}`);
        this.emit("state", this.stateObj());
      }
      return;
    }
    if (epoch === this._epoch) this.emit("buffering", false);
  }

  pause() {
    if (!this.playing || this.paused) return;
    this._pausePos = this.currentPosition(); // 停源之前先记下位置
    this.paused = true;
    this.stopSource();
    this.emit("state", this.stateObj());
  }

  async resume() {
    if (!this.playing || !this.paused) return;
    this.ensureContext();
    this.paused = false;
    this.nextStartWhen = 0;
    const epoch = ++this._epoch;
    // 优先用暂停时记下的位置（块内权重 seek），否则按当前状态推
    const pos = this._pausePos || this.currentPosition();
    this._pausePos = null;
    this.emit("state", this.stateObj());
    if (pos) {
      let chunkIdx = this.chunkForSentence(pos.chapter, pos.sentenceIndex);
      if (chunkIdx < 0) chunkIdx = this.nextPlayable(0);
      chunkIdx = this.nextPlayable(chunkIdx);
      if (chunkIdx >= 0) {
        this.currentChunk = chunkIdx;
        try {
          await this._playChunkAt(chunkIdx, pos.charIndex, epoch);
        } catch (e) {
          if (epoch === this._epoch) {
            this.playing = false;
            this.emit("error", `恢复播放失败：${e.message || e}`);
            this.emit("state", this.stateObj());
          }
          return;
        }
        this._startTick();
      }
    }
  }

  stop() {
    this._epoch++;
    this.playing = false;
    this.paused = false;
    this._pausePos = null;
    this.stopSources();
    this.currentChunk = -1;
    this._stopTick();
    this.emit("state", this.stateObj());
  }

  stopSources() {
    this.stopSource();
    this.currentBuffer = null;
    this.nextStartWhen = 0;
  }

  stopSource() {
    if (this._scheduled) {
      const sch = this._scheduled;
      this._scheduled = null;
      try { sch.source.onended = null; sch.source.stop(); } catch (e) { /* noop */ }
    }
    this._scheduling = null;
    if (this.currentSource) {
      try { this.currentSource.onended = null; this.currentSource.stop(); } catch (e) { /* noop */ }
      this.currentSource = null;
    }
  }

  setSpeed(r) {
    r = Math.max(0.5, Math.min(2, r));
    if (Math.abs(r - this.speed) < 0.001) return;
    if (this.currentSource && this.currentBuffer) {
      // 正在播：实时改 rate，并修正下一块的排程时间
      const bufTime = this.currentBufferTime();
      this.speed = r;
      this.currentSource.playbackRate.value = r;
      const remain = Math.max(0, this.currentBuffer.duration - bufTime);
      const newEnd = this.ctx.currentTime + remain / r;
      if (this._scheduled) {
        // 已排程的下一块按旧结束时间启动：取消后按新时间重新排
        const sch = this._scheduled;
        this._scheduled = null;
        try { sch.source.onended = null; sch.source.stop(); } catch (e) { /* noop */ }
        this.nextStartWhen = newEnd;
        this._scheduleNextSource(sch.chunkIdx, sch.buf, 0, this._epoch);
      } else {
        this.nextStartWhen = newEnd;
      }
    } else {
      this.speed = r;
    }
  }

  currentBufferTime() {
    if (!this.currentSource || !this.ctx) return 0;
    const wall = this.ctx.currentTime - this.currentStartWhen;
    return Math.max(0, Math.min(this.currentBuffer ? this.currentBuffer.duration : 0,
      this.currentStartOffset + wall * this.speed));
  }

  /** 当前播放位置（用于高亮 / 恢复 / 上报） */
  currentPosition() {
    // 暂停时源已停，保留暂停瞬间的位置（避免落在块首）
    if (this.paused && this._pausePos) return this._pausePos;
    if (this.currentChunk < 0 || !this.book) return null;
    const chunk = this.chunks[this.currentChunk];
    if (!chunk) return null;
    let fraction = 0;
    if (this.currentBuffer && this.currentSource && this.playing && !this.paused) {
      fraction = this.currentBufferTime() / Math.max(0.001, this.currentBuffer.duration);
    }
    const charIdx = this.chunkFractionToChar(chunk.chapter, chunk, fraction);
    const { index, fraction: sf } = this.sentenceAt(chunk.chapter, charIdx);
    return {
      chapter: chunk.chapter,
      sentenceIndex: index,
      sentenceFraction: sf,
      charIndex: charIdx,
      chunkIndex: this.currentChunk,
      chunkFraction: fraction,
    };
  }

  /* ---------------- 取块 / 解码 ---------------- */

  async fetchChunk(chunkIdx, epoch) {
    if (this.buffers.has(chunkIdx)) return this.buffers.get(chunkIdx);
    if (this.pendingFetch.has(chunkIdx)) return this.pendingFetch.get(chunkIdx);
    const p = this._fetchChunkInner(chunkIdx, epoch).finally(() => {
      this.pendingFetch.delete(chunkIdx);
    });
    this.pendingFetch.set(chunkIdx, p);
    return p;
  }

  async _fetchChunkInner(chunkIdx, epoch) {
    const chunk = this.chunks[chunkIdx];
    if (!chunk || !chunk.hasText) throw new Error("空块");
    const url = `/api/audio/${encodeURIComponent(this.bookIdForAudio())}/${chunk.key}`;
    let lastErr = null;
    for (let attempt = 0; attempt < 3; attempt++) {
      if (epoch !== this._epoch) throw new Error("已取消");
      try {
        const resp = await fetch(url);
        if (resp.status === 404) {
          // 服务端还没合成好：等一会再试（预取在后台跑）
          lastErr = new Error("音频尚未就绪");
          await sleep(1500 * (attempt + 1));
          continue;
        }
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const data = await resp.arrayBuffer();
        const ctx = this.ensureContext();
        let buf = await ctx.decodeAudioData(data);
        buf = this._trimSilence(buf);
        buf = this._normalizeBuffer(buf);
        this._keepBuffer(chunkIdx, buf);
        chunk.cached = true;
        return buf;
      } catch (e) {
        if (epoch !== this._epoch) throw new Error("已取消");
        lastErr = e;
        await sleep(800 * (attempt + 1));
      }
    }
    throw lastErr || new Error("取块失败");
  }

  /** 首尾静音裁剪：10ms 帧 RMS 定位有效语音段，保留 20ms 边距（无裁剪价值时原样返回） */
  _trimSilence(buf) {
    const chCount = buf.numberOfChannels;
    const len = buf.length;
    const sr = buf.sampleRate;
    if (!chCount || !len || !sr) return buf;
    const frame = Math.max(1, Math.round(sr * 0.01));
    const frames = Math.ceil(len / frame);
    const chans = [];
    for (let c = 0; c < chCount; c++) chans.push(buf.getChannelData(c));
    const rms = new Float32Array(frames);
    let peakRms = 0;
    for (let f = 0; f < frames; f++) {
      const a = f * frame, b = Math.min(len, a + frame);
      let sum = 0;
      for (let c = 0; c < chCount; c++) {
        const d = chans[c];
        for (let i = a; i < b; i++) sum += d[i] * d[i];
      }
      const r = Math.sqrt(sum / Math.max(1, (b - a) * chCount));
      rms[f] = r;
      if (r > peakRms) peakRms = r;
    }
    if (peakRms <= 0) return buf;
    const thresh = Math.max(0.002, peakRms * 0.05);
    let first = -1, last = -1;
    for (let f = 0; f < frames; f++) {
      if (rms[f] >= thresh) {
        if (first < 0) first = f;
        last = f;
      }
    }
    if (first < 0) return buf;
    const pad = Math.round(sr * 0.02);
    const start = Math.max(0, first * frame - pad);
    const end = Math.min(len, (last + 1) * frame + pad);
    // 裁剪收益太小或剩余太短（<100ms）就不裁
    if (start < sr * 0.01 && end > len - sr * 0.01) return buf;
    if (end - start < sr * 0.1) return buf;
    const ctx = this.ensureContext();
    const out = ctx.createBuffer(chCount, end - start, sr);
    for (let c = 0; c < chCount; c++) out.getChannelData(c).set(chans[c].subarray(start, end));
    return out;
  }

  /** 响度归一化：按峰值归一到约 -1 dBFS，让不同 chunk 音量一致（近静音不动） */
  _normalizeBuffer(buf) {
    const chCount = buf.numberOfChannels;
    const len = buf.length;
    if (!chCount || !len) return buf;
    const chans = [];
    let peak = 0;
    for (let c = 0; c < chCount; c++) {
      const d = buf.getChannelData(c);
      chans.push(d);
      for (let i = 0; i < len; i++) {
        const a = Math.abs(d[i]);
        if (a > peak) peak = a;
      }
    }
    const TARGET = 0.89; // ≈ -1 dBFS
    if (peak < 0.005) return buf;
    const gain = TARGET / peak;
    if (Math.abs(gain - 1) < 0.02) return buf;
    for (const d of chans) {
      for (let i = 0; i < len; i++) {
        d[i] = Math.max(-1, Math.min(1, d[i] * gain));
      }
    }
    return buf;
  }

  _keepBuffer(chunkIdx, buf) {
    this.buffers.set(chunkIdx, buf);
    if (this.buffers.size > KEEP_BUFFERS) {
      // 丢最老的（保留当前与之后的）
      for (const key of this.buffers.keys()) {
        if (key < this.currentChunk - 1) {
          this.buffers.delete(key);
          if (this.buffers.size <= KEEP_BUFFERS) break;
        }
      }
    }
  }

  bookIdForAudio() { return this._bookId || ""; }

  /* ---------------- 进度循环 ---------------- */

  _startTick() {
    this._stopTick();
    const epoch = this._epoch;
    const tick = () => {
      if (epoch !== this._epoch || !this.playing) return;
      this._raf = requestAnimationFrame(tick);
      if (this.paused) return;
      this._maybeScheduleNext(epoch);
      const pos = this.currentPosition();
      if (!pos) return;
      this.emit("highlight", pos);
      if (this.loopSentence) this._maybeLoopSentence(pos);
      const now = Date.now();
      if (now - this._lastReport > 3500) {
        this._lastReport = now;
        this.emit("progress", pos);
      }
    };
    this._raf = requestAnimationFrame(tick);
  }

  /** 单句循环：当前句已播到句尾字符之后 → 从该句句首重播 */
  _maybeLoopSentence(pos) {
    if (!this.playing || this.paused || this._loopPending || !this.book) return false;
    const sent = this.book.chapters[pos.chapter]?.sentences?.[pos.sentenceIndex];
    if (!sent) return false;
    if (pos.charIndex < sent[2]) return false; // 还没播到句尾
    const ci = this.chunkForSentence(pos.chapter, pos.sentenceIndex);
    if (ci < 0) return false;
    this._loopPending = true;
    this.nextStartWhen = 0;
    this.currentChunk = ci;
    this._playChunkAt(ci, sent[1], this._epoch)
      .catch(() => {})
      .finally(() => { this._loopPending = false; });
    return true;
  }

  _stopTick() {
    if (this._raf) cancelAnimationFrame(this._raf);
    this._raf = 0;
  }

  stateObj() {
    return {
      playing: this.playing && !this.paused,
      paused: this.paused,
      finished: this.finished,
      chunkIndex: this.currentChunk,
      chunkCount: this.chunks.length,
      speed: this.speed,
      error: this.error,
    };
  }

  /** 已缓存 chunk 数 / 总数（预加载提示用） */
  cachedStats() {
    let cached = 0, total = 0;
    for (const c of this.chunks) {
      if (!c.hasText) continue;
      total++;
      if (c.cached) cached++;
    }
    return { cached, total };
  }
}

function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }