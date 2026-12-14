"""OpenAI 模型設定：預設模型與取樣參數。要換模型只改 .env 的 OPENAI_MODEL（或這裡的 DEFAULT_MODEL）。"""
import os

DEFAULT_MODEL = "gpt-5.6-sol"
# 這些系列的模型只接受預設的 temperature，傳 0 或 0.2 會回 400（實測 gpt-6 系列如此）
FIXED_TEMPERATURE_PREFIXES = ("gpt-5", "gpt-6", "o1", "o3", "o4")


def model_name() -> str:
    return (os.getenv("OPENAI_MODEL") or "").strip() or DEFAULT_MODEL


def sampling(temperature: float) -> dict:
    """舊模型（例如 gpt-4o-mini）照原本帶 temperature；新模型不能帶，回空字典。"""
    return {} if model_name().startswith(FIXED_TEMPERATURE_PREFIXES) else {"temperature": temperature}
