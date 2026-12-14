"""Offline regression tests. GPU selection uses mocks; MMS uses real CPU weights."""
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace
import wave

from fastapi import FastAPI
from fastapi.testclient import TestClient
import numpy as np
import pytest

import speech_runtime
import taigi_asr as speech
import local_taigi_tts as tts

ROOT = Path(__file__).resolve().parent
BASELINE = ROOT.parent / "speech_speed_baseline"


def wav(silence=False, seconds=1):
    output = io.BytesIO()
    signal = np.zeros(16000 * seconds) if silence else np.sin(np.arange(16000 * seconds) * .1) * 8000
    with wave.open(output, "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        f.writeframes(signal.astype("<i2").tobytes())
    return output.getvalue()


def segment(text="右膝蓋痛三天，沒有跌倒，左腳不會麻。", score=-.2):
    return SimpleNamespace(text=text, avg_logprob=score, no_speech_prob=.1, compression_ratio=1.0)


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setenv("SPEECH_ASR_DEVICE", "auto")
    monkeypatch.setenv("SPEECH_ASR_CACHE_MODELS", "2")
    monkeypatch.setattr(speech, "_retry_after", {"zh": 0., "taigi": 0.})
    monkeypatch.setattr(speech, "_state", {"zh": "not_loaded", "taigi": "not_loaded"})
    tts.clear_cache()
    yield
    tts.shutdown()
    tts.clear_cache()


def pool(factory=None, probe=None, memory=None):
    factory = factory or (lambda *a, **k: SimpleNamespace(model=SimpleNamespace(unload_model=lambda: None)))
    return speech_runtime.ModelPool({"zh": "mandarin", "taigi": "breeze"}, 4, {}, factory=factory,
                                    probe=probe or (lambda: None), memory=memory or (lambda: 12 * speech_runtime.GIB))


def test_cpu_language_switch_reuses_models():
    loads = []
    p = pool(factory=lambda name, **kw: loads.append((name,kw)) or SimpleNamespace())
    a = p.get("taigi"); p.get("zh"); b = p.get("taigi")
    assert a is b and len(loads) == 2
    assert p.info()["cache_hits"] == 1
    assert all(kw["device"] == "cpu" and kw["compute_type"] == "int8" for _,kw in loads)


@pytest.mark.parametrize("available", [None, 2 * speech_runtime.GIB])
def test_unknown_or_low_ram_limits_cache(available):
    p = pool(memory=lambda: available)
    a = p.get("taigi"); p.get("zh"); b = p.get("taigi")
    assert a is not b and len(p.models) == 1


def test_cache_limit_one_override(monkeypatch):
    monkeypatch.setenv("SPEECH_ASR_CACHE_MODELS", "1")
    p = pool(); p.get("taigi"); p.get("zh")
    assert len(p.models) == 1


def test_gpu_load_failure_falls_back_without_loop():
    calls = []
    def factory(name, **kw):
        calls.append(kw["device"])
        if kw["device"] == "cuda": raise RuntimeError("missing DLL")
        return SimpleNamespace()
    p = pool(factory=factory, probe=lambda: "int8_float16")
    p.get("taigi"); p.get("zh")
    assert calls == ["cuda", "cpu", "cpu"]
    assert p.info()["fallback_reason"] == "cuda_load_failed"


def test_gpu_cache_holds_only_one_model():
    p = pool(probe=lambda: "int8_float16")
    p.get("taigi"); p.get("zh")
    assert len(p.models) == 1 and p.device_for("zh") == "cuda"


def test_cpu_override_does_not_probe_gpu(monkeypatch):
    monkeypatch.setenv("SPEECH_ASR_DEVICE", "cpu")
    p = pool(probe=lambda: pytest.fail("CPU mode must not probe GPU"))
    p.get("taigi")
    assert p.device_for("taigi") == "cpu"


def test_missing_gpu_libraries_does_not_select_cuda(monkeypatch):
    monkeypatch.setattr(speech_runtime,"gpu_runtime_ready",lambda:False)
    assert speech_runtime.cuda_compute_type() is None


def test_generator_failure_on_gpu_is_retried_on_cpu(monkeypatch):
    calls = []
    def factory(name, **kw):
        def transcribe(*args, **options):
            calls.append(kw["device"])
            if kw["device"] == "cuda":
                def broken():
                    yield segment("不應回傳的部分結果")
                    raise RuntimeError("GPU runtime failure")
                return broken(), None
            return [segment()], None
        return SimpleNamespace(transcribe=transcribe)
    p = pool(factory=factory, probe=lambda: "int8_float16")
    monkeypatch.setattr(speech, "_pool", p)
    data = speech._transcribe_details(wav(), ".wav")
    assert calls == ["cuda", "cpu"]
    assert data["text"] == segment().text and data["device"] == "cpu"
    assert "部分結果" not in data["text"]
    assert data["needs_confirmation"] is True


def test_quality_retry_uses_beam_five_and_keeps_confirmation(monkeypatch):
    beams = []
    def transcribe(*args, **kw):
        beams.append(kw["beam_size"])
        return [segment(score=-.9 if kw["beam_size"] == 3 else -.2)], None
    monkeypatch.setattr(speech, "BEAM_SIZE", 3)
    monkeypatch.setattr(speech, "_load_model", lambda lang: SimpleNamespace(transcribe=transcribe))
    result = speech._transcribe_details(wav(), ".wav")
    assert beams == [3, 5] and result["quality_retry"] is True
    assert result["needs_confirmation"] is True
    assert result["text"] == segment().text


def test_healthy_result_is_not_decoded_twice(monkeypatch):
    calls = []
    def transcribe(*a, **kw):
        calls.append(kw); return [segment()], None
    monkeypatch.setattr(speech, "_load_model", lambda lang: SimpleNamespace(transcribe=transcribe))
    result = speech._transcribe_details(wav(), ".wav")
    assert len(calls) == 1 and result["quality_retry"] is False
    assert all(k in result["timing"] for k in ("load_seconds","decode_seconds","inference_seconds","total_seconds"))


def test_timing_includes_generator_execution(monkeypatch):
    def transcribe(*a, **kw):
        def run():
            time.sleep(.025)
            yield segment()
        return run(), None
    monkeypatch.setattr(speech, "_load_model", lambda lang: SimpleNamespace(transcribe=transcribe))
    result = speech._transcribe_details(wav(), ".wav")
    assert result["timing"]["inference_seconds"] >= .02


def test_silence_does_not_load_a_model(monkeypatch):
    monkeypatch.setattr(speech, "_load_model", lambda lang: pytest.fail("silent"))
    result = speech._transcribe_details(wav(silence=True), ".wav")
    assert result["text"] == "" and result["device"] is None


def test_audio_bounds_and_busy():
    with pytest.raises(speech.SpeechError) as error: speech._transcribe_details(wav(seconds=46), ".wav")
    assert error.value.code == "audio_too_long"
    speech._inference.acquire()
    try:
        with pytest.raises(speech.SpeechError) as error: speech._transcribe_details(wav(), ".wav")
        assert error.value.code == "busy"
    finally: speech._inference.release()


def test_warmup_and_existing_routes(monkeypatch):
    app = FastAPI()
    @app.get("/existing-booking")
    def booking(): return {"unchanged":True}
    speech.install(app)
    monkeypatch.setattr(speech,"_load_model",lambda lang:SimpleNamespace())
    with TestClient(app) as client:
        assert client.post("/api/speech/warmup?lang=taigi").json()["status"] == "success"
        assert client.get("/api/speech/status").json()["asr"]["models"]["taigi"] == speech.MODEL_ID
        assert client.get("/existing-booking").json() == {"unchanged":True}


def test_tts_cache_reuses_identical_audio_without_worker(monkeypatch):
    starts = []
    audio = wav()
    response = json.dumps({"status":"success","audio":__import__("base64").b64encode(audio).decode()})
    monkeypatch.setattr(tts,"_start",lambda:starts.append(1))
    monkeypatch.setattr(tts,"_process",SimpleNamespace(stdin=io.StringIO(),poll=lambda:None))
    monkeypatch.setattr(tts,"_responses",SimpleNamespace(get=lambda **kw:response))
    monkeypatch.setattr(tts,"shutdown",lambda:None)
    first = tts.synthesize("你好")
    second = tts.synthesize("你好")
    assert first == second == audio and starts == [1]
    assert tts.cache_info()["hits"] >= 1


def test_dictionary_change_invalidates_audio_key(tmp_path,monkeypatch):
    monkeypatch.setattr(tts,"ROOT",tmp_path)
    dictionary = tmp_path/"taigi_pronunciations.json"
    dictionary.write_text('{"entries":[]}')
    first = tts._cache_key("你好","hanzi")
    dictionary.write_text('{"entries":[{"text":"你好","poj":"lí-hó"}]}')
    assert first != tts._cache_key("你好","hanzi")
    assert first != tts._cache_key("你好","poj")


def test_tts_lru_is_bounded_and_has_no_transcript_keys(monkeypatch):
    monkeypatch.setattr(tts,"_CACHE_BYTES",100)
    for i in range(20):tts._remember(tts._cache_key(str(i),"hanzi"),b'a'*20)
    assert tts.cache_info()["bytes"] <= 100
    assert len(tts._cache) == 5
    assert all(isinstance(k,bytes) and len(k)==32 for k in tts._cache)


def test_tts_failure_is_not_cached(monkeypatch):
    monkeypatch.setattr(tts,"_start",lambda:(_ for _ in ()).throw(tts.LocalTTSError("not_installed","missing")))
    with pytest.raises(tts.LocalTTSError):tts.synthesize("你好")
    assert tts.cache_info()["items"] == 0


def test_real_offline_tts_cache(tmp_path,monkeypatch):
    models = ROOT.parent/"speech_speed_test_data"
    if not (models/"model.safetensors").exists() or not BASELINE.exists():
        pytest.skip("real offline model fixture not installed")
    pytest.importorskip("torch");pytest.importorskip("transformers");pytest.importorskip("taibun")
    for name in ("local_taigi_worker.py","taigi_text.py","taigi_pronunciations.json"):
        shutil.copy2(BASELINE/name,tmp_path/name)
    (tmp_path/"_speech_models").mkdir()
    (tmp_path/"_speech_models"/"mms-tts-nan").symlink_to(models,target_is_directory=True)
    monkeypatch.setattr(tts,"ROOT",tmp_path);monkeypatch.setattr(tts,"MODEL",models);monkeypatch.setattr(tts,"PYTHON",Path(sys.executable))
    tts.shutdown()
    start=time.perf_counter();first=tts.synthesize("你好，請問哪裡痛？");first_time=time.perf_counter()-start
    pid=tts._process.pid
    start=time.perf_counter();second=tts.synthesize("你好，請問哪裡痛？");second_time=time.perf_counter()-start
    assert first == second and tts._process.pid == pid
    with wave.open(io.BytesIO(first)) as f:assert f.getframerate()==16000 and f.getnframes()>1000
    assert second_time < first_time
    print(f"REAL_TTS_CACHE first={first_time:.4f}s cached={second_time:.4f}s bytes={len(first)}")


def test_non_speech_functions_unchanged():
    if not BASELINE.exists():pytest.skip("source baseline not installed")
    before=(BASELINE/"taigi_asr.py").read_text();after=(ROOT/"taigi_asr.py").read_text()
    for name,nextname in [("_prompt","_load_model"),("_decode_audio","_has_signal"),("_has_signal","_traditional"),("_traditional","_result"),("_result","_transcribe_details")]:
        assert before[before.index("def "+name):before.index("def "+nextname)] == after[after.index("def "+name):after.index("def "+nextname)]
    assert before[before.index("async def _synthesize"):before.index("def _error")] == after[after.index("async def _synthesize"):after.index("def _error")]


def test_installer_uses_uploaded_version_preserves_other_files_and_restores(tmp_path):
    if not BASELINE.exists():pytest.skip("source baseline not installed")
    for name in ("taigi_asr.py","local_taigi_tts.py","speech_engine.js","speech_check.html"):
        shutil.copy2(BASELINE/name,tmp_path/name)
    protected={"app.py":b"backend untouched", "index.html":b"frontend untouched", "taigi_pronunciations.json":b"custom pronunciations", "keep.db":b"patient database"}
    for name,value in protected.items():(tmp_path/name).write_bytes(value)
    command=[sys.executable,str(ROOT/"apply_speech_speed.py"),"--project",str(tmp_path)]
    result=subprocess.run(command,capture_output=True,text=True)
    assert result.returncode==0,result.stderr
    assert (tmp_path/"speech_runtime.py").is_file()
    for name,value in protected.items():assert (tmp_path/name).read_bytes()==value
    backup=next(tmp_path.glob("speech_speed_backup_*"))
    result=subprocess.run(command+["--restore",str(backup)],capture_output=True,text=True)
    assert result.returncode==0,result.stderr
    assert not (tmp_path/"speech_runtime.py").exists()
    assert (tmp_path/"taigi_asr.py").read_bytes()==(BASELINE/"taigi_asr.py").read_bytes()


def test_installer_refuses_newer_program_without_any_write(tmp_path):
    (tmp_path/"app.py").write_text("backend")
    (tmp_path/"taigi_asr.py").write_text("newer unrelated modifications")
    result=subprocess.run([sys.executable,str(ROOT/"apply_speech_speed.py"),"--project",str(tmp_path)],capture_output=True,text=True)
    assert result.returncode==1
    assert (tmp_path/"taigi_asr.py").read_text()=="newer unrelated modifications"
    assert not list(tmp_path.glob("speech_speed_backup_*"))
