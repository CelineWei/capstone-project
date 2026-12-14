"""Standard-library bridge: isolate Torch from the existing FastAPI environment."""
import atexit
import base64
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
            "pronunciation": "dictionary-based POJ; requires human review", "mandarin": "browser"}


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
    global _process, _responses
    health = status()["taigi"]
    if health == "not_installed":
        raise LocalTTSError("local_tts_not_installed", "尚未安裝本機台語引擎，請先執行 local_taigi_update\\setup_local_tts.py。")
    if health == "model_missing":
        raise LocalTTSError("local_model_missing", "本機台語模型尚未下載完成，請重新執行 setup_local_tts.py。")
    if _process is None or _process.poll() is not None:
        env = dict(os.environ, HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", TOKENIZERS_PARALLELISM="false", PYTHONUTF8="1")
        _process = subprocess.Popen([str(PYTHON), "-u", str(ROOT / "local_taigi_worker.py"), "--serve"],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=None, text=True, encoding="utf-8", bufsize=1,
                                    env=env, cwd=str(ROOT),
                                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        _responses = queue.Queue(maxsize=4)
        threading.Thread(target=_read, args=(_process, _responses), daemon=True).start()


def synthesize(text, text_format="hanzi", timeout=110):
    global _ready
    if not _guard.acquire(blocking=False):
        raise LocalTTSError("busy", "本機台語引擎正在朗讀另一段文字，請稍後再試。")
    try:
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
        return audio
    finally:
        _guard.release()
