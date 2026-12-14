"""Resident CPU MMS worker. JSON lines protocol; no network during synthesis."""
import argparse
import base64
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import wave

ROOT = Path(__file__).resolve().parent
MODEL_DIR = ROOT / "_speech_models" / "mms-tts-nan"
MODEL_ID = "facebook/mms-tts-nan"


class LocalModel:
    def __init__(self, directory=MODEL_DIR):
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        os.environ["TOKENIZERS_PARALLELISM"] = "false"
        import torch
        from transformers import AutoTokenizer, VitsModel
        torch.set_num_threads(min(4, os.cpu_count() or 2))
        self.torch = torch
        self.tokenizer = AutoTokenizer.from_pretrained(str(directory), local_files_only=True, trust_remote_code=False)
        self.model = VitsModel.from_pretrained(str(directory), local_files_only=True, trust_remote_code=False, use_safetensors=True).to("cpu").eval()
        self.vocab = self.tokenizer.get_vocab()

    def render(self, text, text_format="hanzi"):
        import numpy as np
        from taigi_text import prepare_text, tokenizer_input
        prepared = prepare_text(text, text_format)
        tokens = tokenizer_input(prepared["romanized"], self.vocab)
        encoded = self.tokenizer(tokens, return_tensors="pt")
        if encoded["input_ids"].numel() < 2:
            raise ValueError("沒有可朗讀的讀音。")
        with self.torch.inference_mode():
            self.torch.manual_seed(2026)
            samples = self.model(**encoded).waveform[0].detach().cpu().numpy()
        rate = int(self.model.config.sampling_rate)
        if not samples.size or samples.size > rate * 120 or not np.isfinite(samples).all():
            raise ValueError("模型產生的音訊無效或過長，請縮短句子。")
        pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2")
        output = io.BytesIO()
        with wave.open(output, "wb") as audio:
            audio.setparams((1, 2, rate, 0, "NONE", "not compressed"))
            audio.writeframes(pcm.tobytes())
        return output.getvalue(), {**prepared, "model_text": tokens, "sampling_rate": rate,
                                   "duration_seconds": round(samples.size / rate, 2)}


def serve():
    engine = None
    from taigi_text import TextNotSupported
    for line in sys.stdin:
        try:
            if len(line) > 16384:
                raise TextNotSupported("文字請求過長。")
            request = json.loads(line)
            with contextlib.redirect_stdout(sys.stderr):
                if engine is None:
                    engine = LocalModel()
                audio, details = engine.render(request.get("text"), request.get("text_format", "hanzi"))
            result = {"status": "success", "audio": base64.b64encode(audio).decode("ascii"), "details": details}
        except TextNotSupported as error:
            result = {"status": "error", "code": "unsupported_pronunciation", "message": str(error)}
        except Exception as error:
            # Only exception type is logged; never echo text/identity details.
            print("本機台語模型錯誤：" + type(error).__name__, file=sys.stderr)
            result = {"status": "error", "code": "local_model_error", "message": "本機台語模型無法載入或合成，請重新執行安裝程式，並確認模型已完整下載。"}
        print(json.dumps(result, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--test", action="store_true")
    args = parser.parse_args()
    if args.serve:
        serve()
    else:
        engine = LocalModel()
        audio, details = engine.render("你好，請問哪裡痛？")
        path = ROOT / "local_taigi_demo.wav"
        path.write_bytes(audio)
        print("本機台語合成成功：" + str(path))
        print("請試聽腔口與讀音；生成成功不代表發音正確。")
        print(json.dumps(details, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
