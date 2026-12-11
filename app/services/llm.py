"""Gọi Ollama: sinh JSON theo schema, embedding. Tên mô hình lấy từ config.toml."""
import json
import re

import httpx

from ..config import CFG

AI = CFG["ai"]


class LLMError(Exception):
    pass


def available() -> bool:
    try:
        return httpx.get(AI["ollama_url"] + "/api/tags", timeout=3).status_code == 200
    except Exception:  # noqa: BLE001
        return False


def models(url: str | None = None) -> list[str]:
    try:
        r = httpx.get((url or AI["ollama_url"]) + "/api/tags", timeout=3).json()
        return [m["name"] for m in r.get("models", [])]
    except Exception:  # noqa: BLE001
        return []


def embed_url() -> str:
    return AI.get("embed_url") or AI["ollama_url"]


def _extract_json(text: str):
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            return json.loads(m.group(0))
        raise


def chat_json(system: str, user: str, schema: dict | None = None, retries: int = 1) -> dict:
    payload = {
        "model": AI["chat_model"], "stream": False, "format": schema or "json",
        "options": {"temperature": 0, "num_ctx": 8192},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    if AI["chat_model"].startswith("qwen3"):
        payload["think"] = False
    last = None
    for _ in range(retries + 1):
        try:
            r = httpx.post(AI["ollama_url"] + "/api/chat", json=payload, timeout=AI["timeout_seconds"])
            r.raise_for_status()
            return _extract_json(r.json()["message"]["content"])
        except (httpx.HTTPError, json.JSONDecodeError, KeyError) as e:
            last = e
    raise LLMError(f"Lỗi gọi Ollama ({AI['chat_model']}): {type(last).__name__}: {last}")


def chat_text(system: str, user: str) -> str:
    payload = {
        "model": AI["chat_model"], "stream": False, "options": {"temperature": 0.3, "num_ctx": 8192},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    if AI["chat_model"].startswith("qwen3"):
        payload["think"] = False
    try:
        r = httpx.post(AI["ollama_url"] + "/api/chat", json=payload, timeout=AI["timeout_seconds"])
        r.raise_for_status()
        return r.json()["message"]["content"].strip()
    except (httpx.HTTPError, KeyError) as e:
        raise LLMError(f"Lỗi gọi Ollama ({AI['chat_model']}): {type(e).__name__}: {e}") from e


def embed(texts: list[str]) -> list[list[float]]:
    try:
        r = httpx.post(embed_url() + "/api/embed",
                       json={"model": AI["embed_model"], "input": texts}, timeout=120)
        r.raise_for_status()
        return r.json()["embeddings"]
    except (httpx.HTTPError, KeyError) as e:
        raise LLMError(f"Lỗi embedding ({AI['embed_model']}): {type(e).__name__}") from e
