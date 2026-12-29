"""Provider registry: every kind of LLM source the /settings page can add.

One :class:`Provider` per source ``type`` (the same pattern as the importer's source
strategies): label, where it runs (this machine / LLMOP / a cloud company), preset URL,
how to get a key, a short fallback model list, the default model and the client class.

The ``ntu_source`` column is the matching ``source`` path of ntu_easy_llm 0.6 profiles
(``local/lmstudio``, ``remote/api_key/openai`` …) so a profile written for that library
maps onto a source here one to one.

"Other OpenAI-compatible services" (OpenRouter, Groq, DeepSeek, Mistral, or any URL) are
one provider type (``openai_compatible``) with :data:`COMPAT_PRESETS` choosing the URL.

Nothing here imports a provider SDK; the Claude client imports ``anthropic`` lazily.
"""
from __future__ import annotations

from dataclasses import dataclass, field

# where = "local" (this machine), "llmop" (your own / a friend's LLMOP), "cloud" (a company)
WHERE_LABELS = {"local": "在這台電腦", "llmop": "LLMOP", "cloud": "雲端服務"}

PRIVACY_NOTE = "選雲端服務時，書籤的網址和標題會送到該公司分類"


@dataclass(frozen=True)
class Provider:
    type: str                      # source["type"]
    label: str                     # plain name on the picker card
    where: str                     # local | llmop | cloud
    blurb: str                     # one plain line under the name
    base_url: str = ""             # preset base URL ("" = not URL based)
    key: str = "none"              # none | optional | required
    key_url: str = ""              # where to get a key
    key_help: str = ""             # one plain line: how to get a key
    key_placeholder: str = ""
    default_model: str = ""
    models: tuple[str, ...] = ()   # short fallback list when the models endpoint fails
    ntu_source: str = ""           # ntu_easy_llm profile "source" path
    company: str = ""              # who receives the bookmarks (cloud only)
    hidden: bool = False           # not offered on the picker (fake)
    tags: tuple[str, ...] = field(default_factory=tuple)

    @property
    def cloud(self) -> bool:
        return self.where == "cloud"

    def to_dict(self) -> dict:
        return {"type": self.type, "label": self.label, "where": self.where,
                "where_label": WHERE_LABELS.get(self.where, self.where), "blurb": self.blurb,
                "base_url": self.base_url, "key": self.key, "key_url": self.key_url,
                "key_help": self.key_help, "key_placeholder": self.key_placeholder,
                "default_model": self.default_model, "models": list(self.models),
                "ntu_source": self.ntu_source, "cloud": self.cloud, "company": self.company,
                "privacy_note": PRIVACY_NOTE if self.cloud else ""}


ANTHROPIC_URL = "https://api.anthropic.com"
OPENAI_URL = "https://api.openai.com/v1"
# Google's OpenAI-compatible endpoint (ai.google.dev/gemini-api/docs/openai); also what
# ntu_easy_llm uses for "remote/api_key/gemini".
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai"

PROVIDERS: dict[str, Provider] = {p.type: p for p in (
    Provider("local_openai", "這台電腦（LM Studio／Ollama）", "local",
             "用自己電腦上的模型，書籤不會離開這台電腦。要先開好 LM Studio 或 Ollama。",
             base_url="http://127.0.0.1:1234/v1", key="optional", ntu_source="local/lmstudio",
             tags=("推薦：最隱私",)),
    Provider("llmop_profile", "LLMOP 設定檔", "llmop",
             "用自己或朋友架的 LLMOP（可加密）。要先在終端機建好 llmop 設定檔。",
             ntu_source="remote/api_key/llop"),
    Provider("llmop_http", "LLMOP 閘道（明文）", "llmop",
             "直接連 LLMOP 閘道的網址＋金鑰（不加密）。", base_url="http://127.0.0.1:8781/v1",
             key="optional", ntu_source="local/openai_compatible"),
    Provider("openai", "OpenAI（ChatGPT）", "cloud", "ChatGPT 背後的公司。要付費的 API 金鑰。",
             base_url=OPENAI_URL, key="required", key_url="https://platform.openai.com/api-keys",
             key_help="登入 OpenAI 平台 → API keys → Create new secret key，複製 sk- 開頭的那串字。",
             key_placeholder="sk-...", default_model="gpt-5-mini",
             models=("gpt-5-mini", "gpt-5", "gpt-5-nano", "gpt-4.1-mini"),
             ntu_source="remote/api_key/openai", company="OpenAI"),
    Provider("anthropic", "Anthropic Claude", "cloud", "Claude 的公司。要 Claude Console 的 API 金鑰。",
             base_url=ANTHROPIC_URL, key="required", key_url="https://platform.claude.com/settings/keys",
             key_help="登入 Claude Console → API keys → Create Key，複製 sk-ant- 開頭的那串字。",
             key_placeholder="sk-ant-...", default_model="claude-opus-5-5",
             models=("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"),
             ntu_source="remote/api_key/anthropic", company="Anthropic"),
    Provider("gemini", "Google Gemini", "cloud", "Google 的模型。Google AI Studio 可以免費申請金鑰（有用量限制）。",
             base_url=GEMINI_URL, key="required", key_url="https://aistudio.google.com/apikey",
             key_help="登入 Google AI Studio → Get API key → 建立金鑰，複製 AIza 開頭的那串字。",
             key_placeholder="AIza...", default_model="gemini-2.5-flash",
             models=("gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.5-flash-lite"),
             ntu_source="remote/api_key/gemini", company="Google"),
    Provider("openai_compatible", "其他相容服務", "cloud",
             "OpenRouter、Groq、DeepSeek、Mistral，或任何「OpenAI 相容」的服務。",
             key="required", ntu_source="remote/api_key/openai_compatible"),
    Provider("fake", "測試用", "local", "測試用假模型", hidden=True),
)}


@dataclass(frozen=True)
class CompatPreset:
    id: str
    label: str
    base_url: str
    key_url: str = ""
    key_help: str = ""
    default_model: str = ""
    models: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {"id": self.id, "label": self.label, "base_url": self.base_url, "key_url": self.key_url,
                "key_help": self.key_help, "default_model": self.default_model, "models": list(self.models)}


COMPAT_PRESETS: dict[str, CompatPreset] = {p.id: p for p in (
    CompatPreset("openrouter", "OpenRouter", "https://openrouter.ai/api/v1", "https://openrouter.ai/keys",
                 "登入 OpenRouter → Keys → Create Key。一把金鑰可以用很多家的模型。",
                 "openrouter/auto", ("openrouter/auto",)),
    CompatPreset("groq", "Groq", "https://api.groq.com/openai/v1", "https://console.groq.com/keys",
                 "登入 GroqCloud → API Keys → Create API Key。", "llama-3.3-70b-versatile",
                 ("llama-3.3-70b-versatile", "llama-3.1-8b-instant")),
    CompatPreset("deepseek", "DeepSeek", "https://api.deepseek.com/v1", "https://platform.deepseek.com/api_keys",
                 "登入 DeepSeek 開放平台 → API keys → 建立。", "deepseek-chat", ("deepseek-chat", "deepseek-reasoner")),
    CompatPreset("mistral", "Mistral", "https://api.mistral.ai/v1", "https://console.mistral.ai/api-keys",
                 "登入 Mistral console → API Keys → Create new key。", "mistral-small-latest",
                 ("mistral-small-latest", "mistral-large-latest")),
    CompatPreset("custom", "自己填網址", "", "", "向服務提供者拿「Base URL」和金鑰。"),
)}

# Local presets (ntu_easy_llm catalog _LOCAL_URLS, with 127.0.0.1 so Windows does not try ::1 first)
LOCAL_PRESETS = {
    "lmstudio": {"label": "LM Studio", "base_url": "http://127.0.0.1:1234/v1"},
    "ollama": {"label": "Ollama", "base_url": "http://127.0.0.1:11434/v1"},
    "llamacpp": {"label": "llama.cpp", "base_url": "http://127.0.0.1:8080/v1"},
    "vllm": {"label": "vLLM", "base_url": "http://127.0.0.1:8000/v1"},
}


def get(type_: str) -> Provider:
    return PROVIDERS.get(type_) or PROVIDERS["local_openai"]


def is_cloud(source: dict) -> bool:
    return get(source.get("type") or "").cloud


def compat_preset(source: dict) -> CompatPreset | None:
    if source.get("type") != "openai_compatible":
        return None
    return COMPAT_PRESETS.get(source.get("provider") or "")


def infer_provider(source: dict) -> str:
    """The sub-preset of a source (local flavour or compatible service) from its URL."""
    t = source.get("type")
    url = (source.get("base_url") or "").rstrip("/").lower()
    if t == "local_openai":
        if not url:
            return "lmstudio"
        port = _port(url)
        for key, p in LOCAL_PRESETS.items():
            if port is not None and port == _port(p["base_url"]):
                return key
        return "custom"
    if t == "openai_compatible":
        for key, p in COMPAT_PRESETS.items():
            if p.base_url and url == p.base_url.lower():
                return key
        return "custom"
    return ""


def _port(url: str):
    from urllib.parse import urlparse
    try:
        return urlparse(url).port
    except ValueError:
        return None


def company(source: dict) -> str:
    """Who receives the bookmarks for a cloud source ('' for local / LLMOP)."""
    p = get(source.get("type") or "")
    if not p.cloud:
        return ""
    cp = compat_preset(source)
    if cp and cp.id != "custom":
        return cp.label
    return p.company or "該服務"


def default_model(source: dict) -> str:
    cp = compat_preset(source)
    if cp:
        return cp.default_model
    return get(source.get("type") or "").default_model


def preset_models(source: dict) -> list[str]:
    cp = compat_preset(source)
    if cp:
        return list(cp.models)
    return list(get(source.get("type") or "").models)


_NOT_CHAT = ("embedding", "embed", "tts", "whisper", "dall-e", "moderation", "transcribe", "realtime",
             "audio", "image", "imagen", "veo", "aqa", "search", "babbage", "davinci", "sora")


def is_chat_model(type_: str, model_id: str) -> bool:
    """Hide obvious non-chat models from cloud model lists (OpenAI, Gemini)."""
    if type_ not in ("openai", "gemini"):
        return True
    low = model_id.lower()
    return not any(w in low for w in _NOT_CHAT)


def catalog() -> dict:
    """What the settings page needs to draw the provider picker."""
    return {"providers": [p.to_dict() for p in PROVIDERS.values() if not p.hidden],
            "compat_presets": [p.to_dict() for p in COMPAT_PRESETS.values()],
            "local_presets": [{"id": k, **v} for k, v in LOCAL_PRESETS.items()],
            "privacy_note": PRIVACY_NOTE}
