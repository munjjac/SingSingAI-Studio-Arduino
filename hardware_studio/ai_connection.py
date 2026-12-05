"""Machine-local AI settings and an explicit, non-fallback API transport.

The settings directory is deliberately outside the project archive allowlist.
Windows protects credentials with DPAPI for the current signed-in user. Other
platforms keep credentials in memory only rather than writing plaintext keys.
"""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import secrets
import threading
import time
from urllib.parse import urlsplit

import httpx

from .model import ModelManager, extract_code


DEFAULTS = {"mode": "local", "provider": "compatible", "base_url": "https://api.openai.com/v1",
            "api_model": "", "json_mode": True, "token_parameter": "max_tokens"}
OFFICIAL_URLS = {"openai": "https://api.openai.com/v1", "deepseek": "https://api.deepseek.com"}


def reported_token_total(metrics):
    values = [item.get("completion_tokens", 0) for item in metrics]
    return sum(values) if all(isinstance(value, (int, float)) for value in values) else None


def normalize_url(value):
    if not isinstance(value, str) or len(value) > 2048 or any(ord(c) < 33 for c in value):
        raise ValueError("API 서버 주소를 확인하세요.")
    value = value.rstrip("/")
    parts = urlsplit(value)
    if not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("API 주소에는 사용자 정보·쿼리·앵커를 넣을 수 없습니다.")
    try:
        parts.port
    except ValueError as exc:
        raise ValueError("API 포트 번호를 확인하세요.") from exc
    try:
        loopback = parts.hostname.lower() == "localhost" or ipaddress.ip_address(parts.hostname).is_loopback
    except ValueError:
        loopback = parts.hostname.lower() == "localhost"
    if parts.scheme != "https" and not (parts.scheme == "http" and loopback):
        raise ValueError("API는 HTTPS 주소를 사용하세요. 이 PC의 서버만 HTTP를 지원합니다.")
    if parts.path.endswith(("/chat/completions", "/responses")):
        raise ValueError("요청 경로를 제외한 기본 주소를 입력하세요. 예: https://api.example.com/v1")
    return value


def _dpapi(data, *, decrypt=False):
    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]
    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    function = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    function.restype = wintypes.BOOL
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise ValueError("Windows에서 API 키를 보호하거나 읽지 못했습니다. 키를 다시 입력하세요.")
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel.LocalFree(ctypes.cast(target.data, ctypes.c_void_p))


class ConnectionStore:
    def __init__(self, directory):
        self.path = Path(directory) / "connection.json"
        self.lock = threading.RLock()
        self.session_keys = {}

    def read(self):
        with self.lock:
            data = {**DEFAULTS}
            if self.path.exists():
                data.update(json.loads(self.path.read_text(encoding="utf-8")))
            return data

    def key(self, data=None):
        data = data or self.read()
        if data.get("key_dpapi") and os.name == "nt":
            return _dpapi(base64.b64decode(data["key_dpapi"]), decrypt=True).decode("utf-8")
        return self.session_keys.get((data["provider"], data["base_url"]), "")

    @staticmethod
    def _profile(data, provider):
        fields = ("base_url", "api_model", "token_parameter", "json_mode", "key_dpapi")
        previous = data if provider == data["provider"] else data.get("profiles", {}).get(provider, {})
        profile = {**DEFAULTS, "provider": provider, "mode": data["mode"],
                   "base_url": OFFICIAL_URLS.get(provider, DEFAULTS["base_url"]),
                   **{k: previous[k] for k in fields if k in previous}}
        if provider in OFFICIAL_URLS:
            profile["token_parameter"] = "max_completion_tokens" if provider == "openai" else "max_tokens"
        return profile

    def public(self):
        data = self.read()
        profiles = {}
        for provider in (*OFFICIAL_URLS, "compatible"):
            profile = self._profile(data, provider)
            profiles[provider] = {**{name: profile[name] for name in DEFAULTS},
                                  "key_saved": bool(profile.get("key_dpapi") or self.session_keys.get((provider, profile["base_url"])))}
        active = profiles[data["provider"]]
        return {**active, "profiles": profiles,
                "key_storage": "windows_dpapi" if os.name == "nt" else "session_only",
                "configured": bool(active["api_model"] and (active["key_saved"] or data["provider"] == "compatible"))}

    def draft(self, body, *, require_model=True):
        if not isinstance(body, dict):
            raise ValueError("AI 연결 설정이 올바르지 않습니다.")
        current = self.read()
        provider = body.get("provider", current["provider"])
        if provider not in ("openai", "deepseek", "compatible"):
            raise ValueError("지원하는 API 서비스를 선택하세요.")
        profile = self._profile(current, provider)
        result = {**profile, **{k: v for k, v in body.items() if k in DEFAULTS}}
        if result["mode"] not in ("local", "api"):
            raise ValueError("로컬 모델 또는 지원하는 API 연결 방식을 선택하세요.")
        result["base_url"] = normalize_url(result["base_url"])
        if provider in OFFICIAL_URLS:
            if result["base_url"] != OFFICIAL_URLS[provider]:
                raise ValueError("이 서비스의 공식 API 주소를 사용하세요. 다른 주소는 호환 API에서 설정할 수 있습니다.")
            result["token_parameter"] = profile["token_parameter"]
        model = result["api_model"]
        if not isinstance(model, str) or len(model) > 160 or any(ord(c) < 32 for c in model):
            raise ValueError("API 모델 ID를 160자 이내로 입력하세요.")
        result["api_model"] = model.strip()
        if require_model and result["mode"] == "api" and not result["api_model"]:
            raise ValueError("사용할 API 모델 ID를 입력하세요.")
        if type(result["json_mode"]) is not bool or result["token_parameter"] not in ("max_tokens", "max_completion_tokens"):
            raise ValueError("API 고급 설정이 올바르지 않습니다.")
        key = body.get("api_key")
        if key is not None and (not isinstance(key, str) or len(key) > 4096 or any(not 33 <= ord(c) <= 126 for c in key)):
            raise ValueError("API 키에 공백이나 제어 문자를 넣을 수 없습니다.")
        # A changed destination must never inherit a credential for another server.
        same_destination = profile["base_url"].rstrip("/") == result["base_url"]
        if body.get("clear_key") or not same_destination:
            result.pop("key_dpapi", None)
            effective_key = ""
        else:
            effective_key = self.key(profile)
        if key:
            effective_key = key
        result["api_key"] = effective_key
        return result

    def save(self, body):
        with self.lock:
            current = self.read()
            result = self.draft(body)
            key = result.pop("api_key")
            result.pop("key_dpapi", None)
            profiles = dict(current.get("profiles", {}))
            if current["provider"] != result["provider"]:
                profiles[current["provider"]] = self._profile(current, current["provider"])
            profiles.pop(result["provider"], None)
            result["profiles"] = profiles
            if key and os.name == "nt":
                result["key_dpapi"] = base64.b64encode(_dpapi(key.encode("utf-8"))).decode("ascii")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(".connection-" + secrets.token_hex(8) + ".tmp")
            try:
                temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
                temporary.replace(self.path)
            finally:
                temporary.unlink(missing_ok=True)
            if os.name != "nt":
                self.session_keys.pop((result["provider"], self._profile(current, result["provider"])["base_url"]), None)
                self.session_keys[(result["provider"], result["base_url"])] = key
            return self.public()


class APIModel:
    supports_intent_translation = True

    def __init__(self, settings):
        self.settings = dict(settings)
        self.loaded_model = settings["api_model"]

    @staticmethod
    def token_count(text):
        # Provider-independent estimate; never present it as measured billing usage.
        return math.ceil(len(text.encode("utf-8")) / 3)

    def _client(self):
        headers = {"Content-Type": "application/json"}
        if self.settings["provider"] in OFFICIAL_URLS and not self.settings.get("api_key"):
            raise ValueError("선택한 서비스의 API 키를 입력하세요.")
        if self.settings.get("api_key"):
            headers["Authorization"] = "Bearer " + self.settings["api_key"]
        return httpx.Client(headers=headers, timeout=httpx.Timeout(240, connect=15), follow_redirects=False, trust_env=False)

    @staticmethod
    def _check(response):
        if response.status_code == 200:
            return
        descriptions = {401: "API 키를 확인하세요.", 402: "API 계정의 사용 가능 잔액을 확인하세요.", 403: "API 키와 모델의 접근 권한을 확인하세요.",
                        404: "서버 주소와 모델 ID를 확인하세요.", 429: "사용 한도 또는 요청 제한을 확인하세요."}
        # Provider response bodies can echo submitted keys or source code.
        raise ValueError(f"API 요청 실패 (HTTP {response.status_code}). " + descriptions.get(response.status_code, "API 서비스 상태와 고급 설정을 확인하세요."))

    def list_models(self):
        try:
            with self._client() as client:
                response = client.get(self.settings["base_url"] + "/models", timeout=20)
                self._check(response)
                try:
                    document = response.json()
                except ValueError as exc:
                    raise ValueError("API가 올바른 모델 목록을 반환하지 않았습니다.") from exc
        except httpx.HTTPError as exc:
            raise ValueError("모델 목록을 불러오지 못했습니다. 네트워크와 API 주소를 확인하세요.") from exc
        if not isinstance(document, dict) or not isinstance(document.get("data"), list):
            raise ValueError("API 모델 목록의 형식을 확인할 수 없습니다.")
        models = set()
        for row in document["data"]:
            model = row.get("id") if isinstance(row, dict) else None
            if not isinstance(model, str) or not 0 < len(model) <= 160 or not model.isprintable() or model.strip() != model:
                continue
            if self.settings["provider"] == "openai":
                family = model.removeprefix("ft:").split(":")[0].lower()
                if not re.match(r"^(?:gpt-\d|chatgpt-|o\d|codex-)", family):
                    continue
                if re.search(r"audio|image|tts|transcrib|realtime|instruct|deep-research|search-preview|search-api", family):
                    continue
            modalities = row.get("output_modalities")
            if isinstance(modalities, list) and "text" not in modalities:
                continue
            models.add(model)
        return {"models": sorted(models)}

    def stream(self, messages, max_tokens=1024, seed=42, *, json_mode=False):
        provider = self.settings["provider"]
        family = self.loaded_model.removeprefix("ft:").split(":")[0]
        responses_api = provider == "openai" and not family.startswith(("gpt-3.5", "gpt-4", "chatgpt-4"))
        if responses_api:
            path = "/responses"
            # Output budgets on reasoning models include their internal reasoning.
            payload = {"model": self.loaded_model, "input": messages, "stream": True, "store": False,
                       "max_output_tokens": max_tokens + 2048}
            if json_mode and self.settings["json_mode"]:
                payload["text"] = {"format": {"type": "json_object"}}
        else:
            path = "/chat/completions"
            payload = {"model": self.loaded_model, "messages": messages, "stream": True,
                       self.settings["token_parameter"]: max_tokens + (2048 if provider == "deepseek" else 0)}
            if json_mode and self.settings["json_mode"]:
                payload["response_format"] = {"type": "json_object"}
        text = ""
        finish = None
        usage = {}
        first = None
        saw_done = False
        started = time.perf_counter()
        try:
            with self._client() as client:
                with client.stream("POST", self.settings["base_url"] + path, json=payload) as response:
                    self._check(response)
                    for line in response.iter_lines():
                        if time.perf_counter() - started > 300:
                            raise ValueError("API 응답 제한시간을 초과했습니다. 기존 코드는 유지됩니다.")
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            saw_done = True
                            break
                        try:
                            chunk = json.loads(data)
                        except ValueError as exc:
                            raise ValueError("API가 올바른 스트리밍 응답을 보내지 않았습니다.") from exc
                        if not isinstance(chunk, dict) or chunk.get("error") or chunk.get("type") in ("error", "response.failed"):
                            raise ValueError("API 스트림에서 오류가 발생했습니다. 서비스와 사용 한도를 확인하세요.")
                        if responses_api:
                            event = chunk.get("type")
                            if event in ("response.completed", "response.incomplete"):
                                result = chunk.get("response") or {}
                                usage = result.get("usage") or {}
                                finish = "stop" if event == "response.completed" else (
                                    "length" if (result.get("incomplete_details") or {}).get("reason") == "max_output_tokens" else "refused")
                                saw_done = True
                                break
                            tokens = [chunk.get("delta")] if event == "response.output_text.delta" else []
                        else:
                            usage = chunk.get("usage") or usage
                            choices = chunk.get("choices", [])
                            if choices:
                                finish = choices[0].get("finish_reason") or finish
                            tokens = [choice.get("delta", {}).get("content") for choice in choices]
                        for token in tokens:
                            if isinstance(token, str) and token:
                                first = first if first is not None else time.perf_counter() - started
                                text += token
                                if len(text.encode("utf-8")) > 1_000_000:
                                    raise ValueError("API 출력이 허용 크기를 넘었습니다.")
                                yield {"type": "token", "text": token}
        except httpx.HTTPError as exc:
            raise ValueError("API 서버에 연결하지 못했습니다. 주소·네트워크·인증서를 확인하세요.") from exc
        if not saw_done or finish not in ("stop", "length") or not text.strip():
            raise ValueError("API의 정상적인 텍스트 응답을 받지 못했습니다. 기존 코드는 유지됩니다.")
        elapsed = time.perf_counter() - started
        tokens = usage.get("output_tokens" if responses_api else "completion_tokens")
        metrics = {"model": self.loaded_model, "provider": "api", "ttft_seconds": first,
                   "total_seconds": elapsed, "completion_tokens": tokens, "prompt_tokens": usage.get("input_tokens" if responses_api else "prompt_tokens"),
                   "tokens_per_second": tokens / max(elapsed - (first or 0), .001) if isinstance(tokens, int) else None,
                   "tokens_per_second_source": "provider_usage" if isinstance(tokens, int) else "not_reported",
                   "gpu_peak_total_mib": None, "finish_reason": finish, "max_output_tokens":
                       payload.get("max_output_tokens", payload.get(self.settings["token_parameter"]))}
        yield {"type": "complete", "code": extract_code(text), "raw_text": text, "metrics": metrics,
               "truncated": finish == "length"}

    def test(self):
        # Same streaming transport as generation; no user project is transmitted.
        result = None
        for event in self.stream([{"role": "user", "content": "Reply with OK only."}], max_tokens=128):
            if event["type"] == "complete":
                result = event
        if result is None or result.get("truncated"):
            raise ValueError("API가 연결 검사 응답을 완료하지 못했습니다.")
        return {"success": True, "mode": "api", "model": self.loaded_model,
                "message": "API 스트리밍 응답을 확인했습니다. 설정 저장 후 코드 생성에 사용합니다."}


class RoutingModelManager(ModelManager):
    def __init__(self, root, settings, **kwargs):
        super().__init__(root, **kwargs)
        self.settings = settings
        self.remote = None

    def ensure(self, model_id):
        if model_id.startswith("api:"):
            config = self.settings.draft({})
            if config["mode"] != "api" or model_id != "api:" + config["api_model"]:
                raise ValueError("AI 연결 설정이 변경되었습니다. 다시 요청하세요.")
            self.remote = APIModel(config)
            return 0.0
        self.remote = None
        return super().ensure(model_id)

    def stream(self, *args, **kwargs):
        if self.remote is not None:
            yield from self.remote.stream(*args, **kwargs)
        else:
            yield from super().stream(*args, **kwargs)

    def token_count(self, text):
        return self.remote.token_count(text) if self.remote is not None else super().token_count(text)

    def status(self):
        config = self.settings.public()
        if config["mode"] == "api":
            return {"ready": False, "loaded_model": config["api_model"], "name": config["api_model"],
                    "provider": "api", "context_tokens": 4096, "last_error": None}
        return {**super().status(), "provider": "local"}
