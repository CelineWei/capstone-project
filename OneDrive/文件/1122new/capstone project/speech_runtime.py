"""Speech inference resources only. No changes to clinical/application rules."""
from collections import OrderedDict
import gc
import os
from pathlib import Path

GIB = 1024 ** 3


def available_memory():
    """Available host RAM, not total installed RAM. Unknown -> conservative."""
    try:
        if os.name == "nt":
            import ctypes
            class MemoryStatus(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                            ("total_phys", ctypes.c_ulonglong), ("avail_phys", ctypes.c_ulonglong),
                            ("total_page", ctypes.c_ulonglong), ("avail_page", ctypes.c_ulonglong),
                            ("total_virtual", ctypes.c_ulonglong), ("avail_virtual", ctypes.c_ulonglong),
                            ("avail_extended", ctypes.c_ulonglong)]
            status = MemoryStatus()
            status.length = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.avail_phys)
        else:
            for line in Path("/proc/meminfo").read_text().splitlines():
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, AttributeError):
        pass
    return None


def gpu_runtime_ready():
    # A driver alone is insufficient. Check the required CUDA/cuDNN libraries
    # before selecting GPU, instead of risking a native missing-library failure.
    try:
        import ctypes
        if os.name == "nt":
            for name in ("cublas64_12.dll", "cudnn64_9.dll"):
                ctypes.WinDLL(name)
        else:
            for name in ("libcublas.so.12", "libcudnn.so.9"):
                ctypes.CDLL(name)
        return True
    except (OSError, AttributeError):
        return False


def cuda_compute_type():
    """Detect CT2 support; actual load/inference can still fail -> CPU fallback."""
    try:
        if not gpu_runtime_ready():
            return None
        import ctranslate2
        if ctranslate2.get_cuda_device_count() < 1:
            return None
        supported = ctranslate2.get_supported_compute_types("cuda", 0)
        return next((value for value in ("int8_float16", "float16", "int8") if value in supported), None)
    except Exception:
        return None


class ModelPool:
    """Called under the existing ASR inference lock. At most two CPU models.

    GPU retains a single model to limit VRAM use. CPU may keep both languages
    only when enough RAM is available. No startup downloads or worker threads.
    """
    def __init__(self, model_ids, threads, states, factory=None, probe=None, memory=None):
        self.model_ids, self.threads, self.states = model_ids, threads, states
        self.factory = factory
        self.probe = probe or cuda_compute_type
        self.memory = memory or available_memory
        self.models = OrderedDict()
        self.preferred = None
        self.cuda_disabled = False
        self.fallback_reason = None
        self.hits = 0
        self.loads = 0

    def _device(self):
        if self.preferred is None:
            choice = os.getenv("SPEECH_ASR_DEVICE", "auto").lower()
            compute = self.probe() if choice != "cpu" else None
            self.preferred = ("cuda", compute) if compute else ("cpu", "int8")
            if choice != "cpu" and not compute:
                self.fallback_reason = "cuda_unavailable_or_runtime_missing"
        return ("cpu", "int8") if self.cuda_disabled else self.preferred

    def _evict(self, lang):
        record = self.models.pop(lang, None)
        if record is not None:
            try:
                record[0].model.unload_model()
            except (AttributeError, RuntimeError):
                pass
            self.states[lang] = "not_loaded"
            del record
            gc.collect()

    def disable_cuda(self, reason):
        self.cuda_disabled = True
        self.fallback_reason = reason
        for lang, record in list(self.models.items()):
            if record[1] == "cuda":
                self._evict(lang)

    def get(self, lang):
        if lang in self.models:
            self.hits += 1
            self.models.move_to_end(lang)
            return self.models[lang][0]
        device, compute = self._device()
        free = self.memory()
        # SPEECH_ASR_CACHE_MODELS=1 forces minimal memory; 2 permits (not forces)
        # two models, still subject to the available-RAM safeguard.
        permitted = os.getenv("SPEECH_ASR_CACHE_MODELS", "2") != "1"
        # 保留兩個模型所需的可用記憶體（GB）；預設 6。可用 SPEECH_ASR_MIN_FREE_GB 調整，
        # 調低可避免國語／台語來回切換時反覆卸載、重載模型（每次要等 10 秒以上）。
        try:
            min_free = float(os.getenv("SPEECH_ASR_MIN_FREE_GB", "6"))
        except ValueError:
            min_free = 6.0
        capacity = 2 if permitted and device == "cpu" and free is not None and free >= min_free * GIB else 1
        while len(self.models) >= capacity:
            self._evict(next(iter(self.models)))
        factory = self.factory
        if factory is None:
            from faster_whisper import WhisperModel
            factory = WhisperModel
        try:
            model = factory(self.model_ids[lang], device=device, compute_type=compute, cpu_threads=self.threads)
        except Exception:
            if device != "cuda":
                raise
            self.disable_cuda("cuda_load_failed")
            device, compute = "cpu", "int8"
            model = factory(self.model_ids[lang], device=device, compute_type=compute, cpu_threads=self.threads)
        self.loads += 1
        self.models[lang] = (model, device, compute)
        self.states[lang] = "ready"
        return model

    def device_for(self, lang):
        record = self.models.get(lang)
        return record[1] if record else None

    def info(self):
        records = self.models.copy()
        return {"preferred_device": self.preferred[0] if self.preferred else "not_initialized",
                "fallback_reason": self.fallback_reason, "cache_hits": self.hits, "model_loads": self.loads,
                "loaded": {lang: {"device": value[1], "compute_type": value[2]} for lang, value in records.items()}}
