"""Isolated Mandarin/Taigi speech routes; app.py's existing install hook is unchanged.

ASR and Taigi TTS run locally. MMS synthesis uses a separate Python environment.
No API key or cloud synthesis fallback. Clinical/booking logic is unchanged.
"""
import asyncio
import base64
import gc
import importlib.util
import io
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import time
import wave

from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response


def _integer(name, default, low, high):
    try:
        return max(low, min(high, int(os.getenv(name, str(default)))))
    except (ValueError, TypeError):
        return default


MODEL_ID = os.getenv("TAIGI_ASR_MODEL", "WizardForest/faster-whisper-Breeze-ASR-26-int8")
ZH_MODEL_ID = os.getenv("MANDARIN_ASR_MODEL", "Systran/faster-whisper-large-v3")
CPU_THREADS = _integer("TAIGI_ASR_THREADS", min(8, os.cpu_count() or 4), 1, 32)
# Balanced mode; retain an explicit TAIGI_ASR_BEAM from the existing .env.
BEAM_SIZE = _integer("TAIGI_ASR_BEAM", 3, 1, 10)
MAX_AUDIO_BYTES = 10 * 1024 * 1024
MAX_SECONDS = 45
PROMPT_EXTRA = None  # Existing app.py supplies clinic-approved vocabulary.
INITIAL_PROMPT = os.getenv("TAIGI_ASR_PROMPT", "以下是台灣骨科門診的對話，請使用繁體中文字記錄。")
USE_VAD = os.getenv("TAIGI_ASR_VAD", "1") != "0"
VAD_PARAMS = {"threshold": 0.3, "min_silence_duration_ms": 1200, "speech_pad_ms": 400}
_model = None
_model_lang = None
_state = {"zh": "not_loaded", "taigi": "not_loaded"}
_retry_after = {"zh": 0.0, "taigi": 0.0}
_inference = threading.Lock()  # One resident model and one inference at a time.
_converter = None
from speech_runtime import ModelPool
_pool = ModelPool({"zh": ZH_MODEL_ID, "taigi": MODEL_ID}, CPU_THREADS, _state)


class SpeechError(Exception):
    def __init__(self, code, message, status=422):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def _language(value):
    aliases = {"zh": "zh", "zh-tw": "zh", "cmn": "zh", "taigi": "taigi", "nan": "taigi", "nan-tw": "taigi"}
    lang = aliases.get(str(value).lower())
    if not lang:
        raise SpeechError("invalid_language", "請選擇國語或台語。", 400)
    return lang


def _prompt(context="", lang="taigi", purpose="medical"):
    # Vocabulary hints, never a list of invented diagnoses or previous answers.
    if purpose == "identity":
        return "以下是台灣民眾口述的姓名、身分證字號、生日或電話。請忠實記錄，不要補齊或猜測未說出的字與數字。"
    terms = []
    try:
        terms = list(PROMPT_EXTRA() if PROMPT_EXTRA else [])[:20]
    except Exception:
        pass
    clean = lambda value: re.sub(r"[^\w\u3400-\u9fff、，。／ ]", "", str(value))[:180]
    base = INITIAL_PROMPT if lang == "taigi" else "以下是台灣骨科門診的國語對話，請使用繁體中文字記錄。"
    extra = "、".join(clean(t)[:16] for t in terms if t)
    context = clean(context)
    return base[:220] + ("參考詞彙：" + extra + "。" if extra else "") + ("本題詞彙：" + context + "。" if context else "")


def _load_model(lang="taigi"):
    # Caller holds _inference; cached models are reused across language changes.
    if time.monotonic() < _retry_after[lang]:
        raise SpeechError("model_unavailable", "語音模型尚未就緒，請稍後重試或使用文字。", 503)
    if lang not in _pool.models:
        _state[lang] = "loading"
    try:
        return _pool.get(lang)
    except Exception as exc:
        _state[lang] = "unavailable"
        _retry_after[lang] = time.monotonic() + 30
        print("語音模型載入失敗（其他功能不受影響）：", lang, type(exc).__name__)
        raise SpeechError("model_unavailable", "語音模型載入失敗，請確認模型可下載及記憶體足夠；稍後可重試。", 503) from None


def _decode_audio(path):
    """Bounded PyAV decoding: 16kHz mono, container parsing never fetches URLs."""
    import av
    import numpy as np
    chunks, count = [], 0
    resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)

    def append(frame):
        nonlocal count
        samples = frame.to_ndarray().reshape(-1)
        count += samples.size
        if count > MAX_SECONDS * 16000:
            raise SpeechError("audio_too_long", f"一次請錄音 {MAX_SECONDS} 秒以內。", 413)
        chunks.append(samples)

    # File-like input prevents playlists from resolving network/file references.
    with open(path, "rb") as audio_file:
        with av.open(audio_file, mode="r", options={"protocol_whitelist": "file,pipe"}) as container:
            for frame in container.decode(audio=0):
                for out in resampler.resample(frame) or []:
                    append(out)
            for out in resampler.resample(None) or []:
                append(out)
    return np.concatenate(chunks).astype(np.float32) / 32768.0 if chunks else np.zeros(0, dtype=np.float32)


def _has_signal(samples):
    import numpy as np
    if samples.size < 3200:
        return False
    frames = samples[:samples.size // 320 * 320].reshape(-1, 320)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    # Only reject near-digital silence. Silero VAD handles non-speech noise.
    return bool(np.count_nonzero(rms > 0.001) >= 5)


def _traditional(text):
    global _converter
    try:
        if _converter is None:
            from opencc import OpenCC
            _converter = OpenCC("s2t")
        return _converter.convert(text)
    except ImportError:
        return text


def _result(segments, lang, duration):
    text, flags, scores = [], [], []
    for segment in segments:
        value = segment.text.strip()
        lp = getattr(segment, "avg_logprob", None)
        ns = getattr(segment, "no_speech_prob", None)
        cr = getattr(segment, "compression_ratio", None)
        # Whisper's documented joint no-speech rule. Do not drop a quiet but
        # well-recognised sentence solely because its no_speech_prob is high.
        if ns is not None and lp is not None and ns > 0.6 and lp < -1.0:
            flags.append("non_speech_segment")
            continue
        if lp is not None and math.isfinite(lp):
            scores.append(float(lp))
            if lp < -0.8:
                flags.append("low_model_score")
        if cr is not None and cr > 2.4:
            flags.append("repetition")
        if value:
            text.append(value)
    raw = "".join(text).strip()
    return {"status": "success", "text": _traditional(raw), "raw_text": raw,
            "language": lang, "provider": "local-faster-whisper", "duration_seconds": round(duration, 2),
            "confidence": None, "avg_logprob": round(sum(scores) / len(scores), 3) if scores else None,
            "needs_confirmation": True, "quality_flags": sorted(set(flags))}


def _transcribe_details(audio, suffix, lang="taigi", context="", purpose="medical"):
    if not _inference.acquire(blocking=False):
        raise SpeechError("busy", "語音引擎正在處理另一段錄音，請稍後重試。", 429)
    path = None
    started = time.perf_counter()
    timing = {"decode_seconds": 0.0, "load_seconds": 0.0, "inference_seconds": 0.0}
    try:
        fd, path = tempfile.mkstemp(suffix=suffix)
        with os.fdopen(fd, "wb") as output:
            output.write(audio)
        begin = time.perf_counter()
        try:
            samples = _decode_audio(path)
        except SpeechError:
            raise
        except Exception:
            raise SpeechError("invalid_audio", "無法讀取錄音，請重新錄製。") from None
        timing["decode_seconds"] = time.perf_counter() - begin
        duration = samples.size / 16000
        retried = False
        used_beam = BEAM_SIZE
        if not _has_signal(samples):
            result = _result([], lang, duration)
        else:
            begin = time.perf_counter()
            model = _load_model(lang)
            timing["load_seconds"] += time.perf_counter() - begin

            def run(beam):
                begin_inference = time.perf_counter()
                try:
                    segments, _ = model.transcribe(
                        samples, language="zh", beam_size=beam, initial_prompt=_prompt(context, lang, purpose),
                        without_timestamps=True, condition_on_previous_text=False,
                        temperature=0.0, compression_ratio_threshold=2.4, log_prob_threshold=-1.0,
                        no_speech_threshold=0.6, vad_filter=USE_VAD,
                        vad_parameters=VAD_PARAMS if USE_VAD else None,
                    )
                    # Iterating the generator is the actual inference, not the
                    # call above. Never report dispatch time as recognition time.
                    return _result(segments, lang, duration)
                finally:
                    timing["inference_seconds"] += time.perf_counter() - begin_inference

            def run_with_fallback(beam):
                nonlocal model
                try:
                    return run(beam)
                except Exception:
                    if _pool.device_for(lang) != "cuda":
                        raise
                    # Discard a failed GPU pass, including generator failures.
                    _pool.disable_cuda("cuda_inference_failed")
                    begin_load = time.perf_counter()
                    model = _load_model(lang)
                    timing["load_seconds"] += time.perf_counter() - begin_load
                    return run(beam)

            result = run_with_fallback(BEAM_SIZE)
            if BEAM_SIZE < 5 and {"low_model_score", "repetition"}.intersection(result["quality_flags"]):
                retried = True
                used_beam = 5
                result = run_with_fallback(5)
                result["quality_flags"] = sorted(set(result["quality_flags"] + ["quality_retry_review"]))
        result["timing"] = {key: round(value, 4) for key, value in timing.items()}
        result["timing"]["total_seconds"] = round(time.perf_counter() - started, 4)
        result["device"] = _pool.device_for(lang) if _has_signal(samples) else None
        result["beam_size"] = used_beam
        result["quality_retry"] = retried
        return result
    finally:
        if path:
            try:
                os.remove(path)
            except OSError:
                pass
        _inference.release()


def _warm_model(lang):
    if not _inference.acquire(blocking=False):
        raise SpeechError("busy", "語音引擎正在忙碌，請稍後再預熱。", 429)
    try:
        started = time.perf_counter()
        _load_model(lang)
        return {"status": "success", "language": lang, "seconds": round(time.perf_counter() - started, 3),
                "runtime": _pool.info()}
    finally:
        _inference.release()


def _transcribe(audio, suffix):
    """Compatibility for previous imports/tests."""
    return _transcribe_details(audio, suffix)["text"]


async def _body(request, limit):
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > limit:
            raise SpeechError("payload_too_large", "錄音或文字太長，請分段使用。", 413)
    if not data:
        raise SpeechError("empty_body", "沒有收到錄音或文字。", 400)
    return bytes(data)


async def _synthesize(text, lang, text_format="hanzi"):
    if lang != "taigi":
        raise SpeechError("invalid_tts_language", "此本機模型僅支援台語；國語使用瀏覽器朗讀。", 400)
    from local_taigi_tts import LocalTTSError, synthesize
    try:
        return await run_in_threadpool(synthesize, text, text_format)
    except LocalTTSError as exc:
        status = 422 if exc.code == "unsupported_pronunciation" else 429 if exc.code == "busy" else 503
        raise SpeechError(exc.code, exc.message, status) from None


def _error(exc):
    return JSONResponse({"status": "error", "code": exc.code, "message": exc.message}, status_code=exc.status,
                        headers={"Cache-Control": "no-store"})


def install(app):
    # 啟動後在背景預先載入國語與台語模型，第一次錄音就不用再等載入；失敗只影響語音，不影響其他功能。
    # 不想預載（例如記憶體吃緊）可在 .env 設 SPEECH_ASR_PRELOAD=0。
    tts_slots = asyncio.Semaphore(2)

    def _preload_models():
        for lang in ("zh", "taigi"):
            try:
                _warm_model(lang)
            except Exception as exc:  # noqa: BLE001
                print("語音模型預載失敗（不影響其他功能）：", lang, type(exc).__name__)

    if os.getenv("SPEECH_ASR_PRELOAD", "1") != "0":
        @app.on_event("startup")
        async def _start_preload():
            threading.Thread(target=_preload_models, name="asr-preload", daemon=True).start()

    @app.get("/api/speech/status")
    async def speech_status():
        from local_taigi_tts import status as local_status
        installed = importlib.util.find_spec("faster_whisper") is not None
        return {"status": "success", "asr": {"installed": installed, "states": dict(_state),
                "models": {"zh": ZH_MODEL_ID, "taigi": MODEL_ID}, "max_seconds": MAX_SECONDS,
                "runtime": _pool.info(), "beam_size": BEAM_SIZE, "quality_retry_enabled": BEAM_SIZE < 5},
                "tts": local_status()}

    @app.get("/api/speech/client.js")
    async def speech_client():
        return FileResponse(Path(__file__).with_name("speech_engine.js"), media_type="application/javascript",
                            headers={"Cache-Control": "no-cache"})

    @app.get("/speech-check")
    async def speech_check():
        return FileResponse(Path(__file__).with_name("speech_check.html"), media_type="text/html",
                            headers={"Cache-Control": "no-store"})

    @app.post("/api/speech/warmup")
    async def speech_warmup(request: Request):
        try:
            lang = _language(request.query_params.get("lang", "taigi"))
            return await run_in_threadpool(_warm_model, lang)
        except SpeechError as exc:
            return _error(exc)

    @app.post("/api/asr")
    async def asr(request: Request):
        try:
            lang = _language(request.query_params.get("lang", "taigi"))
            audio = await _body(request, MAX_AUDIO_BYTES)
            context = request.headers.get("x-speech-context", "")
            # Context is optional and contains only non-personal question choices.
            from urllib.parse import unquote
            context = unquote(context)[:300]
            ctype = request.headers.get("content-type", "").lower()
            suffix = ".wav" if "wav" in ctype else ".ogg" if "ogg" in ctype else ".mp4" if "mp4" in ctype else ".webm"
            purpose = "identity" if request.headers.get("x-speech-purpose") == "identity" else "medical"
            result = await run_in_threadpool(_transcribe_details, audio, suffix, lang, context, purpose)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except SpeechError as exc:
            return _error(exc)
        except Exception as exc:
            print("語音辨識失敗：", type(exc).__name__)
            return _error(SpeechError("asr_unavailable", "語音辨識暫時無法使用，請重試或改用文字。", 503))

    @app.post("/api/speech/tts")
    async def tts(request: Request):
        try:
            import json
            try:
                payload = json.loads(await _body(request, 8192))
            except (ValueError, UnicodeError):
                raise SpeechError("invalid_json", "語音請求格式錯誤。", 400) from None
            if not isinstance(payload, dict) or not isinstance(payload.get("text"), str):
                raise SpeechError("invalid_text", "請提供要朗讀的文字。", 400)
            text = payload["text"].strip()
            lang = _language(payload.get("lang", "taigi"))
            if not text or len(text) > 240:
                raise SpeechError("text_length", "每段朗讀請使用 1～240 個字。", 400)
            text_format = payload.get("text_format", "hanzi")
            if not isinstance(text_format, str) or text_format not in {"hanzi", "poj"}:
                raise SpeechError("invalid_text_format", "文字格式只支援 hanzi 或 poj。", 400)
            # 請求排隊等候，不直接回「忙碌」；排到時若使用者已取消（換語言、下一句已開始），就跳過不合成。
            try:
                await asyncio.wait_for(tts_slots.acquire(), timeout=60)
            except asyncio.TimeoutError:
                raise SpeechError("busy", "語音合成忙碌，請稍後重試。", 429) from None
            try:
                if await request.is_disconnected():
                    return Response(status_code=499)
                audio = await _synthesize(text, lang, text_format)
            finally:
                tts_slots.release()
            return Response(audio, media_type="audio/wav", headers={"Cache-Control": "no-store", "X-Speech-Language": lang})
        except SpeechError as exc:
            return _error(exc)
