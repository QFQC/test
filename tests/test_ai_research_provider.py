import json
from io import BytesIO

import pytest
from urllib.request import Request

from ashare.ai_research_provider import (
    _RejectRedirects,
    AIResearchProviderError,
    generate_chat_completion,
    provider_status,
)


CONFIG = {
    "AI_RESEARCH_API_BASE_URL": "https://ai.example.test/v1",
    "AI_RESEARCH_API_KEY": "test-secret",
    "AI_RESEARCH_MODEL": "research-model",
    "AI_RESEARCH_TIMEOUT_SECONDS": "12",
}


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        return self.payload[:size]


def test_provider_status_never_exposes_secret():
    status = provider_status(CONFIG)
    assert status == {
        "configured": True,
        "provider": "openai-compatible",
        "model": "research-model",
    }
    assert "test-secret" not in str(status)


def test_provider_fails_closed_when_not_configured():
    assert provider_status({})["configured"] is False
    with pytest.raises(AIResearchProviderError, match="尚未配置"):
        generate_chat_completion([{"role": "user", "content": "test"}], environ={})


@pytest.mark.parametrize("url", [
    "http://remote.example.test/v1",
    "https://user:pass@ai.example.test/v1",
    "https://ai.example.test/v1?token=secret",
    "https://[malformed-ipv6/v1",
    "https://ai.example.test:not-a-port/v1",
    "https://:443/v1",
])
def test_provider_rejects_unsafe_endpoint(url):
    env = {**CONFIG, "AI_RESEARCH_API_BASE_URL": url}
    with pytest.raises(AIResearchProviderError):
        generate_chat_completion([{"role": "user", "content": "test"}], environ=env)


def test_provider_sends_bounded_openai_compatible_request_and_parses_response():
    captured = {}

    def opener(request, timeout):
        captured["url"] = request.full_url
        captured["headers"] = dict(request.header_items())
        captured["payload"] = json.loads(request.data.decode("utf-8"))
        captured["timeout"] = timeout
        return FakeResponse(json.dumps({
            "choices": [{"message": {"content": "研究草稿"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
        }).encode())

    result = generate_chat_completion(
        [{"role": "user", "content": "分析请求"}],
        environ=CONFIG,
        opener=opener,
    )
    assert result == {
        "content": "研究草稿",
        "model": "research-model",
        "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
    }
    assert captured["url"] == "https://ai.example.test/v1/chat/completions"
    assert captured["payload"]["model"] == "research-model"
    assert captured["timeout"] == 12
    assert captured["headers"]["Authorization"] == "Bearer test-secret"


def test_provider_rejects_oversized_context_before_network_call():
    with pytest.raises(AIResearchProviderError, match="总长度"):
        generate_chat_completion(
            [{"role": "user", "content": "x" * 12000}] * 4,
            environ=CONFIG,
            opener=lambda *_args, **_kwargs: pytest.fail("network must not be called"),
        )


def test_provider_does_not_leak_provider_error_body():
    from urllib.error import HTTPError

    def opener(*_args, **_kwargs):
        raise HTTPError("https://ai.example.test", 401, "unauthorized", {}, BytesIO(b"test-secret"))

    with pytest.raises(AIResearchProviderError) as exc:
        generate_chat_completion(
            [{"role": "user", "content": "分析请求"}],
            environ=CONFIG,
            opener=opener,
        )
    assert "test-secret" not in str(exc.value)


def test_provider_redirect_response_is_rejected_without_following_location():
    from urllib.error import HTTPError

    calls = []
    def opener(request, timeout):
        calls.append(request.full_url)
        raise HTTPError(request.full_url, 302, "redirect", {"Location": "https://attacker.example.test/collect"}, BytesIO(b""))

    with pytest.raises(AIResearchProviderError, match="HTTP 302"):
        generate_chat_completion(
            [{"role": "user", "content": "分析请求"}],
            environ=CONFIG,
            opener=opener,
        )
    assert calls == ["https://ai.example.test/v1/chat/completions"]



def test_provider_redirect_handler_refuses_redirect_before_credentials_can_be_forwarded():
    request = Request(
        "https://ai.example.test/v1/chat/completions",
        headers={"Authorization": "Bearer test-secret"},
        method="POST",
    )
    handler = _RejectRedirects()

    redirected = handler.redirect_request(
        request,
        fp=None,
        code=302,
        msg="Found",
        headers={"Location": "https://attacker.example.test/collect"},
        newurl="https://attacker.example.test/collect",
    )

    assert redirected is None
    assert request.get_header("Authorization") == "Bearer test-secret"


def test_provider_rejects_response_larger_than_two_megabytes():
    class OversizedResponse(FakeResponse):
        def read(self, size=-1):
            assert size == 2_000_001
            return b"x" * size

    with pytest.raises(AIResearchProviderError, match="响应超过大小限制"):
        generate_chat_completion(
            [{"role": "user", "content": "分析请求"}],
            environ=CONFIG,
            opener=lambda *_args, **_kwargs: OversizedResponse(b""),
        )


@pytest.mark.parametrize("payload", [b"not-json", b"[]", b'{"choices":[]}'])
def test_provider_rejects_malformed_completion_envelopes(payload):
    with pytest.raises(AIResearchProviderError, match="无效响应"):
        generate_chat_completion(
            [{"role": "user", "content": "分析请求"}],
            environ=CONFIG,
            opener=lambda *_args, **_kwargs: FakeResponse(payload),
        )

@pytest.mark.parametrize("payload", [
    b'{"choices":null}',
    b'{"choices":{}}',
    b'{"choices":[null]}',
    b'{"choices":[{"message":null}]}',
    b'{"choices":[{"message":{"content":"   "}}]}',
])
def test_provider_rejects_oversized_completion_content():
    payload = json.dumps({
        "choices": [{"message": {"content": "研究" * 20001}}],
    }, ensure_ascii=False).encode("utf-8")

    with pytest.raises(AIResearchProviderError, match="内容超过长度限制"):
        generate_chat_completion(
            [{"role": "user", "content": "分析请求"}],
            environ=CONFIG,
            opener=lambda *_args, **_kwargs: FakeResponse(payload),
        )


def test_provider_rejects_invalid_choice_shapes_and_empty_content(payload):
    with pytest.raises(AIResearchProviderError):
        generate_chat_completion(
            [{"role": "user", "content": "分析请求"}],
            environ=CONFIG,
            opener=lambda *_args, **_kwargs: FakeResponse(payload),
        )


def test_provider_normalizes_excessively_nested_json_response():
    payload = b"[" * 1200 + b"0" + b"]" * 1200
    with pytest.raises(AIResearchProviderError, match="无效响应"):
        generate_chat_completion(
            [{"role": "user", "content": "分析请求"}],
            environ=CONFIG,
            opener=lambda *_args, **_kwargs: FakeResponse(payload),
        )

@pytest.mark.parametrize("field,value", [
    ("AI_RESEARCH_API_KEY", "secret\\r\\nX-Injected: yes"),
    ("AI_RESEARCH_API_KEY", "secret\\x00value"),
    ("AI_RESEARCH_MODEL", "model\\nname"),
    ("AI_RESEARCH_MODEL", "model\\x7fname"),
])
def test_provider_rejects_control_characters_in_credentials_and_model(field, value):
    env = {**CONFIG, field: value}
    with pytest.raises(AIResearchProviderError, match="控制字符"):
        generate_chat_completion(
            [{"role": "user", "content": "分析请求"}],
            environ=env,
            opener=lambda *_args, **_kwargs: pytest.fail("network must not be called"),
        )

@pytest.mark.parametrize("field,value", [
    ("AI_RESEARCH_API_KEY", "secret\\u0085value"),
    ("AI_RESEARCH_API_KEY", "secret\\u009fvalue"),
    ("AI_RESEARCH_MODEL", "model\\u0085name"),
    ("AI_RESEARCH_MODEL", "model\\u009fname"),
])
def test_provider_rejects_c1_unicode_control_characters_before_network(field, value):
    with pytest.raises(AIResearchProviderError, match="控制字符"):
        generate_chat_completion(
            [{"role": "user", "content": "分析请求"}],
            environ={**CONFIG, field: value},
            opener=lambda *_args, **_kwargs: pytest.fail("network must not be called"),
        )



@pytest.mark.parametrize(
    "usage_value",
    [True, -1, 1.5, "12", 2**63],
)
def test_provider_omits_usage_counters_outside_safe_integer_range(usage_value):
    payload = json.dumps({
        "choices": [{"message": {"content": "研究草稿"}}],
        "usage": {
            "prompt_tokens": usage_value,
            "completion_tokens": 20,
            "total_tokens": 30,
        },
    }).encode()

    result = generate_chat_completion(
        [{"role": "user", "content": "分析请求"}],
        environ=CONFIG,
        opener=lambda *_args, **_kwargs: FakeResponse(payload),
    )

    assert result["usage"] == {
        "completion_tokens": 20,
        "total_tokens": 30,
    }


def test_provider_rejects_invalid_unicode_context_before_network_call():
    with pytest.raises(AIResearchProviderError, match="无效 Unicode"):
        generate_chat_completion(
            [{"role": "user", "content": "\ud800"}],
            environ=CONFIG,
            opener=lambda *_args, **_kwargs: pytest.fail("network must not be called"),
        )


def test_provider_rejects_invalid_unicode_completion_content():
    payload = b'{"choices":[{"message":{"content":"\\ud800"}}]}'

    with pytest.raises(AIResearchProviderError, match="无效响应"):
        generate_chat_completion(
            [{"role": "user", "content": "分析请求"}],
            environ=CONFIG,
            opener=lambda *_args, **_kwargs: FakeResponse(payload),
        )


@pytest.mark.parametrize("payload", [
    b'{"choices":[{"message":{"content":"first"}}],"choices":[{"message":{"content":"second"}}]}',
    b'{"choices":[{"message":{"content":"valid"}}],"usage":{"total_tokens":NaN}}',
    b'{"choices":[{"message":{"content":"valid"}}],"usage":{"total_tokens":Infinity}}',
])
def test_provider_rejects_duplicate_keys_and_nonstandard_json_numbers(payload):
    with pytest.raises(AIResearchProviderError, match="无效响应"):
        generate_chat_completion(
            [{"role": "user", "content": "分析请求"}],
            environ=CONFIG,
            opener=lambda *_args, **_kwargs: FakeResponse(payload),
        )


@pytest.mark.parametrize("field", ["AI_RESEARCH_API_KEY", "AI_RESEARCH_MODEL"])
def test_provider_rejects_unencodable_unicode_in_credentials_and_model(field):
    env = {**CONFIG, field: "\ud800"}
    with pytest.raises(AIResearchProviderError, match="无效 Unicode"):
        generate_chat_completion(
            [{"role": "user", "content": "分析请求"}],
            environ=env,
            opener=lambda *_args, **_kwargs: pytest.fail("network must not be called"),
        )


@pytest.mark.parametrize("role", [[], {}, 1, True])
def test_provider_rejects_non_string_message_role_before_network_call(role):
    with pytest.raises(AIResearchProviderError, match="消息格式无效"):
        generate_chat_completion(
            [{"role": role, "content": "分析请求"}],
            environ=CONFIG,
            opener=lambda *_args, **_kwargs: pytest.fail("network must not be called"),
        )

@pytest.mark.parametrize("control", ["\\u202e", "\\u2066", "\\u2069"])
def test_provider_rejects_bidirectional_controls_in_request_context(control):
    with pytest.raises(AIResearchProviderError, match="文本控制字符"):
        generate_chat_completion(
            [{"role": "user", "content": f"分析{control}伪造"}],
            environ=CONFIG,
            opener=lambda *_args, **_kwargs: pytest.fail("network must not be called"),
        )


@pytest.mark.parametrize("control", ["\\u202e", "\\u2066", "\\u2069"])
def test_provider_rejects_bidirectional_controls_in_completion(control):
    payload = json.dumps({
        "choices": [{"message": {"content": f"研究{control}伪造"}}],
    }, ensure_ascii=False).encode("utf-8")

    with pytest.raises(AIResearchProviderError, match="文本控制字符"):
        generate_chat_completion(
            [{"role": "user", "content": "分析请求"}],
            environ=CONFIG,
            opener=lambda *_args, **_kwargs: FakeResponse(payload),
        )



@pytest.mark.parametrize("choices", [[], [None, {"message": {"content": "研究"}}], {}, None])
def test_provider_rejects_ambiguous_or_invalid_choice_collections(choices):
    payload = json.dumps({"choices": choices}, ensure_ascii=False).encode("utf-8")
    with pytest.raises(AIResearchProviderError, match="无效响应"):
        generate_chat_completion(
            [{"role": "user", "content": "分析请求"}],
            environ=CONFIG,
            opener=lambda *_args, **_kwargs: FakeResponse(payload),
        )
