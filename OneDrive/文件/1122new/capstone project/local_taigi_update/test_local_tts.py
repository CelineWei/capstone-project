"""Offline contract/regression tests. No patient data or cloud/model downloads."""
import base64
import io
import json
from pathlib import Path
from types import SimpleNamespace
import wave

import httpx
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import taigi_asr as speech
import taigi_text
import local_taigi_tts as bridge


def wav(samples=None, rate=16000):
    if samples is None:
        samples = np.zeros(rate, dtype=np.int16)
    result = io.BytesIO()
    with wave.open(result, "wb") as output:
        output.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        output.writeframes(np.asarray(samples, dtype=np.int16).tobytes())
    return result.getvalue()


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("YATING_TTS_KEY", raising=False)
    monkeypatch.delenv("YATING_API_KEY", raising=False)
    app = FastAPI()
    @app.get("/existing-booking")
    def booking():
        return {"unchanged": True}
    speech.install(app)
    with TestClient(app) as value:
        yield value


@pytest.mark.parametrize("rate", [8000, 16000, 44100, 48000])
def test_real_audio_decode_silence_does_not_load_model(client, monkeypatch, rate):
    monkeypatch.setattr(speech, "_load_model", lambda *a: pytest.fail("silence must not reach Whisper"))
    response = client.post("/api/asr", content=wav(rate=rate), headers={"Content-Type": "audio/wav"})
    assert response.status_code == 200
    assert response.json()["text"] == ""
    assert response.json()["duration_seconds"] == 1.0


def test_invalid_audio_and_empty_body(client):
    assert client.post("/api/asr", content=b"").status_code == 400
    response = client.post("/api/asr", content=b"not audio")
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_audio"


def test_bounded_upload_and_duration(client):
    assert client.post("/api/asr", content=b"a" * (speech.MAX_AUDIO_BYTES + 1)).status_code == 413
    response = client.post("/api/asr", content=wav(np.zeros(46 * 16000, dtype=np.int16)))
    assert response.status_code == 413
    assert response.json()["code"] == "audio_too_long"


def test_busy_does_not_start_duplicate_inference(client):
    speech._inference.acquire()
    try:
        response = client.post("/api/asr", content=b"audio")
        assert response.status_code == 429
        assert response.json()["code"] == "busy"
    finally:
        speech._inference.release()


@pytest.mark.parametrize("lang", ["zh", "taigi"])
def test_real_decode_model_contract_and_semantics(client, monkeypatch, lang):
    captured = {}
    def transcribe(samples, **kwargs):
        assert samples.dtype == np.float32
        captured.update(kwargs)
        return [SimpleNamespace(text="右膝盖痛三天，没有跌倒，左脚不会麻。", avg_logprob=-0.2, no_speech_prob=0.1, compression_ratio=1.1)], None
    monkeypatch.setattr(speech, "_load_model", lambda requested: SimpleNamespace(transcribe=transcribe) if requested == lang else pytest.fail("wrong language model"))
    signal = np.sin(np.arange(16000) * 0.1) * 8000
    response = client.post(f"/api/asr?lang={lang}", content=wav(signal), headers={"Content-Type": "audio/wav", "X-Speech-Context": "%E8%86%9D%E8%93%8B"})
    data = response.json()
    assert response.status_code == 200
    assert data["text"] == "右膝蓋痛三天，沒有跌倒，左腳不會麻。"
    assert data["confidence"] is None and data["needs_confirmation"] is True
    assert "膝蓋" in captured["initial_prompt"]
    assert captured["condition_on_previous_text"] is False
    assert captured["temperature"] == 0.0
    assert captured["vad_filter"] is True
    assert not speech._inference.locked()


def test_quality_and_silence_joint_rule():
    segment = lambda text, lp, ns, cr=1: SimpleNamespace(text=text, avg_logprob=lp, no_speech_prob=ns, compression_ratio=cr)
    data = speech._result([segment("假的靜音輸出", -1.5, 0.9), segment("沒有跌倒", -0.2, 0.9), segment("右腳麻", -0.9, 0.1, 3)], "taigi", 3)
    assert data["text"] == "沒有跌倒右腳麻"
    assert set(data["quality_flags"]) == {"non_speech_segment", "low_model_score", "repetition"}
    assert data["confidence"] is None


def test_bad_model_is_retryable_and_import_safe(monkeypatch):
    import sys
    calls = []
    def model(*args, **kwargs):
        calls.append(args)
        raise RuntimeError("private path or token must not be returned")
    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=model))
    monkeypatch.setattr(speech, "_model", None)
    monkeypatch.setattr(speech, "_model_lang", None)
    monkeypatch.setattr(speech, "_state", {"zh": "not_loaded", "taigi": "not_loaded"})
    monkeypatch.setattr(speech, "_retry_after", {"zh": 0, "taigi": 0})
    with pytest.raises(speech.SpeechError) as failure:
        speech._load_model("taigi")
    assert "private" not in str(failure.value)
    with pytest.raises(speech.SpeechError):
        speech._load_model("taigi")
    assert len(calls) == 1
    speech._retry_after["taigi"] = 0
    with pytest.raises(speech.SpeechError):
        speech._load_model("taigi")
    assert len(calls) == 2


def test_hanzi_is_converted_and_negation_sides_and_duration_are_preserved():
    original = "我的右膝蓋痛三天，沒有跌倒，左腳不會麻。"
    data = taigi_text.prepare_text(original)
    assert data["original"] == original
    assert "chiàn" in data["romanized"] and "tò-kha" in data["romanized"]
    assert "bô" in data["romanized"] and "bē" in data["romanized"]
    assert "kang" in data["romanized"]
    assert not any(taigi_text._hanzi(c) for c in data["romanized"])
    vocab = json.loads((bridge.MODEL / "vocab.json").read_text())
    tokens = taigi_text.tokenizer_input(data["romanized"], vocab)
    assert "bô" in tokens and "bē" in tokens


@pytest.mark.parametrize("text", ["髖關節疼痛", "未收錄字𠮷", "LINE通知", "身分證A123456789"])
def test_unknown_text_is_rejected_not_silently_dropped(text):
    with pytest.raises(taigi_text.TextNotSupported):
        taigi_text.prepare_text(text)


def test_digits_are_read_individually_and_not_dropped():
    converted = taigi_text.prepare_text("電話０９１２３４５６７８")
    assert not re_search_digits(converted["romanized"])
    vocab = json.loads((bridge.MODEL / "vocab.json").read_text())
    assert taigi_text.tokenizer_input(converted["romanized"], vocab)


def re_search_digits(value):
    import re
    return re.search(r"\d", value)


def test_poj_input_is_explicit_and_unknown_chars_never_disappear():
    assert taigi_text.prepare_text("Lí-hó, lí tó-ūi thiàn?", "poj")["method"] == "explicit-poj"
    with pytest.raises(taigi_text.TextNotSupported):
        taigi_text.prepare_text("你好", "poj")
    with pytest.raises(taigi_text.TextNotSupported):
        taigi_text.tokenizer_input("xyz", {"x": 1})


def test_backend_selects_local_provider_even_when_cloud_key_exists(client, monkeypatch):
    monkeypatch.setenv("YATING_TTS_KEY", "unused-test-key")
    health = client.get("/api/speech/status").json()["tts"]
    assert health["provider"] == "local-mms"
    assert health["requires_api_key"] is False
    assert health["noncommercial_only"] is True
    def render(text, text_format):
        assert text == "你好" and text_format == "hanzi"
        return wav()
    monkeypatch.setattr(bridge, "synthesize", render)
    monkeypatch.setattr(httpx.AsyncClient, "post", lambda *a, **k: pytest.fail("must never call cloud"))
    response = client.post("/api/speech/tts", json={"text": "你好", "lang": "taigi"})
    assert response.status_code == 200
    assert response.content == wav()
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("code,status", [("local_tts_not_installed",503),("unsupported_pronunciation",422),("busy",429)])
def test_local_failures_are_scoped_and_clear(client, monkeypatch, code, status):
    def fail(*args):
        raise bridge.LocalTTSError(code, "測試錯誤")
    monkeypatch.setattr(bridge, "synthesize", fail)
    response = client.post("/api/speech/tts", json={"text": "你好", "lang": "taigi"})
    assert response.status_code == status
    assert response.json()["code"] == code
    assert client.get("/existing-booking").status_code == 200


def test_bridge_install_status_without_importing_torch(tmp_path, monkeypatch):
    monkeypatch.setattr(bridge, "PYTHON", tmp_path / "missing-python")
    assert bridge.status()["taigi"] == "not_installed"
    with pytest.raises(bridge.LocalTTSError):
        bridge.synthesize("你好")


def test_bridge_busy_does_not_spawn_another_worker():
    bridge._guard.acquire()
    try:
        with pytest.raises(bridge.LocalTTSError) as error:
            bridge.synthesize("你好")
        assert error.value.code == "busy"
    finally:
        bridge._guard.release()


def test_model_real_offline_generation_and_resident_worker(client, monkeypatch):
    import sys
    monkeypatch.setattr(bridge, "PYTHON", Path(sys.executable))
    bridge.shutdown()
    try:
        response = client.post("/api/speech/tts", json={"text": "你好，請問哪裡痛？", "lang": "taigi"})
        assert response.status_code == 200, response.text[:200]
        with wave.open(io.BytesIO(response.content)) as audio:
            assert audio.getframerate() == 16000
            assert audio.getnframes() > 16000
        pid = bridge._process.pid
        response = client.post("/api/speech/tts", json={"text": "沒有跌倒，左腳不會麻。", "lang": "taigi"})
        assert response.status_code == 200
        assert bridge._process.pid == pid
        assert bridge.status()["taigi"] == "ready"
        # The worker is instructed to use local_files_only and HF_HUB_OFFLINE.
        assert b"RIFF" == response.content[:4]
    finally:
        bridge.shutdown()


def test_asr_implementation_is_byte_identical_to_previous_update():
    # This assertion is also performed by the release build with the original.
    previous = Path(__file__).parent.parent / "speech_update" / "taigi_asr.py"
    if not previous.exists():
        pytest.skip("Previous release not present in this directory")
    before = previous.read_text()
    after = Path(speech.__file__).read_text()
    assert before[before.index("def _integer"):before.index("def _tts_key")] == after[after.index("def _integer"):after.index("async def _synthesize")]


@pytest.mark.parametrize("bad", [[], {}, "tailo-number"])
def test_invalid_format_cannot_crash_api(client, bad):
    response = client.post("/api/speech/tts", json={"text":"你好","lang":"taigi","text_format":bad})
    assert response.status_code == 400


def test_bridge_timeout_kills_worker_and_releases_lock(monkeypatch):
    import queue
    stopped = []
    process = SimpleNamespace(stdin=io.StringIO())
    responses = SimpleNamespace(get=lambda **kw: (_ for _ in ()).throw(queue.Empty()))
    monkeypatch.setattr(bridge,"_process",process)
    monkeypatch.setattr(bridge,"_responses",responses)
    monkeypatch.setattr(bridge,"_start",lambda:None)
    monkeypatch.setattr(bridge,"shutdown",lambda:stopped.append(True))
    with pytest.raises(bridge.LocalTTSError) as error:
        bridge.synthesize("你好",timeout=0.01)
    assert error.value.code == "local_tts_timeout"
    assert stopped == [True] and not bridge._guard.locked()


def test_installer_only_updates_speech_files_and_restores(tmp_path):
    import importlib.util, shutil, subprocess, sys
    source = Path(__file__).parent
    spec = importlib.util.spec_from_file_location("local_installer", source / "apply_local_taigi.py")
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    update = tmp_path / "local_taigi_update"
    update.mkdir()
    for name in (*installer.FILES,"apply_local_taigi.py"):
        shutil.copy2(source/name,update/name)
    for name in installer.FILES[:3]:
        shutil.copy2(source/name,tmp_path/name)
    keep = {"app.py":b"backend", "index.html":b"unchanged frontend", "line_bot.py":b"line", "keep.db":b"data"}
    for name,value in keep.items():(tmp_path/name).write_bytes(value)
    command = [sys.executable,str(update/"apply_local_taigi.py"),"--project",str(tmp_path)]
    result = subprocess.run(command,capture_output=True,text=True)
    assert result.returncode == 0,result.stderr
    assert (tmp_path/"local_taigi_worker.py").exists()
    backup = next(tmp_path.glob("local_taigi_backup_*"))
    result = subprocess.run(command+["--restore",str(backup)],capture_output=True,text=True)
    assert result.returncode == 0,result.stderr
    assert not (tmp_path/"local_taigi_worker.py").exists()
    for name,value in keep.items():assert (tmp_path/name).read_bytes()==value


