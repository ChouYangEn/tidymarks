"""Provider registry, cloud sources (OpenAI / Gemini / compatible / Claude), settings v1->v2
migration, key masking, 試問一句 and the "never silently local -> cloud" rule.

No real network: OpenAI-style calls go through the patched ``requests`` (``http`` fixture);
Claude goes through the real ``anthropic`` SDK with an ``httpx2.MockTransport``.
"""
import json
import types

import pytest
import requests

from app.llm import get_llm_client
from app.llm import providers as P
from app.llm import sources as S
from app.llm.base import LLMError
from app.llm.errors import plain_status
from app.llm.openai_compat import OpenAICompatClient
from app.services import classifier, llm_settings

anthropic = pytest.importorskip("anthropic")
httpx2 = pytest.importorskip("httpx2")


class FakeResp:
    def __init__(self, status=200, data=None, headers=None, text=None):
        self.status_code = status
        self._data = data
        self.headers = headers or {}
        self.text = text if text is not None else json.dumps(data) if data is not None else ""

    def json(self):
        if self._data is None:
            raise ValueError("no json")
        return self._data


def chat_reply(content, finish="stop"):
    return {"choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": finish}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3}}


@pytest.fixture
def http(monkeypatch):
    state = {"queue": [], "calls": []}

    def fake(method):
        def f(url, json=None, headers=None, timeout=None):
            state["calls"].append({"method": method, "url": url, "json": json, "headers": headers})
            item = state["queue"].pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        return f

    monkeypatch.setattr(requests, "post", fake("POST"))
    monkeypatch.setattr(requests, "get", fake("GET"))
    return state


def cloud(type_, **kw):
    s = S.blank_source(type_)
    s.update(kw)
    return S.normalize(s)


# ---------------------------------------------------------------- registry
def test_every_type_has_a_provider_and_picker_hides_fake():
    for t in S.TYPES:
        assert P.PROVIDERS[t].type == t
    cat = P.catalog()
    types_ = [p["type"] for p in cat["providers"]]
    assert "fake" not in types_
    for t in ("local_openai", "llmop_profile", "openai", "anthropic", "gemini", "openai_compatible"):
        assert t in types_
    clouds = {p["type"] for p in cat["providers"] if p["cloud"]}
    assert clouds == {"openai", "anthropic", "gemini", "openai_compatible"}
    for p in cat["providers"]:
        if p["cloud"] and p["type"] != "openai_compatible":
            assert p["key_url"].startswith("https://") and p["key_help"] and p["default_model"] in p["models"]
            assert p["privacy_note"] == "選雲端服務時，書籤的網址和標題會送到該公司分類"
    assert {c["id"] for c in cat["compat_presets"]} >= {"openrouter", "groq", "deepseek", "mistral", "custom"}


def test_provider_defaults():
    a = S.blank_source("anthropic")
    assert a["model"] == "claude-opus-5-5" and a["base_url"] == "https://api.anthropic.com"
    assert P.PROVIDERS["anthropic"].models == ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5")
    g = S.blank_source("gemini")
    assert g["base_url"] == "https://generativelanguage.googleapis.com/v1beta/openai"
    assert S.blank_source("openai")["base_url"] == "https://api.openai.com/v1"
    assert S.default_timeout(g) == S.TIMEOUT_CLOUD
    groq = cloud("openai_compatible", provider="groq", base_url="https://api.groq.com/openai/v1")
    assert P.company(groq) == "Groq" and P.default_model(groq) == "llama-3.3-70b-versatile"
    assert cloud("openai_compatible", base_url="https://openrouter.ai/api/v1")["provider"] == "openrouter"
    assert cloud("openai_compatible", base_url="https://x.example/v1")["provider"] == "custom"


def test_factory_dispatches_every_provider():
    assert isinstance(get_llm_client(cloud("openai", api_key="sk-x")), OpenAICompatClient)
    assert isinstance(get_llm_client(cloud("gemini", api_key="AIza-x")), OpenAICompatClient)
    assert isinstance(get_llm_client(cloud("openai_compatible", provider="groq")), OpenAICompatClient)
    from app.llm.anthropic_client import AnthropicClient
    assert isinstance(get_llm_client(cloud("anthropic", api_key="sk-ant-x")), AnthropicClient)


def test_validation_requires_key_and_model_for_cloud():
    errs = S.validate(cloud("openai", model=""))
    assert any("API 金鑰" in e for e in errs) and any("模型" in e for e in errs)
    assert S.validate(cloud("openai", api_key="sk-abc")) == []
    assert S.validate(cloud("openai", api_key_env="MY_OPENAI_KEY")) == []
    # Claude may use ANTHROPIC_API_KEY / `ant auth login` instead of a stored key
    assert S.validate(cloud("anthropic")) == []


# ---------------------------------------------------------------- migration / masking / privacy
def test_v1_settings_file_is_migrated(app):
    path = llm_settings.settings_path(app.config)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "version": 1, "revision": 4, "primary": "aaaa1111", "auto_fallback": True,
        "sources": [
            {"id": "aaaa1111", "name": "Ollama", "type": "local_openai", "enabled": True,
             "base_url": "http://127.0.0.1:11434/v1", "model": "qwen3:8b", "model_q6": "q6", "active_slot": "q6"},
            {"id": "bbbb2222", "name": "Gateway", "type": "llmop_http", "base_url": "https://gw.example/v1",
             "api_key": "sk-llop-secretsecret9999", "allow_as_fallback": True},
        ]}), encoding="utf-8")
    data = llm_settings.load(app.config)
    assert data["version"] == 2 and data["migrated_from"] == 1 and data["revision"] == 4
    a, b = data["sources"]
    assert a["provider"] == "ollama" and S.effective_model(a) == "q6" and a["type"] == "local_openai"
    assert b["api_key"] == "sk-llop-secretsecret9999" and b["type"] == "llmop_http"
    saved = llm_settings.save(app.config, data)
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["version"] == 2 and "migrated_from" not in stored and saved["revision"] == 5
    assert stored["sources"][1]["api_key"] == "sk-llop-secretsecret9999"


@pytest.mark.parametrize("key", ["sk-ant-api03-ABCDEFGHIJKLMNOP-zz99", "AIzaSyABCDEFGHIJKLMNOPQRSTUV1234",
                                 "sk-proj-ABCDEFGHIJKLMNOPQRSTUV5678", "gsk_ABCDEFGHIJKLMNOPQRS0000"])
def test_keys_are_masked_in_every_browser_payload(client, key):
    src = cloud("openai", name="Mine", api_key=key)
    r = client.post("/api/llm/settings", json={"primary": src["id"], "sources": [src]})
    assert r.status_code == 200, r.get_json()
    body = json.dumps(r.get_json(), ensure_ascii=False)
    assert key not in body and key[-10:-4] not in body
    pub = r.get_json()["settings"]["sources"][0]
    assert pub["api_key_set"] and pub["api_key_masked"].endswith(key[-4:]) and "api_key" not in pub
    assert key not in json.dumps(client.get("/api/llm/settings").get_json(), ensure_ascii=False)


def test_privacy_flag_for_cloud_sources(client):
    local = S.blank_source("local_openai", "LM")
    claude = cloud("anthropic", name="Claude")
    r = client.post("/api/llm/settings", json={"primary": local["id"], "sources": [local, claude]}).get_json()
    pl, pc = r["settings"]["sources"]
    assert pl["cloud"] is False and pl["privacy_note"] == "" and pl["where"] == "local"
    assert pc["cloud"] is True and pc["company"] == "Anthropic"
    assert pc["privacy_note"] == "選雲端服務時，書籤的網址和標題會送到該公司分類"
    assert r["catalog"]["privacy_note"] == pc["privacy_note"]


def test_automatic_fallback_never_goes_local_to_cloud():
    local = dict(S.blank_source("local_openai", "LM"), allow_as_fallback=True)
    other_local = dict(S.blank_source("local_openai", "LM2"), allow_as_fallback=True)
    oa = dict(cloud("openai", name="OA", api_key="sk-x"), allow_as_fallback=True)
    gm = dict(cloud("gemini", name="GM", api_key="AIza-x"), allow_as_fallback=True)
    data = {"sources": [local, oa, other_local, gm], "primary": local["id"]}
    names = lambda xs: [x["name"] for x in xs]  # noqa: E731
    assert names(llm_settings.fallback_candidates(data, ["LM"], automatic_from="LM")) == ["LM2"]
    assert names(llm_settings.fallback_candidates(data, ["OA"], automatic_from="OA")) == ["LM", "LM2", "GM"]
    # the manual "改用…重跑" list still offers everything (with a confirm in the browser)
    assert names(llm_settings.fallback_candidates(data, ["LM"])) == ["OA", "LM2", "GM"]


# ---------------------------------------------------------------- OpenAI / Gemini / compatible
def test_openai_request_shape(http):
    c = get_llm_client(cloud("openai", api_key="sk-test-key", model="gpt-5-mini"))
    http["queue"].append(FakeResp(200, chat_reply('{"value": "工作"}')))
    assert c.complete("hi", system="sys") == '{"value": "工作"}'
    call = http["calls"][0]
    assert call["url"] == "https://api.openai.com/v1/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer sk-test-key"
    body = call["json"]
    assert body["model"] == "gpt-5-mini" and body["max_completion_tokens"] == 8192
    assert "temperature" not in body and "max_tokens" not in body
    assert body["messages"][0] == {"role": "system", "content": "sys"}
    assert c.embed(["x"]) is None and len(http["calls"]) == 1   # cloud: never embeddings


def test_gemini_models_and_errors(http):
    c = get_llm_client(cloud("gemini", api_key="AIza-key"))
    http["queue"].append(FakeResp(200, {"object": "list", "data": [
        {"id": "models/gemini-2.5-flash", "object": "model"},
        {"id": "models/text-embedding-004", "object": "model"},
        {"id": "models/gemini-2.5-pro", "object": "model"}]}))
    assert [m["id"] for m in c.list_models()] == ["gemini-2.5-flash", "gemini-2.5-pro"]
    assert http["calls"][0]["url"] == "https://generativelanguage.googleapis.com/v1beta/openai/models"
    http["queue"].append(FakeResp(400, [{"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.",
                                                   "status": "INVALID_ARGUMENT"}}]))
    with pytest.raises(LLMError) as e:
        c.complete("hi")
    assert e.value.kind_hint == "auth" and plain_status(e.value)["label"] == "金鑰錯誤"
    http["queue"].append(FakeResp(404, {"error": {"code": 404, "message": "models/gemini-9 is not found for API version v1beta",
                                                  "status": "NOT_FOUND"}}))
    with pytest.raises(LLMError) as e:
        c.complete("hi")
    assert e.value.code == "model_not_found" and plain_status(e.value)["label"] == "模型名稱不對"
    body = http["calls"][1]["json"]
    assert body["max_tokens"] == 8192 and body["temperature"] == 0.0


def test_compatible_service_offline_message(http):
    c = get_llm_client(cloud("openai_compatible", provider="groq", base_url="https://api.groq.com/openai/v1",
                             api_key="gsk_x", model="llama-3.3-70b-versatile"))
    http["queue"].append(requests.exceptions.ConnectionError("boom"))
    with pytest.raises(LLMError) as e:
        c.complete("hi")
    assert e.value.kind_hint == "offline" and "網路" in e.value.message
    assert plain_status(e.value)["label"] == "連不上"


# ---------------------------------------------------------------- Claude (real SDK, mocked HTTP)
def claude_msg(content, stop="end_turn", **extra):
    d = {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": content,
         "stop_reason": stop, "stop_sequence": None, "usage": {"input_tokens": 12, "output_tokens": 7}}
    d.update(extra)
    return d


@pytest.fixture
def claude(monkeypatch):
    """AnthropicClient whose SDK talks to a MockTransport; responses come from state['queue']."""
    from app.llm import anthropic_client as A
    state = {"queue": [], "requests": [], "client_kw": []}

    def handler(request):
        state["requests"].append(request)
        status, data, headers = state["queue"].pop(0)
        return httpx2.Response(status, json=data, headers=headers or {})

    def make(**kw):
        state["client_kw"].append(dict(kw))
        return anthropic.Anthropic(http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)),
                                   max_retries=0, **kw)

    shim = types.SimpleNamespace(**{n: getattr(anthropic, n) for n in dir(anthropic) if not n.startswith("__")})
    shim.Anthropic = make
    monkeypatch.setattr(A, "import_sdk", lambda: shim)

    def build(**src_kw):
        return get_llm_client(cloud("anthropic", **({"api_key": "sk-ant-test-1234567890"} | src_kw)))
    state["build"] = build
    return state


def _body(req):
    return json.loads(req.content)


def test_claude_request_shape_and_text_blocks(claude):
    c = claude["build"]()
    claude["queue"].append((200, claude_msg([{"type": "thinking", "thinking": "", "signature": "s"},
                                             {"type": "text", "text": "你好，"}, {"type": "text", "text": "我是 Claude。"}]), None))
    assert c.complete("介紹你自己", system="請用繁體中文") == "你好，我是 Claude。"
    req = claude["requests"][0]
    assert str(req.url) == "https://api.anthropic.com/v1/messages"
    assert "sk-ant-test-1234567890" in (req.headers.get("x-api-key") or req.headers.get("authorization") or "")
    body = _body(req)
    assert body["model"] == "claude-opus-5-5" and body["max_tokens"] == 8192 and body["system"] == "請用繁體中文"
    assert body["messages"] == [{"role": "user", "content": "介紹你自己"}]
    assert body["output_config"] == {"effort": "low"}
    for banned in ("temperature", "top_p", "top_k", "thinking"):
        assert banned not in body
    assert claude["client_kw"][0]["api_key"] == "sk-ant-test-1234567890"


def test_claude_structured_output_for_classification(claude):
    c = claude["build"]()
    dim = {"key": "topic", "question": "主題？", "categories": [{"name": "工作"}, {"name": "娛樂"}]}
    claude["queue"].append((200, claude_msg([{"type": "text", "text": '{"value": "工作", "confidence": 0.9}'}]), None))
    assert classifier.classify(c, dim, {"title": "Jira", "url": "https://jira.example"}) == ("工作", 0.9)
    fmt = _body(claude["requests"][0])["output_config"]["format"]
    assert fmt["type"] == "json_schema"
    assert fmt["schema"]["properties"]["value"] == {"type": "string", "enum": ["工作", "娛樂"]}
    assert fmt["schema"]["additionalProperties"] is False
    # the schema is per call: a plain question afterwards has no format
    claude["queue"].append((200, claude_msg([{"type": "text", "text": "hi"}]), None))
    c.complete("hi")
    assert "format" not in _body(claude["requests"][1])["output_config"]


def test_claude_retries_without_output_config_when_model_rejects_it(claude):
    c = claude["build"](model="claude-older")
    claude["queue"].append((400, {"type": "error", "error": {"type": "invalid_request_error",
                                                             "message": "output_config.effort: not supported on this model"}}, None))
    claude["queue"].append((200, claude_msg([{"type": "text", "text": "ok"}]), None))
    assert c.complete("hi") == "ok"
    assert "output_config" in _body(claude["requests"][0]) and "output_config" not in _body(claude["requests"][1])
    claude["queue"].append((200, claude_msg([{"type": "text", "text": "again"}]), None))
    c.complete("hi")
    assert "output_config" not in _body(claude["requests"][2])   # remembered


def test_claude_refusal_is_an_error_kind(claude):
    c = claude["build"]()
    claude["queue"].append((200, claude_msg([], stop="refusal",
                                            stop_details={"type": "refusal", "category": "cyber", "explanation": "x"}), None))
    with pytest.raises(LLMError) as e:
        c.complete("bad")
    assert e.value.code == "refusal" and e.value.kind_hint == "unknown"   # item error; the job goes on
    assert plain_status(e.value)["label"] == "模型拒絕回答"


@pytest.mark.parametrize("status,etype,headers,kind,code,label", [
    (401, "authentication_error", None, "auth", "invalid_api_key", "金鑰錯誤"),
    (403, "permission_error", None, "auth", "permission_denied", "金鑰錯誤"),
    (404, "not_found_error", None, "bad_request", "model_not_found", "模型名稱不對"),
    (429, "rate_limit_error", {"retry-after": "7"}, "rate", "rate_limit_exceeded", "額度用完或太頻繁"),
    (529, "overloaded_error", None, "server", "overloaded_error", "出了問題"),
])
def test_claude_typed_errors(claude, status, etype, headers, kind, code, label):
    c = claude["build"]()
    claude["queue"].append((status, {"type": "error", "error": {"type": etype, "message": "nope"}}, headers))
    with pytest.raises(LLMError) as e:
        c._chat_once([{"role": "user", "content": "hi"}], 0.0, 16)
    assert (e.value.kind_hint, e.value.code, e.value.status) == (kind, code, status)
    assert plain_status(e.value)["label"] == label
    if status == 429:
        assert e.value.retry_after == 7.0


def test_claude_low_credit_is_quota(claude):
    c = claude["build"]()
    claude["queue"].append((400, {"type": "error", "error": {"type": "invalid_request_error",
                                                             "message": "Your credit balance is too low to access the Anthropic API."}}, None))
    with pytest.raises(LLMError) as e:
        c._chat_once([{"role": "user", "content": "hi"}], 0.0, 16)
    assert e.value.kind_hint == "quota" and e.value.code == "insufficient_quota"


def test_claude_connection_error(claude):
    c = claude["build"]()

    def boom(request):
        raise httpx2.ConnectError("refused")
    c._client = anthropic.Anthropic(api_key="sk-ant-x", max_retries=0,
                                    http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(boom)))
    with pytest.raises(LLMError) as e:
        c.complete("hi")
    assert e.value.kind_hint == "offline" and plain_status(e.value)["label"] == "連不上"


def test_claude_missing_key(claude, monkeypatch):
    for v in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(v, raising=False)
    from app.llm import anthropic_client as A
    err = A._missing_key(TypeError("Could not resolve authentication method. Expected one of api_key"))
    assert err.code == "missing_key" and plain_status(err)["label"] == "還沒填金鑰"


def test_claude_models_list(claude):
    c = claude["build"]()
    claude["queue"].append((200, {"data": [
        {"type": "model", "id": "claude-opus-5-5", "display_name": "Claude Opus 5.5", "created_at": "2026-11-01T00:00:00Z"},
        {"type": "model", "id": "claude-haiku-5-5", "display_name": "Claude Haiku 5.5", "created_at": "2026-11-01T00:00:00Z"}],
        "has_more": False, "first_id": "claude-opus-5-5", "last_id": "claude-haiku-5-5"}, None))
    models = c.list_models()
    assert [(m["id"], m["display_name"]) for m in models] == [("claude-opus-5-5", "Claude Opus 5.5"),
                                                              ("claude-haiku-5-5", "Claude Haiku 5.5")]
    assert str(claude["requests"][0].url).startswith("https://api.anthropic.com/v1/models")


def test_classification_job_runs_through_claude(app, claude, monkeypatch):
    """The job runner builds the client from settings; a Claude source classifies end to end."""
    from app.services import llm_runtime
    src = cloud("anthropic", name="Claude", api_key="sk-ant-test-1234567890")
    llm_settings.save(app.config, {"primary": src["id"], "sources": [src]})
    client, s = llm_runtime.build_client(app.config)
    assert s["type"] == "anthropic" and client.supports_json_schema
    claude["queue"].append((200, claude_msg([{"type": "text", "text": '```json\n{"value": "娛樂", "confidence": 0.7}\n```'}]), None))
    dim = {"key": "t", "question": "?", "categories": [{"name": "工作"}, {"name": "娛樂"}]}
    assert classifier.classify(client, dim, {"title": "YouTube", "url": "https://youtube.com"}, raise_errors=True) == ("娛樂", 0.7)


# ---------------------------------------------------------------- 試問一句
def test_ask_endpoint_with_fake_primary(client):
    r = client.post("/api/llm/ask", json={"question": "你好"}).get_json()
    assert r["ok"] and r["status"] == "ok" and r["label"] == "可以用"
    assert isinstance(r["seconds"], float) and r["question"] == "你好" and r["cloud"] is False


def test_ask_endpoint_unsaved_cloud_source(client, http):
    src = cloud("openai", name="OA", api_key="sk-typed-in-form-1234", model="gpt-5-mini")
    http["queue"].append(FakeResp(200, chat_reply("<think>hmm</think>我是測試模型。")))
    r = client.post("/api/llm/ask", json={"source": src, "question": "你是誰"}).get_json()
    assert r["ok"] and r["answer"] == "我是測試模型。" and r["model"] == "gpt-5-mini"
    assert r["cloud"] is True and r["company"] == "OpenAI"
    assert http["calls"][0]["json"]["messages"][-1] == {"role": "user", "content": "你是誰"}
    http["queue"].append(FakeResp(401, {"error": {"message": "Incorrect API key provided", "type": "invalid_request_error",
                                                  "code": "invalid_api_key"}}))
    r = client.post("/api/llm/ask", json={"source": src, "question": ""}).get_json()
    assert not r["ok"] and r["status"] == "auth" and r["label"] == "金鑰錯誤" and r["hint"]
    assert r["detail"]["code"] == "invalid_api_key" and r["detail"]["status"] == 401
    assert "sk-typed-in-form-1234" not in json.dumps(r)
    assert r["question"]   # empty question -> the default one


def test_ask_endpoint_rejects_long_question(client):
    r = client.post("/api/llm/ask", json={"question": "x" * 5000})
    assert r.status_code == 400


def test_ask_unknown_source(client):
    r = client.post("/api/llm/ask", json={"source": "nope", "question": "hi"}).get_json()
    assert not r["ok"] and r["detail"]["code"] == "source_not_found"


def test_models_endpoint_gives_presets_and_plain_status(client, http):
    src = cloud("gemini", name="GM", api_key="AIza-bad")
    http["queue"].append(FakeResp(400, [{"error": {"code": 400, "message": "API key not valid.", "status": "INVALID_ARGUMENT"}}]))
    r = client.post("/api/llm/models", json={"source": src})
    body = r.get_json()
    assert r.status_code == 502 and body["label"] == "金鑰錯誤" and "gemini-2.5-flash" in body["preset_ids"]


def test_settings_page_has_ask_box(client):
    html = client.get("/settings").get_data(as_text=True)
    assert "試問一句" in html and "新增模型" in html and "技術細節" in html


def test_jobs_mark_cloud_fallback_options(app):
    from app.blueprints.jobs import _with_options
    local = S.blank_source("local_openai", "LM")
    oa = dict(cloud("openai", name="OA", api_key="sk-x"), allow_as_fallback=True)
    llm_settings.save(app.config, {"primary": local["id"], "sources": [local, oa]})
    with app.app_context():
        job = _with_options({"status": "failed", "failure": {"source": "LM"}, "source": "LM"})
    assert job["fallback_options"] == ["OA"] and job["fallback_cloud"] == {"OA": "OpenAI"}
