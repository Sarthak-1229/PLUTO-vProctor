"""LLM client supporting cloud OpenAI-compatible/QuickML (semaphore + Retry-After + circuit breaker)
and local offline Ollama (GPU lock protected) with Pydantic validation and deterministic fallbacks.

P4 guarantees:
- P-4: `_GPU_LOCK` / `_THREAD_GPU_LOCK` apply ONLY to local Ollama mode.
- Cloud mode NEVER falls through to localhost Ollama on 429/5xx/timeout (goes straight to Layer 3).
- Cloud concurrency bounded by `LLM_MAX_CONCURRENCY` semaphore.
- Retries on 429 / 5xx / timeout with exponential backoff, jitter, and server `Retry-After`.
- Circuit breaker opens after 5 failures within 60 s and probes half-open after cooldown.
- Every call records telemetry (including fallback rate over the last 1 h).
"""
from __future__ import annotations

import asyncio
from collections import deque
import json
import random
import re
import threading
import time
from typing import Any, Deque, Dict, Optional, Tuple, Type, TypeVar
import httpx
from pydantic import BaseModel, ValidationError

from backend.app.config import settings
from backend.app.services.provider_diagnostics import provider_error

T = TypeVar("T", bound=BaseModel)

# Global GPU lock strictly for local 6 GB VRAM Ollama inference (NEVER held on cloud calls!)
_GPU_LOCK = asyncio.Lock()
_THREAD_GPU_LOCK = threading.Lock()


class CircuitBreaker:
    """Thread-safe sliding-window circuit breaker: closed -> open -> half_open -> closed."""

    def __init__(self, *, failure_threshold: int = 5, window_seconds: int = 60, cooldown_seconds: int = 60) -> None:
        self.failure_threshold = max(1, int(failure_threshold))
        self.window_seconds = max(1, int(window_seconds))
        self.cooldown_seconds = max(1, int(cooldown_seconds))
        self._lock = threading.Lock()
        self._failures: Deque[float] = deque()
        self._state: str = "closed"
        self._opened_at: float = 0.0
        self._half_open_in_flight: bool = False

    @property
    def state(self) -> str:
        with self._lock:
            if self._state == "open" and (time.monotonic() - self._opened_at) >= self.cooldown_seconds:
                return "half_open"
            return self._state

    def allow_request(self) -> bool:
        now = time.monotonic()
        with self._lock:
            if self._state == "closed":
                return True
            if self._state == "open":
                if (now - self._opened_at) >= self.cooldown_seconds:
                    self._state = "half_open"
                    self._half_open_in_flight = True
                    return True
                return False
            # half_open: allow a single probe
            if not self._half_open_in_flight:
                self._half_open_in_flight = True
                return True
            return False

    def record_success(self) -> None:
        with self._lock:
            self._failures.clear()
            self._state = "closed"
            self._opened_at = 0.0
            self._half_open_in_flight = False

    def record_failure(self) -> None:
        now = time.monotonic()
        with self._lock:
            if self._state == "half_open":
                self._state = "open"
                self._opened_at = now
                self._half_open_in_flight = False
                return
            cutoff = now - self.window_seconds
            while self._failures and self._failures[0] < cutoff:
                self._failures.popleft()
            self._failures.append(now)
            if len(self._failures) >= self.failure_threshold:
                self._state = "open"
                self._opened_at = now
                self._half_open_in_flight = False

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()
            self._state = "closed"
            self._opened_at = 0.0
            self._half_open_in_flight = False


def _parse_retry_after_seconds(headers: Any, default_delay: float) -> float:
    if not headers:
        return default_delay
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if not raw:
        return default_delay
    try:
        return max(0.05, min(10.0, float(str(raw).strip())))
    except ValueError:
        return default_delay


def _extract_cloud_text(data: Any, response_model: Optional[Type[T]], parser) -> Optional[Any]:
    raw_text = ""
    if isinstance(data, dict):
        if "choices" in data and data["choices"]:
            raw_text = data["choices"][0].get("message", {}).get("content", "")
        elif "message" in data:
            raw_text = data["message"].get("content", "")
        elif "output" in data:
            raw_text = str(data["output"])
        else:
            if response_model is not None:
                return response_model.model_validate(data)
            return data
    if raw_text:
        return parser(raw_text, response_model)
    return None


class LLMClient:
    """Client for cloud OpenAI-compatible/QuickML and local Ollama with validation and fallbacks."""

    def __init__(self):
        self.base_url = settings.OLLAMA_BASE_URL.rstrip("/")
        self.model = settings.LLM_MODEL
        self.timeout = settings.LLM_TIMEOUT_SECONDS
        self.temperature = settings.LLM_TEMPERATURE
        self.num_ctx = settings.LLM_NUM_CTX
        self.circuit_breaker = CircuitBreaker(
            failure_threshold=int(getattr(settings, "LLM_CB_FAILURE_THRESHOLD", 5)),
            window_seconds=int(getattr(settings, "LLM_CB_WINDOW_SECONDS", 60)),
            cooldown_seconds=int(getattr(settings, "LLM_CB_COOLDOWN_SECONDS", 60)),
        )
        self._sync_sem_limit = 0
        self._sync_sem: Optional[threading.BoundedSemaphore] = None
        self._async_sems: Dict[int, Tuple[int, asyncio.Semaphore]] = {}

    def _get_sync_semaphore(self) -> threading.BoundedSemaphore:
        limit = max(1, int(getattr(settings, "LLM_MAX_CONCURRENCY", 8)))
        if self._sync_sem is None or self._sync_sem_limit != limit:
            self._sync_sem_limit = limit
            self._sync_sem = threading.BoundedSemaphore(limit)
        return self._sync_sem

    def _get_async_semaphore(self) -> asyncio.Semaphore:
        limit = max(1, int(getattr(settings, "LLM_MAX_CONCURRENCY", 8)))
        loop_id = id(asyncio.get_running_loop())
        cached = self._async_sems.get(loop_id)
        if cached is None or cached[0] != limit:
            sem = asyncio.Semaphore(limit)
            self._async_sems[loop_id] = (limit, sem)
            return sem
        return cached[1]

    def _extract_content_json(self, raw_content: str, response_model: Optional[Type[T]]) -> Any:
        content = raw_content.strip()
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
            "options": {"temperature": temperature, "num_ctx": num_ctx},
        }
        if "qwen3" in model_name.lower():
            payload["think"] = False
        return payload

    def _discover_local_ollama_model(self) -> Optional[str]:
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
                return _extract_cloud_text(data, response_model, self._extract_content_json)
        except Exception as exc:
            print(f"QuickML SDK invocation skipped/error: {provider_error(exc)}")
        return None

    @classmethod
    def _resolve_cloud_llm_config(cls) -> tuple[str, str, str]:
        # Never pair an incomplete primary configuration with another provider's key.
        endpoint = settings.LLM_ENDPOINT.strip()
        api_key = settings.LLM_API_KEY.strip()
        model = settings.LLM_MODEL.strip()
        if not (endpoint and api_key):
            endpoint = settings.QUICKML_ENDPOINT.strip()
            api_key = settings.QUICKML_API_KEY.strip()
            model = settings.QUICKML_MODEL.strip() or model
        if endpoint.rstrip("/").endswith("/v1"):
            endpoint = endpoint.rstrip("/") + "/chat/completions"
        return endpoint, api_key, model

    def _is_cloud_configured(self) -> bool:
        endpoint, api_key, _model = self._resolve_cloud_llm_config()
        sdk_key = (getattr(settings, "QUICKML_ENDPOINT_KEY", "") or "").strip()
        return bool(sdk_key or (endpoint and api_key))

    def _cloud_payload(self, model_name: str, system_prompt: str, user_prompt: str) -> dict:
        return {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system_prompt + "\nOUTPUT ONLY VALID RAW JSON. NO MARKDOWN, NO COMMENTARY."},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
            "temperature": self.temperature,
        }

    async def _try_quickml_async(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: Optional[Type[T]] = None,
    ) -> Optional[Any]:
        """Async cloud LLM call with semaphore, circuit breaker, Retry-After & jitter backoff."""
        from backend.app.services.health_telemetry import health_telemetry

        endpoint, api_key, model_name = self._resolve_cloud_llm_config()
        if not endpoint or not api_key:
            return await asyncio.to_thread(self._try_quickml_sdk, system_prompt, user_prompt, response_model)

        if not self.circuit_breaker.allow_request():
            health_telemetry.set_circuit_breaker_state(self.circuit_breaker.state)
            return None

        headers = {
            "Authorization": self._quickml_auth_header(api_key),
            "Content-Type": "application/json",
            "X-Catalyst-Client": "PLUTO-vProctor",
        }
        payload = self._cloud_payload(model_name, system_prompt, user_prompt)
        max_attempts = max(1, int(getattr(settings, "LLM_CLOUD_MAX_ATTEMPTS", 3)))
        sem = self._get_async_semaphore()

        async with sem:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                for attempt in range(max_attempts):
                    try:
                        resp = await client.post(endpoint, json=payload, headers=headers)
                        if resp.status_code == 200:
                            parsed = _extract_cloud_text(resp.json(), response_model, self._extract_content_json)
                            if parsed is not None:
                                self.circuit_breaker.record_success()
                                health_telemetry.set_circuit_breaker_state(self.circuit_breaker.state)
                                return parsed
                            break
                        if resp.status_code in (429, 500, 502, 503, 504) and attempt + 1 < max_attempts:
                            base = 0.5 * (2 ** attempt) + random.uniform(0.0, 0.25)
                            delay = _parse_retry_after_seconds(resp.headers, base)
                            await asyncio.sleep(delay)
                            continue
                        break
                    except (httpx.RequestError, json.JSONDecodeError, ValidationError) as exc:
                        if attempt + 1 < max_attempts:
                            delay = 0.5 * (2 ** attempt) + random.uniform(0.0, 0.25)
                            await asyncio.sleep(delay)
                            continue
                        print(f"Cloud LLM async error after {attempt + 1} attempt(s): {provider_error(exc)}")
                        break

        self.circuit_breaker.record_failure()
        health_telemetry.set_circuit_breaker_state(self.circuit_breaker.state)
        return None

    async def _secondary_async(self, system_prompt, user_prompt, response_model):
        if not (settings.LLM_ENDPOINT.strip() and settings.LLM_API_KEY.strip()):
            return None
        endpoint = settings.QUICKML_ENDPOINT.strip().rstrip("/")
        key = settings.QUICKML_API_KEY.strip()
        primary = settings.LLM_ENDPOINT.strip().rstrip("/").removesuffix("/chat/completions")
        if not endpoint or not key or endpoint.removesuffix("/chat/completions") == primary:
            if settings.QUICKML_ENDPOINT_KEY:
                return await asyncio.to_thread(self._try_quickml_sdk, system_prompt, user_prompt, response_model)
            return None
        if endpoint.endswith("/v1"):
            endpoint += "/chat/completions"
        payload = self._cloud_payload(settings.QUICKML_MODEL or settings.LLM_MODEL, system_prompt, user_prompt)
        try:
            async with self._get_async_semaphore():
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    response = await client.post(endpoint, json=payload, headers={
                        "Authorization": self._quickml_auth_header(key),
                        "Content-Type": "application/json",
                        "X-Catalyst-Client": "PLUTO-vProctor",
                    })
                    if response.status_code == 200:
                        return _extract_cloud_text(response.json(), response_model, self._extract_content_json)
        except Exception as exc:
            print(f"Secondary QuickML async fallback skipped: {provider_error(exc)}")
        return None

    def _try_quickml_sync(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: Optional[Type[T]] = None,
    ) -> Optional[Any]:
        """Sync cloud LLM call with semaphore, circuit breaker, Retry-After & jitter backoff."""
        from backend.app.services.health_telemetry import health_telemetry

        sdk_res = self._try_quickml_sdk(system_prompt, user_prompt, response_model)
        if sdk_res is not None:
            self.circuit_breaker.record_success()
            health_telemetry.set_circuit_breaker_state(self.circuit_breaker.state)
            return sdk_res

        endpoint, api_key, model_name = self._resolve_cloud_llm_config()
        if not endpoint or not api_key:
            return None

        if not self.circuit_breaker.allow_request():
            health_telemetry.set_circuit_breaker_state(self.circuit_breaker.state)
            return None

        headers = {
            "Authorization": self._quickml_auth_header(api_key),
            "Content-Type": "application/json",
            "X-Catalyst-Client": "PLUTO-vProctor",
        }
        payload = self._cloud_payload(model_name, system_prompt, user_prompt)
        max_attempts = max(1, int(getattr(settings, "LLM_CLOUD_MAX_ATTEMPTS", 3)))
        sem = self._get_sync_semaphore()

        with sem:
            with httpx.Client(timeout=self.timeout) as client:
                for attempt in range(max_attempts):
                    try:
                        resp = client.post(endpoint, json=payload, headers=headers)
                        if resp.status_code == 200:
                            parsed = _extract_cloud_text(resp.json(), response_model, self._extract_content_json)
                            if parsed is not None:
                                self.circuit_breaker.record_success()
                                health_telemetry.set_circuit_breaker_state(self.circuit_breaker.state)
                                return parsed
                            break
                        if resp.status_code in (429, 500, 502, 503, 504) and attempt + 1 < max_attempts:
                            base = 0.5 * (2 ** attempt) + random.uniform(0.0, 0.25)
                            delay = _parse_retry_after_seconds(resp.headers, base)
                            time.sleep(delay)
                            continue
                        break
                    except Exception as exc:
                        if attempt + 1 < max_attempts:
                            time.sleep(0.5 * (2 ** attempt) + random.uniform(0.0, 0.25))
                            continue
                        print(f"Cloud LLM sync error after {attempt + 1} attempt(s): {provider_error(exc)}")
                        break

        self.circuit_breaker.record_failure()
        health_telemetry.set_circuit_breaker_state(self.circuit_breaker.state)
        return None

    async def generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: Optional[Type[T]] = None,
        fallback_factory: Optional[callable] = None,
        db: Optional[Any] = None,
        session_id: Optional[str] = None,
        est_output_tokens: int = 350,
        defer_on_rate_limit: bool = False,
    ) -> Optional[Any]:
        """Generate structured JSON (cloud bypasses Ollama on failure; local uses _GPU_LOCK)."""
        from backend.app.services.health_telemetry import health_telemetry
        from backend.app.services.llm_budget import (
            LLMQuotaTransientError,
            check_llm_quota_available,
            compute_quota_retry_delay_seconds,
            estimate_tokens,
            increment_shared_metric,
            parse_llm_provider_order,
            record_llm_usage,
        )

        cloud_mode = self._is_cloud_configured()
        if cloud_mode:
            est_in = estimate_tokens(system_prompt) + estimate_tokens(user_prompt)
            order = parse_llm_provider_order()
            endpoint, _key, model_name = self._resolve_cloud_llm_config()
            primary_name = "quickml" if ("quickml" in endpoint.lower() or "zoho" in endpoint.lower()) else "groq"
            if primary_name not in order:
                order = [primary_name] + order
            # If a separate secondary QuickML endpoint+key is configured, allow failover even when
            # LLM_PROVIDER_ORDER only names the primary provider.
            has_separate_quickml = bool(
                settings.QUICKML_ENDPOINT.strip()
                and settings.QUICKML_API_KEY.strip()
                and settings.QUICKML_ENDPOINT.strip().rstrip("/").removesuffix("/chat/completions")
                != endpoint.rstrip("/").removesuffix("/chat/completions")
            )
            if has_separate_quickml and "quickml" not in order:
                order.append("quickml")

            for prov_name in order:
                if prov_name == primary_name:
                    allowed, reason = check_llm_quota_available(db, primary_name, est_in, est_output_tokens)
                    if not allowed:
                        if defer_on_rate_limit and reason in ("rpm_limit", "tpm_limit"):
                            delay_sec = compute_quota_retry_delay_seconds(
                                db,
                                provider=primary_name,
                                est_tokens=est_in + est_output_tokens,
                            )
                            if db is not None:
                                record_llm_usage(
                                    db,
                                    provider=primary_name,
                                    model=model_name,
                                    input_tokens=0,
                                    output_tokens=0,
                                    request_count=0,
                                    status="quota_deferred",
                                    session_id=session_id,
                                )
                                increment_shared_metric(db, "llm_quota_deferred_total")
                            raise LLMQuotaTransientError(
                                f"{primary_name} per-minute quota reached ({reason}); retry in {delay_sec}s",
                                reason=reason,
                                retry_after_seconds=delay_sec,
                                provider=primary_name,
                            )
                        if db is not None:
                            record_llm_usage(
                                db,
                                provider=primary_name,
                                model=model_name,
                                input_tokens=0,
                                output_tokens=0,
                                request_count=0,
                                status="quota_blocked",
                                session_id=session_id,
                            )
                            increment_shared_metric(db, "llm_quota_blocked_total")
                        continue
                    primary_res = await self._try_quickml_async(system_prompt, user_prompt, response_model)
                    if primary_res is not None:
                        health_telemetry.record_llm_call(used_fallback=False)
                        if db is not None:
                            out_est = estimate_tokens(primary_res.model_dump_json() if hasattr(primary_res, "model_dump_json") else str(primary_res))
                            record_llm_usage(
                                db,
                                provider=primary_name,
                                model=model_name,
                                input_tokens=est_in,
                                output_tokens=out_est,
                                status="ok",
                                session_id=session_id,
                            )
                        return primary_res
                elif prov_name == "quickml":
                    secondary = await self._secondary_async(system_prompt, user_prompt, response_model)
                    if secondary is not None:
                        health_telemetry.record_llm_call(used_fallback=True)
                        if db is not None:
                            out_est = estimate_tokens(secondary.model_dump_json() if hasattr(secondary, "model_dump_json") else str(secondary))
                            record_llm_usage(
                                db,
                                provider="quickml",
                                model=getattr(settings, "QUICKML_MODEL", "") or model_name,
                                input_tokens=est_in,
                                output_tokens=out_est,
                                status="ok",
                                session_id=session_id,
                            )
                        return secondary

            health_telemetry.record_llm_call(used_fallback=True)
            if db is not None:
                record_llm_usage(
                    db,
                    provider=primary_name,
                    model=model_name,
                    input_tokens=0,
                    output_tokens=0,
                    request_count=0,
                    status="fallback",
                    session_id=session_id,
                )
            return fallback_factory() if fallback_factory is not None else None

        # Layer 2: Local Ollama (local workstation only, protected by _GPU_LOCK)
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
                    print(f"LLM generation failed after retry: {provider_error(e)}")

        # Layer 3: Deterministic algorithmic fallback
        health_telemetry.record_llm_call(used_fallback=True)
        return fallback_factory() if fallback_factory is not None else None

    def generate_json_sync(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: Optional[Type[T]] = None,
        fallback_factory: Optional[callable] = None,
    ) -> Optional[Any]:
        """Synchronous wrapper (cloud bypasses Ollama on failure; local uses _THREAD_GPU_LOCK)."""
        from backend.app.services.health_telemetry import health_telemetry

        cloud_mode = self._is_cloud_configured()
        if cloud_mode:
            quickml_result = self._try_quickml_sync(system_prompt, user_prompt, response_model)
            if quickml_result is not None:
                health_telemetry.record_llm_call(used_fallback=False)
                return quickml_result
            health_telemetry.record_llm_call(used_fallback=True)
            return fallback_factory() if fallback_factory is not None else None

        # Layer 2: Local Ollama (protected by _THREAD_GPU_LOCK)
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
                    print(f"Sync LLM call failed: {provider_error(e)}")

        # Layer 3: Deterministic fallback
        health_telemetry.record_llm_call(used_fallback=True)
        return fallback_factory() if fallback_factory is not None else None


llm_client = LLMClient()
