"""Клиенты LLM. Агент знает только интерфейс LLM.complete(): провайдера можно менять в .env."""
from __future__ import annotations

import asyncio
import json
import re
import ssl
import threading
import time
import urllib.error
import urllib.request
import uuid

from .config import settings


class LLMError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class LLMQuotaError(LLMError):
    """Permanent contest quota exhaustion; retrying cannot help."""


class LLM:
    async def complete(self, prompt: str, system: str = "") -> str:
        raise NotImplementedError


def extract_json(text: str):
    """Достаёт JSON из ответа модели (с ```-обёрткой или лишним текстом вокруг)."""
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.S)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        pass
    starts = [i for i in (t.find("{"), t.find("[")) if i != -1]
    if not starts:
        raise LLMError("В ответе модели нет JSON")
    start = min(starts)
    end = max(t.rfind("}"), t.rfind("]"))
    try:
        return json.loads(t[start:end + 1])
    except json.JSONDecodeError as e:
        raise LLMError(f"Некорректный JSON от модели: {e}")


def _http(url: str, headers: dict, body: bytes | None, timeout: float, method: str = "POST", context=None) -> dict:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=context) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read(16384)
        try:
            error_code = json.loads(body).get("error", {}).get("code")
        except (ValueError, AttributeError):
            error_code = None
        cls = LLMQuotaError if error_code == "insufficient_quota" else LLMError
        raise cls(f"HTTP {e.code}: {body[:300].decode('utf-8', 'replace')}", e.code)
    except Exception as e:
        raise LLMError(str(e))


def _post_json(url: str, headers: dict, payload: dict, timeout: float) -> dict:
    return _http(url, headers, json.dumps(payload).encode(), timeout)


class OpenAICompatLLM(LLM):
    """Любой сервис с OpenAI-совместимым /chat/completions (OpenAI, vLLM, Ollama, OpenRouter, ...)."""

    async def complete(self, prompt: str, system: str = "") -> str:
        url = settings.llm_base_url.rstrip("/") + "/chat/completions"
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {settings.llm_api_key}"}
        messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        payload = {"model": settings.llm_model, "messages": messages, "temperature": 0.2}
        data = await asyncio.to_thread(_post_json, url, headers, payload, settings.llm_timeout_s)
        return data["choices"][0]["message"]["content"]


class AnthropicLLM(LLM):
    async def complete(self, prompt: str, system: str = "") -> str:
        headers = {"Content-Type": "application/json", "x-api-key": settings.llm_api_key,
                   "anthropic-version": "2023-06-01"}
        payload = {"model": settings.llm_model or "claude-sonnet-5-5", "max_tokens": 4096,
                   "system": system, "messages": [{"role": "user", "content": prompt}]}
        data = await asyncio.to_thread(_post_json, "https://api.anthropic.com/v1/messages",
                                       headers, payload, settings.llm_timeout_s)
        return "".join(b.get("text", "") for b in data["content"])


class GigaChatLLM(LLM):
    """GigaChat (Сбер): обмен ключа авторизации на токен (живёт ~30 мин), кэш, авто-обновление, повтор при 401/429."""

    def __init__(self):
        self._token = ""
        self._expires = 0.0
        self._lock = threading.Lock()

    def _ssl_context(self):
        if not settings.gigachat_verify_ssl:
            return ssl._create_unverified_context()
        if settings.gigachat_ca_bundle:
            return ssl.create_default_context(cafile=settings.gigachat_ca_bundle)
        return None                                   # системные сертификаты

    def _get_token(self, force: bool = False) -> str:
        with self._lock:
            if not force and self._token and time.time() < self._expires - 60:
                return self._token
            if not settings.llm_api_key:
                raise LLMError("Не задан LLM_API_KEY (ключ авторизации GigaChat)")
            headers = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json",
                       "RqUID": str(uuid.uuid4()), "Authorization": f"Basic {settings.llm_api_key}"}
            body = f"scope={settings.gigachat_scope}".encode()
            data = _http(settings.gigachat_auth_url, headers, body, settings.llm_timeout_s,
                         context=self._ssl_context())
            self._token = data["access_token"]
            exp = data.get("expires_at")                   # миллисекунды с эпохи
            self._expires = exp / 1000 if exp else time.time() + 1500
            return self._token

    def _call(self, method: str, path: str, payload: dict | None):
        url = settings.gigachat_base_url.rstrip("/") + path
        body = json.dumps(payload).encode() if payload is not None else None
        refreshed = False
        for attempt in range(4):
            headers = {"Content-Type": "application/json", "Accept": "application/json",
                       "Authorization": f"Bearer {self._get_token()}"}
            try:
                return _http(url, headers, body, settings.llm_timeout_s, method, self._ssl_context())
            except LLMError as e:
                if e.status == 401 and not refreshed:        # токен протух — обновляем один раз
                    self._get_token(force=True)
                    refreshed = True
                elif e.status == 429 and attempt < 3:        # лимит запросов — ждём и повторяем
                    time.sleep(2 * (attempt + 1))
                else:
                    raise

    def list_models(self) -> list[str]:
        return [m["id"] for m in self._call("GET", "/models", None)["data"]]

    def _complete_sync(self, prompt: str, system: str) -> str:
        messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        payload = {"model": settings.llm_model or "GigaChat", "messages": messages,
                   "temperature": 0.2, "max_tokens": 4096}
        return self._call("POST", "/chat/completions", payload)["choices"][0]["message"]["content"]

    async def complete(self, prompt: str, system: str = "") -> str:
        return await asyncio.to_thread(self._complete_sync, prompt, system)


class QwenContestLLM(OpenAICompatLLM):
    """Официальный OpenAI-compatible endpoint хак-контеста."""
    async def complete(self, prompt: str, system: str = "") -> str:
        url = "https://hack-contest.hse-hack-club.ru/v1/chat/completions"
        key = settings.team_api_key or settings.llm_api_key
        if not key:
            raise LLMError("Не задан TEAM_API_KEY (ключ команды)")
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {key}"}
        messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        payload = {"model": "Qwen/Qwen3-Coder-Next", "messages": messages, "max_tokens": 4096, "temperature": 0.2}
        data = await asyncio.to_thread(_post_json, url, headers, payload, settings.llm_timeout_s)
        return data["choices"][0]["message"]["content"]


def make_llm() -> LLM:
    p = settings.llm_provider.lower()
    if p == "mock":
        from .mock_llm import MockLLM
        return MockLLM()
    if p == "openai":
        return OpenAICompatLLM()
    if p == "qwen":
        return QwenContestLLM()
    if p == "anthropic":
        return AnthropicLLM()
    if p == "gigachat":
        return GigaChatLLM()
    raise LLMError(f"Неизвестный LLM_PROVIDER: {p}")
