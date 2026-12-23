"""Configurable OpenAI-compatible provider adapter for V1.3.0 research assistance.

The adapter deliberately fails closed when credentials or a valid endpoint are
not configured. Secrets are read only from environment variables and are never
returned in status payloads or exception messages.
"""
from __future__ import annotations

import json
import os
import socket
import time
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen


class AIResearchProviderError(RuntimeError):
    """Safe, user-displayable provider configuration or request failure."""


_BIDI_CONTROLS = frozenset({
    "\u202a", "\u202b", "\u202d", "\u202e", "\u202c",
    "\u2066", "\u2067", "\u2068", "\u2069",
})


def _contains_unsafe_prompt_control(value: str) -> bool:
    return any(
        unicodedata.category(char) == "Cc" or char in _BIDI_CONTROLS
        for char in value
    )


class _RejectRedirects(HTTPRedirectHandler):
    """Do not forward provider credentials to a redirected origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _provider_config(environ=None) -> dict:
    env = os.environ if environ is None else environ
    base_url = str(env.get("AI_RESEARCH_API_BASE_URL", "")).strip().rstrip("/")
    api_key = str(env.get("AI_RESEARCH_API_KEY", "")).strip()
    model = str(env.get("AI_RESEARCH_MODEL", "")).strip()
    if not base_url or not api_key or not model:
        raise AIResearchProviderError("AI 研究服务尚未配置，请联系管理员完成提供方设置")
    try:
        parsed = urlsplit(base_url)
        hostname = parsed.hostname
        parsed_port = parsed.port
    except ValueError as exc:
        raise AIResearchProviderError("AI 提供方地址格式无效") from exc
    local_http = parsed.scheme == "http" and hostname in {"localhost", "127.0.0.1", "::1"}
    if (not hostname or (parsed_port is not None and not 1 <= parsed_port <= 65535)
            or (parsed.scheme != "https" and not local_http) or not parsed.netloc):
        raise AIResearchProviderError("AI 提供方地址必须使用 HTTPS（本机回环地址可使用 HTTP）")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise AIResearchProviderError("AI 提供方地址格式无效")
    if len(model) > 160 or len(api_key) > 4096:
        raise AIResearchProviderError("AI 提供方配置超出允许长度")
    # These values are copied into an HTTP header and JSON payload. Reject
    # control characters up front rather than relying on urllib's later errors.
    if any(unicodedata.category(char) == "Cc" for char in api_key + model):
        raise AIResearchProviderError("AI 提供方凭据或模型名称包含非法控制字符")
    try:
        (api_key + model).encode("utf-8")
    except UnicodeEncodeError as exc:
        raise AIResearchProviderError("AI 提供方凭据或模型名称包含无效 Unicode 字符") from exc
    try:
        timeout = int(env.get("AI_RESEARCH_TIMEOUT_SECONDS", "30"))
    except (TypeError, ValueError) as exc:
        raise AIResearchProviderError("AI 请求超时配置无效") from exc
    if not 3 <= timeout <= 60:
        raise AIResearchProviderError("AI 请求超时必须在 3 至 60 秒之间")
    return {"base_url": base_url, "api_key": api_key, "model": model, "timeout": timeout}


def provider_status(environ=None) -> dict:
    """Return non-secret configuration state for an authenticated settings UI."""
    try:
        config = _provider_config(environ)
    except AIResearchProviderError:
        return {"configured": False, "provider": "openai-compatible", "model": None}
    return {
        "configured": True,
        "provider": "openai-compatible",
        "model": config["model"],
    }


def generate_chat_completion(messages, *, temperature=0.2, max_tokens=2000,
                             environ=None, opener=None) -> dict:
    """Call an OpenAI-compatible Chat Completions endpoint with bounded input."""
    config = _provider_config(environ)
    if not isinstance(messages, list) or not 1 <= len(messages) <= 20:
        raise AIResearchProviderError("研究上下文消息数量无效")
    normalized = []
    total_chars = 0
    for item in messages:
        if not isinstance(item, dict) or set(item) - {"role", "content"}:
            raise AIResearchProviderError("研究上下文消息格式无效")
        role, content = item.get("role"), item.get("content")
        if (not isinstance(role, str) or role not in {"system", "user", "assistant"}
                or not isinstance(content, str)):
            raise AIResearchProviderError("研究上下文消息格式无效")
        content = content.strip()
        if not content or len(content) > 12000:
            raise AIResearchProviderError("研究上下文消息长度无效")
        if _contains_unsafe_prompt_control(content):
            raise AIResearchProviderError("研究上下文包含非法文本控制字符")
        try:
            content.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise AIResearchProviderError("研究上下文包含无效 Unicode 字符") from exc
        total_chars += len(content)
        normalized.append({"role": role, "content": content})
    if total_chars > 40000:
        raise AIResearchProviderError("研究上下文总长度超过限制")
    if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or not 0 <= temperature <= 1:
        raise AIResearchProviderError("AI temperature 必须在 0 至 1 之间")
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or not 128 <= max_tokens <= 4000:
        raise AIResearchProviderError("AI 输出 token 上限必须在 128 至 4000 之间")

    endpoint = config["base_url"] + "/chat/completions"
    payload = json.dumps({
        "model": config["model"],
        "messages": normalized,
        "temperature": float(temperature),
        "max_tokens": max_tokens,
    }, ensure_ascii=False).encode("utf-8")
    request = Request(
        endpoint,
        data=payload,
        headers={
            "Authorization": "Bearer " + config["api_key"],
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    send = opener or build_opener(_RejectRedirects()).open
    raw = None
    retryable_http = {408, 425, 429, 500, 502, 503, 504}
    for attempt in range(2):
        try:
            with send(request, timeout=config["timeout"]) as response:
                raw = response.read(2_000_001)
            break
        except HTTPError as exc:
            # Never forward provider bodies or headers; they may contain secrets.
            if exc.code in retryable_http and attempt == 0:
                time.sleep(0.25)
                continue
            raise AIResearchProviderError(f"AI 提供方请求失败（HTTP {exc.code}）") from None
        except (URLError, TimeoutError, socket.timeout, OSError):
            if attempt == 0:
                time.sleep(0.25)
                continue
            raise AIResearchProviderError("AI 提供方暂时不可用，请稍后重试") from None
    if raw is None:
        raise AIResearchProviderError("AI 提供方暂时不可用，请稍后重试")
    if len(raw) > 2_000_000:
        raise AIResearchProviderError("AI 提供方响应超过大小限制")
    def reject_duplicate_keys(pairs):
        parsed = {}
        for key, value in pairs:
            if key in parsed:
                raise ValueError("duplicate JSON key")
            parsed[key] = value
        return parsed

    def reject_nonfinite_constant(value):
        raise ValueError("non-standard JSON numeric constant")

    try:
        result = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=reject_duplicate_keys,
            parse_constant=reject_nonfinite_constant,
        )
        choices = result["choices"]
        if not isinstance(choices, list) or len(choices) != 1:
            raise ValueError("ambiguous completion choices")
        choice = choices[0]
        if not isinstance(choice, dict) or not isinstance(choice.get("message"), dict):
            raise ValueError("invalid completion choice")
        content = choice["message"]["content"]
    except (UnicodeDecodeError, ValueError, TypeError, KeyError, IndexError, RecursionError):
        raise AIResearchProviderError("AI 提供方返回了无效响应") from None
    if not isinstance(content, str) or not content.strip():
        raise AIResearchProviderError("AI 提供方未返回有效研究内容")
    content = content.strip()
    if _contains_unsafe_prompt_control(content):
        raise AIResearchProviderError("AI 提供方返回了非法文本控制字符")
    if len(content) > 40000:
        raise AIResearchProviderError("AI 提供方研究内容超过长度限制")
    try:
        content.encode("utf-8")
    except UnicodeEncodeError:
        raise AIResearchProviderError("AI 提供方返回了无效响应") from None
    usage = result.get("usage") if isinstance(result, dict) else None
    safe_usage = {}
    if isinstance(usage, dict):
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            value = usage.get(key)
            if (isinstance(value, int) and not isinstance(value, bool)
                    and 0 <= value <= 2**63 - 1):
                safe_usage[key] = value
    return {"content": content, "model": config["model"], "usage": safe_usage}
