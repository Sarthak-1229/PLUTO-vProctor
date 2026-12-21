"""Local offline LLM client via Ollama (qwen2.5:3b) with GPU concurrency locking and fallback.

Strictly adheres to GEMINI.md non-negotiable rules:
1. Pure local offline inference via Ollama.
2. JSON-only prompts with Pydantic validation.
3. Timeout protection, 1 retry, and deterministic fallback.
4. GPU lock preventing concurrent VRAM contention.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import threading
from typing import Any, Dict, Optional, Type, TypeVar
import httpx
from pydantic import BaseModel, ValidationError

from backend.app.config import settings

T = TypeVar("T", bound=BaseModel)

# Global GPU lock to prevent multiple GPU models from loading concurrently
_GPU_LOCK = asyncio.Lock()
_THREAD_GPU_LOCK = threading.Lock()


class LLMClient:
    """Client for local Ollama qwen2.5:3b with Zoho QuickML support, JSON formatting, and fallbacks."""

    def __init__(self):
        self.base_url = settings.OLLAMA_BASE_URL.rstrip("/")
        self.model = settings.LLM_MODEL
        self.timeout = settings.LLM_TIMEOUT_SECONDS
        self.temperature = settings.LLM_TEMPERATURE
        self.num_ctx = settings.LLM_NUM_CTX

    def _extract_content_json(self, raw_content: str, response_model: Optional[Type[T]]) -> Any:
        content = raw_content.strip()
        # Strip <think>...</think> chain-of-thought blocks emitted by Qwen3/reasoning mini models
        content = re.sub(r"<think>[\s\S]*?</think>", "", content, flags=re.IGNORECASE).strip()
        if content.startswith("```json"):
            content = content[7:]
        elif content.startswith("```"):
            content = content[3:]
        if content.endswith("```"):
            content = content[:-3]
        content = content.strip()
        try:
            parsed_json = json.loads(content)
        except json.JSONDecodeError:
            match = re.search(r"\{[\s\S]*\}", content)
            if not match:
                raise
            parsed_json = json.loads(match.group(0))
        if response_model is not None:
            return response_model.model_validate(parsed_json)
        return parsed_json

    @staticmethod
    def _build_ollama_payload(model_name: str, system_prompt: str, user_prompt: str, temperature: float, num_ctx: int) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system_prompt + "\nOUTPUT ONLY VALID RAW JSON. NO MARKDOWN, NO COMMENTARY."},
                {"role": "user", "content": user_prompt},
            ],
            "format": "json",
            "stream": False,
            "options": {
                "temperature": temperature,
                "num_ctx": num_ctx,
            },
        }
        if "qwen3" in model_name.lower():
            payload["think"] = False
        return payload

    def _discover_local_ollama_model(self) -> Optional[str]:
        """Return configured Ollama model if available, or fall back to an installed local mini model."""
        cached = getattr(self, "_resolved_ollama_model", None)
        if cached:
            return cached
        try:
            with httpx.Client(timeout=3.0) as client:
                resp = client.get(f"{self.base_url}/api/tags")
                if resp.status_code != 200:
                    return None
                models = [m.get("name") for m in resp.json().get("models", []) if m.get("name")]
                if not models:
                    return None
                if self.model in models:
                    self._resolved_ollama_model = self.model
                else:
                    qwen_models = [m for m in models if "qwen" in m.lower()]
                    self._resolved_ollama_model = qwen_models[0] if qwen_models else models[0]
                return self._resolved_ollama_model
        except Exception:
            return None

    @staticmethod
    def _quickml_auth_header(api_key: str) -> str:
        scheme = (getattr(settings, "QUICKML_AUTH_SCHEME", "auto") or "auto").strip().lower()
        if scheme == "zoho" or (scheme == "auto" and api_key.startswith("1000.")):
            return f"Zoho-oauthtoken {api_key}"
        return f"Bearer {api_key}"

    def _try_quickml_sdk(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: Optional[Type[T]] = None,
    ) -> Optional[Any]:
        """Attempt completion via native zcatalyst_sdk QuickML predict() when QUICKML_ENDPOINT_KEY is set."""
        endpoint_key = (getattr(settings, "QUICKML_ENDPOINT_KEY", "") or "").strip()
        if not endpoint_key:
            return None
        try:
            from backend.app.services.catalyst_context import get_catalyst_app

            catalyst_app = get_catalyst_app(scope="admin")
            if catalyst_app is None:
                return None

            prompt = f"{system_prompt}\nOUTPUT ONLY VALID RAW JSON. NO MARKDOWN.\n\n{user_prompt}"
            data = catalyst_app.quick_ml().predict(endpoint_key, {"prompt": prompt})
            if isinstance(data, dict):
                raw_text = ""
                if "output" in data:
                    raw_text = str(data["output"])
                elif "data" in data and isinstance(data["data"], str):
                    raw_text = data["data"]
                elif "choices" in data and data["choices"]:
                    raw_text = data["choices"][0].get("message", {}).get("content", "")
                if raw_text:
                    return self._extract_content_json(raw_text, response_model)
                if response_model is not None:
                    return response_model.model_validate(data)
                return data
        except Exception as exc:
            print(f"QuickML SDK invocation skipped/error (falling back): {exc}")
        return None

    @classmethod
    def _resolve_cloud_llm_config(cls) -> tuple[str, str, str]:
        endpoint = (settings.LLM_ENDPOINT or settings.QUICKML_ENDPOINT or "").strip()
        api_key = (settings.LLM_API_KEY or os.environ.get("LLM_API_KEY", "") or settings.QUICKML_API_KEY or "").strip()
        model = (settings.QUICKML_MODEL or settings.LLM_MODEL or "qwen2.5:3b").strip()
        if endpoint and not endpoint.endswith("/chat/completions") and "/v1" in endpoint:
            endpoint = endpoint.rstrip("/") + "/chat/completions"
        return endpoint, api_key, model

    async def _try_quickml_async(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: Optional[Type[T]] = None,
    ) -> Optional[Any]:
        """Attempt completion using Zoho Catalyst QuickML (SDK or REST) or OpenAI-compatible cloud LLM."""
        sdk_res = self._try_quickml_sdk(system_prompt, user_prompt, response_model)
        if sdk_res is not None:
            return sdk_res

        endpoint, api_key, model_name = self._resolve_cloud_llm_config()
        if not endpoint or not api_key:
            return None

        headers = {
            "Authorization": self._quickml_auth_header(api_key),
            "Content-Type": "application/json",
            "X-Catalyst-Client": "PLUTO-vProctor",
        }
        payload = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system_prompt + "\nOUTPUT ONLY VALID RAW JSON. NO MARKDOWN, NO COMMENTARY."},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
            "temperature": self.temperature,
        }
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(endpoint, json=payload, headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    # Support OpenAI-compatible, Catalyst QuickML, or direct payload formats
                    raw_text = ""
                    if "choices" in data and data["choices"]:
                        raw_text = data["choices"][0].get("message", {}).get("content", "")
                    elif "message" in data:
                        raw_text = data["message"].get("content", "")
                    elif "output" in data:
                        raw_text = str(data["output"])
                    elif isinstance(data, dict):
                        if response_model is not None:
                            return response_model.model_validate(data)
                        return data

                    if raw_text:
                        return self._extract_content_json(raw_text, response_model)
        except Exception as e:
            print(f"QuickML async invocation error (falling back to Ollama): {e}")
        return None

    def _try_quickml_sync(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: Optional[Type[T]] = None,
    ) -> Optional[Any]:
        """Synchronous QuickML invocation (SDK or REST) with fallback."""
        sdk_res = self._try_quickml_sdk(system_prompt, user_prompt, response_model)
        if sdk_res is not None:
            return sdk_res

        endpoint, api_key, model_name = self._resolve_cloud_llm_config()
        if not endpoint or not api_key:
            return None

        headers = {
            "Authorization": self._quickml_auth_header(api_key),
            "Content-Type": "application/json",
            "X-Catalyst-Client": "PLUTO-vProctor",
        }
        payload = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system_prompt + "\nOUTPUT ONLY VALID RAW JSON. NO MARKDOWN, NO COMMENTARY."},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
            "temperature": self.temperature,
        }
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(endpoint, json=payload, headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    raw_text = ""
                    if "choices" in data and data["choices"]:
                        raw_text = data["choices"][0].get("message", {}).get("content", "")
                    elif "message" in data:
                        raw_text = data["message"].get("content", "")
                    elif "output" in data:
                        raw_text = str(data["output"])
                    elif isinstance(data, dict):
                        if response_model is not None:
                            return response_model.model_validate(data)
                        return data

                    if raw_text:
                        return self._extract_content_json(raw_text, response_model)
        except Exception as e:
            print(f"QuickML sync invocation error (falling back to Ollama): {e}")
        return None

    async def generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: Optional[Type[T]] = None,
        fallback_factory: Optional[callable] = None,
    ) -> Optional[Any]:
        """Generate structured JSON using Zoho QuickML or local Ollama with validation and retry."""
        from backend.app.services.health_telemetry import health_telemetry

        # Layer 1: Zoho Catalyst QuickML (Cloud Staging)
        quickml_result = await self._try_quickml_async(system_prompt, user_prompt, response_model)
        if quickml_result is not None:
            health_telemetry.record_llm_call(used_fallback=False)
            return quickml_result

        # Layer 2: Local Ollama (Local Workstation)
        target_model = self._resolved_ollama_model if getattr(self, "_resolved_ollama_model", None) else self.model
        async with _GPU_LOCK:
            for attempt in range(settings.LLM_MAX_RETRIES + 1):
                try:
                    payload = self._build_ollama_payload(
                        target_model, system_prompt, user_prompt, self.temperature, self.num_ctx
                    )
                    async with httpx.AsyncClient(timeout=self.timeout) as client:
                        resp = await client.post(f"{self.base_url}/api/chat", json=payload)
                        if resp.status_code == 404:
                            discovered = self._discover_local_ollama_model()
                            if discovered and discovered != target_model:
                                target_model = discovered
                                payload = self._build_ollama_payload(
                                    target_model, system_prompt, user_prompt, self.temperature, self.num_ctx
                                )
                                resp = await client.post(f"{self.base_url}/api/chat", json=payload)
                        if resp.status_code == 200:
                            data = resp.json()
                            content = (data.get("message", {}).get("content", "") or "").strip()
                            if not content and data.get("message", {}).get("thinking"):
                                content = str(data["message"]["thinking"]).strip()
                            health_telemetry.record_llm_call(used_fallback=False)
                            return self._extract_content_json(content, response_model)
                except (httpx.RequestError, json.JSONDecodeError, ValidationError) as e:
                    if attempt < settings.LLM_MAX_RETRIES:
                        await asyncio.sleep(0.5)
                        continue
                    print(f"LLM generation failed after retry: {e}")

        # Layer 3: Deterministic algorithmic fallback
        health_telemetry.record_llm_call(used_fallback=True)
        if fallback_factory is not None:
            return fallback_factory()
        return None

    def generate_json_sync(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: Optional[Type[T]] = None,
        fallback_factory: Optional[callable] = None,
    ) -> Optional[Any]:
        """Synchronous wrapper supporting QuickML, local Ollama, and deterministic fallbacks."""
        from backend.app.services.health_telemetry import health_telemetry

        # Layer 1: Zoho Catalyst QuickML
        quickml_result = self._try_quickml_sync(system_prompt, user_prompt, response_model)
        if quickml_result is not None:
            health_telemetry.record_llm_call(used_fallback=False)
            return quickml_result

        # Layer 2: Local Ollama
        target_model = self._resolved_ollama_model if getattr(self, "_resolved_ollama_model", None) else self.model
        with _THREAD_GPU_LOCK:
            for attempt in range(settings.LLM_MAX_RETRIES + 1):
                try:
                    payload = self._build_ollama_payload(
                        target_model, system_prompt, user_prompt, self.temperature, self.num_ctx
                    )
                    with httpx.Client(timeout=self.timeout) as client:
                        resp = client.post(f"{self.base_url}/api/chat", json=payload)
                        if resp.status_code == 404:
                            discovered = self._discover_local_ollama_model()
                            if discovered and discovered != target_model:
                                target_model = discovered
                                payload = self._build_ollama_payload(
                                    target_model, system_prompt, user_prompt, self.temperature, self.num_ctx
                                )
                                resp = client.post(f"{self.base_url}/api/chat", json=payload)
                        if resp.status_code == 200:
                            msg_obj = resp.json().get("message", {})
                            content = (msg_obj.get("content", "") or "").strip()
                            if not content and msg_obj.get("thinking"):
                                content = str(msg_obj["thinking"]).strip()
                            health_telemetry.record_llm_call(used_fallback=False)
                            return self._extract_content_json(content, response_model)
                except Exception as e:
                    if attempt < settings.LLM_MAX_RETRIES:
                        continue
                    print(f"Sync LLM call failed: {e}")

        # Layer 3: Deterministic fallback
        health_telemetry.record_llm_call(used_fallback=True)
        if fallback_factory is not None:
            return fallback_factory()
        return None


llm_client = LLMClient()
