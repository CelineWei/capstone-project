/* Speech-only adapter. No booking, account, RAG or LINE logic. */
(function (root) {
  "use strict";
  const base = root.location.protocol.startsWith("http") ? root.location.origin : "http://127.0.0.1:8000";
  let language = "zh", active = null, generation = 0, playback = null;
  const defaults = { playbackRate: 1.08, taigiPauseMs: 1800, mandarinPauseMs: 1300 };
  let preferences = { ...defaults };
  function configure(options = {}, persist = true) {
    const bounded = (value, fallback, min, max) => Number.isFinite(Number(value)) ? Math.max(min, Math.min(max, Number(value))) : fallback;
    preferences = {
      playbackRate: bounded(options.playbackRate ?? preferences.playbackRate, defaults.playbackRate, 0.8, 1.35),
      taigiPauseMs: bounded(options.taigiPauseMs ?? preferences.taigiPauseMs, defaults.taigiPauseMs, 1000, 3000),
      mandarinPauseMs: bounded(options.mandarinPauseMs ?? preferences.mandarinPauseMs, defaults.mandarinPauseMs, 1000, 3000)
    };
    if (persist) { try { root.localStorage?.setItem("speechPreferencesV2", JSON.stringify(preferences)); } catch (_) {} }
    if (playback?.audio) playback.audio.playbackRate = preferences.playbackRate;
    return { ...preferences };
  }
  try { configure(JSON.parse(root.localStorage?.getItem("speechPreferencesV2") || "{}"), false); } catch (_) {}
  const pending = new Set();
  const emit = (name, detail) => root.dispatchEvent(new CustomEvent(name, { detail }));
  const feedback = (message) => emit("speech-feedback", { message });
  const busy = (id, value) => {
    value ? pending.add(id) : pending.delete(id);
    emit("taigi-asr-status", { busy: pending.size > 0 });
  };
  function cancelSpeech() {
    generation++;
    if (playback) {
      playback.controller.abort();
      playback.cancel?.();
      playback = null;
    }
    root.speechSynthesis?.cancel();
  }
  function cancelAll() {
    cancelSpeech();
    active?.abort();
  }
  function finishPlayback(p, result) {
    if (p.finished) return;
    p.finished = true;
    clearTimeout(p.timer);
    if (p.audio) { p.audio.pause(); p.audio.removeAttribute("src"); p.audio.load(); }
    if (p.url) URL.revokeObjectURL(p.url);
    if (playback === p) playback = null;
    p.resolve(result);
  }
  function nativeVoice(lang) {
    const voices = root.speechSynthesis?.getVoices() || [];
    const norm = (v) => String(v.lang || "").toLowerCase().replace(/_/g, "-");
    if (lang === "taigi") return voices.find(v => /^(nan|nan-tw|nan-hant-tw)$/.test(norm(v)));
    return voices.find(v => norm(v) === "zh-tw") || voices.find(v => /^zh/.test(norm(v)));
  }
  function splitText(text, size = 220) {
    const result = []; let chunk = "";
    for (const part of String(text).split(/(?<=[。！？；\n])/u)) {
      if (chunk && chunk.length + part.length > size) { result.push(chunk); chunk = ""; }
      let rest = part;
      while (rest.length > size) {
        if (chunk) { result.push(chunk); chunk = ""; }
        result.push(rest.slice(0, size)); rest = rest.slice(size);
      }
      chunk += rest;
    }
    if (chunk.trim()) result.push(chunk);
    return result.filter(t => t.trim());
  }
  async function speak(text, lang = language) {
    cancelSpeech();
    const id = generation;
    if (!String(text || "").trim()) return { ok: true, cancelled: false };
    return new Promise(resolve => {
      const p = { controller: new AbortController(), resolve, finished: false };
      playback = p;
      p.cancel = () => finishPlayback(p, { ok: false, cancelled: true });
      const fail = message => {
        if (id !== generation || p.finished) return;
        feedback(message);
        p.controller.abort();
        root.speechSynthesis?.cancel();
        finishPlayback(p, { ok: false, cancelled: false });
      };
      (async () => {
        // Some browsers populate installed voices asynchronously.
        let voice = lang === "zh" ? nativeVoice(lang) : null;
        if (lang === "zh" && !voice && root.speechSynthesis) {
          await new Promise(r => setTimeout(r, 180));
          voice = nativeVoice(lang);
        }
        for (const part of splitText(text)) {
          if (p.finished || id !== generation) return;
          if (lang === "zh") {
            if (!root.speechSynthesis) throw new Error("此瀏覽器無法朗讀，請查看畫面文字。");
            await new Promise((done, reject) => {
              const utterance = new SpeechSynthesisUtterance(part);
              p.utterance = utterance; // Keep alive until onend (Chrome).
              utterance.lang = lang === "taigi" ? "nan-TW" : "zh-TW";
              if (voice) utterance.voice = voice;
              utterance.rate = preferences.playbackRate;
              utterance.onend = done;
              utterance.onerror = () => reject(new Error("語音播放失敗，請查看畫面文字。"));
              p.timer = setTimeout(() => reject(new Error("語音播放逾時，請再按一次語音。")), 120000);
              root.speechSynthesis.speak(utterance);
            });
            clearTimeout(p.timer);
          } else {
            // Taigi always uses the local MMS backend; no cloud/native fallback.
            p.timer = setTimeout(() => p.controller.abort(), 130000);
            const response = await fetch(`${base}/api/speech/tts`, {
              method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ text: part, lang }), signal: p.controller.signal
            });
            if (!response.ok) {
              const error = await response.json().catch(() => ({}));
              throw new Error(error.message || "台語朗讀暫時無法使用，請查看畫面文字。");
            }
            const blob = await response.blob();
            if (id !== generation || p.finished) return;
            clearTimeout(p.timer);
            p.url = URL.createObjectURL(blob);
            p.audio = new Audio(p.url);
            p.audio.playbackRate = preferences.playbackRate;
            p.audio.preservesPitch = true;
            await new Promise((done, reject) => {
              p.audio.onended = done;
              p.audio.onerror = () => reject(new Error("音訊無法播放，請查看畫面文字。"));
              p.timer = setTimeout(() => reject(new Error("語音播放逾時。")), 120000);
              p.audio.play().catch(() => reject(new Error("請先點一下畫面，再啟用語音播放。")));
            });
            clearTimeout(p.timer);
            p.audio.pause(); p.audio.removeAttribute("src"); p.audio.load(); p.audio = null;
            URL.revokeObjectURL(p.url); p.url = null;
          }
        }
        if (id === generation && !p.finished) finishPlayback(p, { ok: true, cancelled: false });
      })().catch(error => fail(error.name === "AbortError" ? "語音服務逾時，請重試。" : error.message));
    });
  }

  class Recognition {
    constructor() {
      this.language = language; // Snapshot; existing callers may assign lang=zh-TW.
      this.lang = this.language === "taigi" ? "nan-TW" : "zh-TW";
      this.interimResults = false;
      this.maxAlternatives = 1;
      this.context = [];
      this.purpose = "medical";
      this.onresult = this.onerror = this.onend = null;
      this._ended = false; this._started = false; this._stopped = false;
    }
    _cleanup() {
      clearInterval(this._vadTimer); clearTimeout(this._requestTimer); clearTimeout(this._limitTimer);
      this._stream?.getTracks().forEach(t => t.stop());
      this._stream = null;
      this._ctx?.close().catch(() => {}); this._ctx = null;
    }
    _end(error, result) {
      if (this._ended) return;
      this._ended = true;
      this._cleanup();
      busy(this, false);
      if (active === this) active = null;
      try {
        if (result) this.onresult?.(result);
        else if (error) { feedback(error.message); this.onerror?.(error); }
      } finally { this.onend?.(); }
    }
    async start() {
      if (this._started) throw new Error("錄音已啟動");
      this._started = true;
      cancelSpeech();
      active?.abort(); active = this;
      feedback("");
      if (!navigator.mediaDevices?.getUserMedia || !root.MediaRecorder) {
        this._end({ error: "not-supported", message: "此瀏覽器不支援錄音，請使用 Chrome／Safari，並以 HTTPS 或 localhost 開啟。" }); return;
      }
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: {
          echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1
        }});
        if (this._ended || this._stopped) { stream.getTracks().forEach(t => t.stop()); this._end(); return; }
        this._stream = stream;
        const mime = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4", "audio/webm"].find(t => MediaRecorder.isTypeSupported?.(t));
        const recorder = this._recorder = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
        const chunks = []; let bytes = 0;
        recorder.ondataavailable = event => {
          if (event.data.size) { chunks.push(event.data); bytes += event.data.size; }
          if (bytes > 10 * 1024 * 1024) { this.abort(); feedback("錄音太長，請分段使用。"); }
        };
        recorder.onerror = () => { this.abort(); feedback("錄音發生錯誤，請重新錄製。"); };
        recorder.onstop = () => {
          this._cleanup();
          if (this._ended) return;
          if (!bytes) { this._end({ error: "no-speech", message: "沒有錄到聲音，請重試。" }); return; }
          this._send(new Blob(chunks, { type: recorder.mimeType || "audio/webm" }));
        };
        recorder.start(250);
        this._watchSilence();
        this._limitTimer = setTimeout(() => this.stop(), 30000);
      } catch (error) {
        this._end({ error: error.name === "NotAllowedError" ? "not-allowed" : "audio-capture",
          message: error.name === "NotAllowedError" ? "請允許瀏覽器使用麥克風，再重新錄音。" : "無法啟動麥克風，請確認裝置未被其他程式占用。" });
      }
    }
    _watchSilence() {
      try {
        const Ctx = root.AudioContext || root.webkitAudioContext;
        this._ctx = new Ctx(); this._ctx.resume().catch(() => {});
        const analyser = this._ctx.createAnalyser(); analyser.fftSize = 1024;
        this._ctx.createMediaStreamSource(this._stream).connect(analyser);
        const samples = new Uint8Array(analyser.fftSize);
        const began = Date.now(); let lastVoice = 0, floor = 0.002, voiced = 0;
        this._vadTimer = setInterval(() => {
          analyser.getByteTimeDomainData(samples);
          let square = 0;
          for (const value of samples) square += ((value - 128) / 128) ** 2;
          const rms = Math.sqrt(square / samples.length), now = Date.now();
          if (!lastVoice) floor = Math.min(0.008, floor * 0.95 + Math.min(rms, 0.008) * 0.05);
          const threshold = Math.max(0.004, Math.min(0.025, floor * 2.4));
          if (rms > threshold) { voiced++; if (voiced >= 2) lastVoice = now; } else voiced = 0;
          if ((lastVoice && now - lastVoice > (this.language === "taigi" ? preferences.taigiPauseMs : preferences.mandarinPauseMs)) || (!lastVoice && now - began > 8000)) this.stop();
        }, 80);
      } catch (_) { /* Manual stop and 30-second cap remain available. */ }
    }
    async _send(blob) {
      if (this._ended) return;
      busy(this, true);
      this._controller = new AbortController();
      this._requestTimer = setTimeout(() => this._controller.abort(), 180000);
      try {
        const response = await fetch(`${base}/api/asr?lang=${encodeURIComponent(this.language)}`, {
          method: "POST", headers: { "Content-Type": blob.type,
            "X-Speech-Purpose": this.purpose === "identity" ? "identity" : "medical",
            "X-Speech-Context": encodeURIComponent((this.context || []).slice(0, 15).join("、").slice(0, 180)) },
          body: blob, signal: this._controller.signal
        });
        const data = await response.json();
        if (this._ended) return;
        if (!response.ok || data.status !== "success") {
          this._end({ error: data.code || "network", message: data.message || "語音辨識暫時無法使用。" }); return;
        }
        if (!data.text?.trim()) { this._end({ error: "no-speech", message: "沒有聽清楚內容，請靠近麥克風再說一次。" }); return; }
        const alternative = { transcript: data.text, confidence: 0 };
        const result = [alternative]; result.isFinal = true;
        this._end(null, { resultIndex: 0, results: [result], needsConfirmation: data.needs_confirmation !== false,
          qualityFlags: data.quality_flags || [], language: data.language });
      } catch (error) {
        if (!this._ended) this._end({ error: error.name === "AbortError" ? "timeout" : "network",
          message: error.name === "AbortError" ? "辨識逾時，首次使用可能正在下載模型，請稍後重試。" : "無法連線語音後端，請確認後端已啟動。" });
      }
    }
    stop() {
      if (this._ended || this._stopped) return;
      this._stopped = true;
      if (this._recorder?.state !== "inactive" && this._recorder) this._recorder.stop();
    }
    abort() {
      if (this._ended) return;
      this._controller?.abort();
      if (this._recorder && this._recorder.state !== "inactive") this._recorder.stop();
      this._end(); // no result/error callback and no late callback after cancellation
    }
  }
  root.SpeechEngine = { Recognition, speak, cancel: cancelAll, splitText, configure,
    getPreferences: () => ({ ...preferences }),
    setLanguage(value) { cancelAll(); language = value === "taigi" ? "taigi" : "zh"; feedback(""); },
    status: async () => {
      const response = await fetch(`${base}/api/speech/status`, { cache: "no-store" });
      if (!response.ok) throw new Error("無法取得語音狀態");
      return { ...(await response.json()), browser_taigi_voice: nativeVoice("taigi")?.name || null };
    }
  };
  root.addEventListener?.("pagehide", cancelAll);
})(window);
