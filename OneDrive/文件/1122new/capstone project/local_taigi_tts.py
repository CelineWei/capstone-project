"""Standard-library bridge: isolate Torch from the existing FastAPI environment."""
import atexit
import base64
from collections import OrderedDict
import hashlib
import json
import os
from pathlib import Path
import queue
import subprocess
import threading

ROOT = Path(__file__).resolve().parent
VENV = ROOT / "_speech_tts_env"
PYTHON = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
MODEL = ROOT / "_speech_models" / "mms-tts-nan"
_guard = threading.Lock()
_process = None
_responses = None
_ready = False
_worker_version = None
_cache = OrderedDict()
_cache_bytes = 0
_cache_hits = 0
_cache_misses = 0
_CACHE_BYTES = 16 * 1024 * 1024
_CACHE_ITEMS = 48


# 預先合成的固定題目語音存在硬碟（只存固定題目，不存含姓名、日期的個人化內容）。
PREBUILT = ROOT / "_tts_prebuilt"
_cache_lock = threading.Lock()
_disk_hits = 0


def cache_info():
    try:
        prebuilt = sum(1 for _ in PREBUILT.glob("*.wav"))
    except OSError:
        prebuilt = 0
    return {"items": len(_cache), "bytes": _cache_bytes, "hits": _cache_hits, "prebuilt_files": prebuilt,
            "prebuilt_hits": _disk_hits, "misses": _cache_misses, "limit_bytes": _CACHE_BYTES,
            "storage": "memory + prebuilt fixed prompts on disk"}


def _disk_path(key):
    return PREBUILT / (key.hex() + ".wav")


def _disk_read(key):
    try:
        audio = _disk_path(key).read_bytes()
    except OSError:
        return None
    return audio if audio.startswith(b"RIFF") and len(audio) >= 44 else None


def _disk_write(key, audio):
    try:
        PREBUILT.mkdir(exist_ok=True)
        target = _disk_path(key)
        temp = target.with_suffix(".tmp")
        temp.write_bytes(audio)
        temp.replace(target)
    except OSError:
        pass


def has_prebuilt(text, text_format="hanzi"):
    return _disk_path(_cache_key(text, text_format)).is_file()


def _lookup(key):
    """記憶體 → 硬碟；命中就直接回傳，不用排隊等合成引擎。"""
    global _cache_hits, _disk_hits
    with _cache_lock:
        cached = _cache.get(key)
        if cached is not None:
            _cache_hits += 1
            _cache.move_to_end(key)
            return cached
    audio = _disk_read(key)
    if audio is not None:
        _disk_hits += 1
        _remember(key, audio)
    return audio


def _version():
    result = []
    for file in (MODEL / "model.safetensors", MODEL / "config.json", MODEL / "vocab.json",
                 ROOT / "local_taigi_worker.py", ROOT / "taigi_text.py"):
        try:
            stat = file.stat()
            result.append((stat.st_mtime_ns, stat.st_size))
        except OSError:
            result.append(None)
    return tuple(result)


def _cache_key(text, text_format):
    digest = hashlib.sha256()
    digest.update(json.dumps([text, text_format, _version()], ensure_ascii=False).encode("utf-8"))
    # A changed dictionary invalidates speech immediately, without retaining
    # transcripts/identifiers as cache keys or writing an audio cache to disk.
    try:
        digest.update((ROOT / "taigi_pronunciations.json").read_bytes())
    except OSError:
        digest.update(b"missing-dictionary")
    return digest.digest()


def clear_cache():
    global _cache_bytes
    with _cache_lock:
        _cache.clear()
        _cache_bytes = 0


def _remember(key, audio):
    global _cache_bytes
    if len(audio) > _CACHE_BYTES:
        return
    with _cache_lock:
        old = _cache.pop(key, None)
        if old is not None:
            _cache_bytes -= len(old)
        while _cache and (len(_cache) >= _CACHE_ITEMS or _cache_bytes + len(audio) > _CACHE_BYTES):
            _, value = _cache.popitem(last=False)
            _cache_bytes -= len(value)
        _cache[key] = audio
        _cache_bytes += len(audio)


class LocalTTSError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def status():
    if not PYTHON.is_file():
        state = "not_installed"
    elif not all((MODEL / name).is_file() for name in ("config.json", "model.safetensors", "vocab.json", "tokenizer_config.json")):
        state = "model_missing"
    else:
        state = "ready" if _ready and _process is not None and _process.poll() is None else "installed_not_verified"
    return {"taigi": state, "provider": "local-mms", "model": "facebook/mms-tts-nan",
            "requires_api_key": False, "inference_network": False,
            "license": "CC-BY-NC-4.0", "noncommercial_only": True,
            "pronunciation": "dictionary-based POJ; requires human review", "mandarin": "browser",
            "audio_cache": cache_info()}


def shutdown():
    global _process, _responses, _ready
    process, _process = _process, None
    _responses, _ready = None, False
    if process is not None:
        try:
            if process.stdin:
                process.stdin.close()
            process.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()
            process.wait(timeout=5)


atexit.register(shutdown)


def _read(process, destination):
    try:
        while True:
            line = process.stdout.readline(16 * 1024 * 1024)
            if not line:
                break
            if len(line) >= 16 * 1024 * 1024:
                destination.put(None)
                break
            destination.put(line)
    finally:
        destination.put(None)


def _start():
    global _process, _responses, _worker_version
    current_version = _version()
    if _worker_version is not None and _worker_version != current_version:
        shutdown()
        clear_cache()
    health = status()["taigi"]
    if health == "not_installed":
        raise LocalTTSError("local_tts_not_installed", "尚未安裝本機台語引擎，請先執行 setup.bat（或 python setup.py）。")
    if health == "model_missing":
        raise LocalTTSError("local_model_missing", "本機台語模型尚未下載完成，請重新執行 setup.bat。")
    if _process is None or _process.poll() is not None:
        env = dict(os.environ, HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", TOKENIZERS_PARALLELISM="false", PYTHONUTF8="1")
        _process = subprocess.Popen([str(PYTHON), "-u", str(ROOT / "local_taigi_worker.py"), "--serve"],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=None, text=True, encoding="utf-8", bufsize=1,
                                    env=env, cwd=str(ROOT),
                                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        _responses = queue.Queue(maxsize=4)
        _worker_version = current_version
        threading.Thread(target=_read, args=(_process, _responses), daemon=True).start()


def synthesize(text, text_format="hanzi", timeout=110, persist=False):
    """persist=True 只給預先合成固定題目用，會把音檔存到 _tts_prebuilt。"""
    global _ready, _cache_misses
    key = _cache_key(text, text_format)
    cached = _lookup(key)  # 命中快取不必等合成引擎
    if cached is not None:
        return cached
    # 引擎一次只能合成一段：後面的請求排隊等候，而不是直接拒絕（連續念好幾句時才不會出現「忙碌」）。
    if not _guard.acquire(timeout=timeout):
        raise LocalTTSError("busy", "本機台語引擎正在朗讀另一段文字，請稍後再試。")
    try:
        cached = _lookup(key)  # 排隊期間可能已被別的請求合成
        if cached is not None:
            return cached
        _cache_misses += 1
        _start()
        try:
            _process.stdin.write(json.dumps({"text": text, "text_format": text_format}, ensure_ascii=False) + "\n")
            _process.stdin.flush()
            line = _responses.get(timeout=timeout)
            if line is None:
                raise ValueError("worker stopped")
            result = json.loads(line)
            if not isinstance(result, dict):
                raise ValueError("invalid worker response")
        except queue.Empty:
            shutdown()
            raise LocalTTSError("local_tts_timeout", "本機台語合成逾時，已停止這次合成；請縮短句子或稍後重試。") from None
        except Exception:
            shutdown()
            raise LocalTTSError("local_worker_error", "本機台語程序意外停止，請重試；若持續發生，請重新執行安裝程式。") from None
        if result.get("status") != "success":
            raise LocalTTSError(result.get("code", "local_model_error"), result.get("message", "本機台語合成失敗。"))
        try:
            audio = base64.b64decode(result["audio"], validate=True)
        except (KeyError, ValueError, TypeError):
            shutdown()
            raise LocalTTSError("invalid_local_audio", "本機引擎回傳的音訊格式錯誤，請重試。") from None
        if not audio.startswith(b"RIFF") or len(audio) < 44:
            shutdown()
            raise LocalTTSError("invalid_local_audio", "本機引擎沒有產生有效音訊。")
        _ready = True
        _remember(key, audio)
        if persist:
            _disk_write(key, audio)
        return audio
    finally:
        _guard.release()
