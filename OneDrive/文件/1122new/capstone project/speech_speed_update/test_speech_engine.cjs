// Node's built-in test runner; mocked microphone/network/voices, no downloads.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const source = fs.readFileSync(__dirname + '/speech_engine.js', 'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));

function setup({ getMedia, fetch, voices = [], tts } = {}) {
  const events = [], streams = [], recorders = [], utterances = [];
  const stream = () => {
    const track = { stopped: false, stop() { this.stopped = true; } };
    const value = { getTracks: () => [track], track }; streams.push(value); return value;
  };
  class Recorder {
    static isTypeSupported(type) { return type === 'audio/mp4'; }
    constructor(stream, options) { this.stream = stream; this.mimeType = options?.mimeType || 'audio/webm'; this.state = 'inactive'; recorders.push(this); }
    start() { this.state = 'recording'; }
    stop() {
      this.state = 'inactive';
      queueMicrotask(() => {
        this.ondataavailable?.({ data: new Blob(['test'], { type: this.mimeType }) });
        this.onstop?.();
      });
    }
  }
  const synth = { getVoices: () => voices, cancel() {}, speak(u) { utterances.push(u); if (tts) tts(u); else queueMicrotask(() => u.onend?.()); } };
  const window = { location: { protocol: 'http:', origin: 'http://localhost:8000' },
    MediaRecorder: Recorder, speechSynthesis: synth,
    dispatchEvent(event) { events.push(event); }
  };
  const context = { window, navigator: { mediaDevices: { getUserMedia: getMedia || (async () => stream()) } },
    MediaRecorder: Recorder, Blob, URL, AbortController,
    CustomEvent: class { constructor(type, options) { this.type = type; this.detail = options.detail; } },
    SpeechSynthesisUtterance: class { constructor(text) { this.text = text; } },
    Audio: class { play() { queueMicrotask(() => this.onended?.()); return Promise.resolve(); } pause() {} removeAttribute() {} load() {} },
    setTimeout, clearTimeout, setInterval, clearInterval,
    fetch: fetch || (async () => ({ ok: true, json: async () => ({ status: 'success', text: '右膝蓋痛，沒有跌倒。', language: 'taigi', needs_confirmation: true }) }))
  };
  vm.runInNewContext(source, context);
  return { engine: window.SpeechEngine, events, streams, recorders, utterances, stream };
}

test('manual stop releases microphone, selects supported MP4, passes context, returns exactly once', async () => {
  let request;
  const env = setup({ fetch: async (url, options) => {
    request = { url, options };
    return { ok: true, json: async () => ({ status: 'success', text: '右膝蓋痛，沒有跌倒。', language: 'taigi', needs_confirmation: true }) };
  }});
  env.engine.setLanguage('taigi'); const rec = new env.engine.Recognition();
  rec.lang = 'zh-TW'; // Legacy callers must not accidentally change Taigi model.
  rec.context = ['膝蓋', '腳踝']; let result, ends = 0;
  rec.onresult = event => result = event;
  rec.onend = () => ends++;
  await rec.start(); rec.stop(); await tick(); await tick();
  assert.equal(env.recorders[0].mimeType, 'audio/mp4');
  assert.equal(env.streams[0].track.stopped, true);
  assert.match(request.url, /lang=taigi$/);
  assert.equal(decodeURIComponent(request.options.headers['X-Speech-Context']), '膝蓋、腳踝');
  assert.equal(result.results[0][0].transcript, '右膝蓋痛，沒有跌倒。');
  assert.equal(result.needsConfirmation, true);
  assert.equal(result.results[0][0].confidence, 0);
  assert.equal(ends, 1);
  rec.abort(); assert.equal(ends, 1);
});

test('cancel during recognition aborts HTTP and ignores late results', async () => {
  let resolveResponse, signal;
  const env = setup({ fetch: (url, options) => { signal = options.signal; return new Promise(r => resolveResponse = r); } });
  const rec = new env.engine.Recognition(); let results = 0, errors = 0, ends = 0;
  rec.onresult = () => results++; rec.onerror = () => errors++; rec.onend = () => ends++;
  await rec.start(); rec.stop(); await tick(); rec.abort();
  assert.equal(signal.aborted, true);
  resolveResponse({ ok: true, json: async () => ({ status: 'success', text: 'late' }) }); await tick();
  assert.equal(results, 0); assert.equal(errors, 0); assert.equal(ends, 1);
  assert.equal(env.events.filter(e => e.type === 'taigi-asr-status').at(-1).detail.busy, false);
});

test('cancel before microphone permission resolves stops late stream and ends once', async () => {
  let resolveStream;
  const env = setup({ getMedia: () => new Promise(r => resolveStream = r) });
  const rec = new env.engine.Recognition(); let ends = 0; rec.onend = () => ends++;
  const started = rec.start(); rec.abort();
  const stream = env.stream(); resolveStream(stream); await started;
  assert.equal(stream.track.stopped, true); assert.equal(ends, 1); assert.equal(env.recorders.length, 0);
});

test('switching language cancels old recognition, Mandarin selects local zh model', async () => {
  const env = setup(); env.engine.setLanguage('taigi'); const old = new env.engine.Recognition();
  let results = 0; old.onresult = () => results++; await old.start();
  env.engine.setLanguage('zh'); await tick();
  assert.equal(env.streams[0].track.stopped, true); assert.equal(results, 0);
  const next = new env.engine.Recognition(); assert.equal(next.language, 'zh');
});

test('denied microphone emits one useful error and ends once', async () => {
  const env = setup({ getMedia: async () => { const error = new Error(); error.name = 'NotAllowedError'; throw error; } });
  const rec = new env.engine.Recognition(); let ends = 0, errors = [];
  rec.onerror = event => errors.push(event); rec.onend = () => ends++;
  await rec.start();
  assert.equal(errors[0].error, 'not-allowed'); assert.match(errors[0].message, /允許/); assert.equal(ends, 1);
});

test('Taigi with only zh-TW voice uses genuine TTS endpoint and never Mandarin utterance', async () => {
  const calls = [];
  const env = setup({ voices: [{ name: 'Mandarin', lang: 'zh-TW' }], fetch: async (url, options) => {
    calls.push({ url, options }); return { ok: true, blob: async () => new Blob(['wav']) };
  }});
  const result = await env.engine.speak('左腳不會麻，右膝蓋痛三天。', 'taigi');
  assert.equal(result.ok, true); assert.equal(env.utterances.length, 0);
  assert.match(calls[0].url, /\/api\/speech\/tts$/);
  assert.deepEqual(JSON.parse(calls[0].options.body), { text: '左腳不會麻，右膝蓋痛三天。', lang: 'taigi' });
});

test('local backend failure is visible and does not pretend Taigi worked', async () => {
  const env = setup({ voices: [{ name: 'Mandarin', lang: 'zh-TW' }], fetch: async () => ({ ok: false, json: async () => ({ message: '本機台語引擎尚未安裝' }) }) });
  const result = await env.engine.speak('請問哪裡痛？', 'taigi');
  assert.equal(result.ok, false); assert.equal(result.cancelled, false);
  assert.equal(env.utterances.length, 0);
  assert.equal(env.events.filter(e => e.type === 'speech-feedback').at(-1).detail.message, '本機台語引擎尚未安裝');
});

test('even an installed nan voice uses the chosen local backend', async () => {
  const taigi = { name: 'Taigi', lang: 'nan-TW' }; let called = false;
  const env = setup({ voices: [taigi], fetch: async url => { called = true; assert.match(url,/api\/speech\/tts/); return {ok:true,blob:async()=>new Blob(['wav'])}; } });
  await env.engine.speak('你好', 'taigi');
  assert.equal(called,true); assert.equal(env.utterances.length,0);
});

test('cancelled playback never resumes prompt-then-listen callback', async () => {
  const env = setup({ voices: [{ name: 'Mandarin', lang: 'zh-TW' }], tts: () => {} });
  let autoListens = 0;
  const speaking = env.engine.speak('請回答問題', 'zh').then(result => { if (!result.cancelled) autoListens++; return result; });
  await tick(); env.engine.setLanguage('taigi');
  const result = await speaking;
  assert.equal(result.cancelled, true); assert.equal(autoListens, 0);
});

test('long TTS splits without losing/reordering content', () => {
  const env = setup(); const text = ('右膝蓋痛三天，左腳沒有麻。').repeat(80);
  const chunks = env.engine.splitText(text);
  assert.equal(chunks.join(''), text); assert.ok(chunks.every(part => part.length <= 220));
});

test('new recording aborts previous recorder so two microphones cannot run', async () => {
  const env = setup(); const old = new env.engine.Recognition(); await old.start();
  const next = new env.engine.Recognition(); await next.start(); await tick();
  assert.equal(env.streams[0].track.stopped, true); assert.equal(old._ended, true); next.abort();
});



test('playback speed is configurable and bounded; slow speakers can keep longer pauses', async () => {
  const env = setup({voices:[{name:'Mandarin',lang:'zh-TW'}]});
  assert.equal(env.engine.getPreferences().playbackRate,1.08);
  assert.equal(env.engine.getPreferences().taigiPauseMs,1800);
  env.engine.configure({playbackRate:1.2,taigiPauseMs:2800});
  await env.engine.speak('請確認文字','zh');
  assert.equal(env.utterances[0].rate,1.2);
  assert.equal(env.engine.getPreferences().taigiPauseMs,2800);
  env.engine.configure({playbackRate:99,taigiPauseMs:0});
  assert.equal(env.engine.getPreferences().playbackRate,1.35);
  assert.equal(env.engine.getPreferences().taigiPauseMs,1000);
});
