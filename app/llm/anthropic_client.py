"""Anthropic Claude source (type ``anthropic``) through the official ``anthropic`` Python SDK.

* ``anthropic.Anthropic(api_key=...)`` (no key stored -> the SDK's own lookup:
  ``ANTHROPIC_API_KEY`` or an ``ant auth login`` profile); the SDK retries on its own
  (``max_retries`` 2), so there is no retry loop here.
* ``client.messages.create(model, max_tokens, system, messages)``. Thinking cannot be
  turned off on current models and ``temperature`` / ``top_p`` / ``top_k`` are rejected,
  so none of them is sent; cost is kept down with ``output_config.effort = "low"``.
  No assistant prefill (400 on current models).
* The answer is the ``text`` blocks of ``response.content`` (thinking blocks are skipped).
  ``stop_reason == "refusal"`` becomes an LLMError with code ``refusal``;
  ``max_tokens`` maps to finish_reason ``length`` so the shared empty-reply ladder works.
* Classification asks for structured output (``output_config.format`` with a JSON schema).
  If a model rejects ``output_config`` (older models without effort / structured
  outputs) the request is sent once more without it and the client remembers that.
* ``client.models.list()`` -> ``id`` / ``display_name``.
"""
from __future__ import annotations

import time

from .base import BaseSourceClient, ChatResult, LLMError, make_error
from .errors import KIND_ADVICE, rate_message
from .sources import normalize, resolve_api_key

INSTALL_HINT = "要先安裝 anthropic 套件：python -m pip install anthropic"
CLASSIFY_EFFORT = "low"


def import_sdk():
    try:
        import anthropic
    except ImportError as e:  # pragma: no cover - requirements.txt has it
        raise LLMError(INSTALL_HINT, kind_hint="bad_request", code="sdk_missing") from e
    return anthropic


class AnthropicClient(BaseSourceClient):
    supports_json_schema = True

    def __init__(self, source: dict, *, call_logger=None, tokens_per_second=None, sdk=None):
        self.source = normalize(source)
        self.source_type = "anthropic"
        self.base_url = (self.source.get("base_url") or "").rstrip("/")
        self.call_logger = call_logger
        if tokens_per_second:
            self.tokens_per_second = float(tokens_per_second)
        self._sdk = sdk or import_sdk()
        self._client = None
        self._output_config_ok = True

    # ------------------------------------------------------------------ sdk client
    def sdk_client(self):
        if self._client is None:
            kw = {"timeout": self.timeout}
            key = resolve_api_key(self.source)
            if key:
                kw["api_key"] = key
            if self.base_url and self.base_url != "https://api.anthropic.com":
                kw["base_url"] = self.base_url
            try:
                self._client = self._sdk.Anthropic(**kw)
            except (self._sdk.AnthropicError, TypeError) as e:   # e.g. no credentials at all
                raise _missing_key(e) from e
        return self._client

    def close(self):
        c, self._client = self._client, None
        if c is not None:
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ errors
    def _err(self, e) -> LLMError:
        sdk = self._sdk
        status = getattr(e, "status_code", None)
        detail = str(getattr(e, "message", "") or e)[:300]
        low = detail.lower()
        if isinstance(e, sdk.APITimeoutError):
            return make_error(f"等了 {self.timeout:.0f} 秒還沒好（可以在「進階」把逾時調長）",
                              kind_hint="timeout", code="client_timeout", timeout_cause="our_timeout")
        if isinstance(e, sdk.APIConnectionError):
            return make_error(f"連不上 {self.base_url or 'Anthropic'}：請確認這台電腦連得上網路（公司網路可能擋住了）",
                              kind_hint="offline", code="connection_refused")
        if isinstance(e, sdk.AuthenticationError):
            return make_error(f"API 金鑰不對或已失效（HTTP {status}）：{detail}", kind_hint="auth",
                              code="invalid_api_key", status=status)
        if isinstance(e, sdk.PermissionDeniedError):
            return make_error(f"這把金鑰不能用這個功能或模型（HTTP {status}）：{detail}", kind_hint="auth",
                              code="permission_denied", status=status)
        if isinstance(e, sdk.NotFoundError):
            return make_error(f"Claude 沒有這個模型（HTTP {status}）：{detail}", kind_hint="bad_request",
                              code="model_not_found", status=status)
        if isinstance(e, sdk.RateLimitError):
            retry = _retry_after(e)
            return make_error(f"{rate_message(retry)}（HTTP {status}）：{detail}", kind_hint="rate",
                              code="rate_limit_exceeded", status=status, retry_after=retry)
        if isinstance(e, sdk.APIStatusError):
            if status == 400 and ("credit balance" in low or "billing" in low):
                return make_error(f"Claude 帳號的餘額不夠，請到 Claude Console 的 Billing 儲值（HTTP 400）：{detail}",
                                  kind_hint="quota", code="insufficient_quota", status=status)
            if status == 400 and ("prompt is too long" in low or "context" in low and "exceed" in low):
                return make_error(f"輸入太長（HTTP 400）：{detail}", kind_hint="bad_request",
                                  code="context_length_exceeded", status=status)
            if status == 400 and "model" in low and ("not found" in low or "invalid" in low):
                return make_error(f"Claude 沒有這個模型（HTTP 400）：{detail}", kind_hint="bad_request",
                                  code="model_not_found", status=status)
            if status is not None and status >= 500:
                return make_error(f"Claude 那邊出錯或太忙（HTTP {status}），等一下再試：{detail}",
                                  kind_hint="server", code="overloaded_error" if status == 529 else "api_error",
                                  status=status)
            return make_error(f"{KIND_ADVICE['bad_request']}（HTTP {status}）：{detail}", kind_hint="bad_request",
                              code="invalid_request_error", status=status)
        return make_error(f"Claude 呼叫失敗：{detail}", kind_hint="unknown", code="request_failed")

    # ------------------------------------------------------------------ BaseSourceClient
    def _chat_once(self, messages, temperature, max_tokens):
        del temperature  # rejected by current Claude models
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system") or None
        msgs = [{"role": m["role"], "content": m["content"]} for m in messages if m["role"] != "system"]
        kw = {"model": self.model or "claude-opus-5-5", "max_tokens": int(max_tokens), "messages": msgs}
        if system:
            kw["system"] = system
        output_config = {"effort": CLASSIFY_EFFORT}
        if self._json_schema:
            output_config["format"] = {"type": "json_schema", "schema": self._json_schema}
        client = self.sdk_client()
        t0 = time.monotonic()
        try:
            if self._output_config_ok:
                try:
                    resp = client.messages.create(output_config=output_config, **kw)
                except self._sdk.BadRequestError as e:
                    low = str(getattr(e, "message", "") or e).lower()
                    if not any(w in low for w in ("output_config", "effort", "format", "schema")):
                        raise
                    self._output_config_ok = False      # older model: plain request from now on
                    resp = client.messages.create(**kw)
            else:
                resp = client.messages.create(**kw)
        except self._sdk.AnthropicError as e:
            raise self._err(e) from e
        except TypeError as e:   # the SDK found no key / ant login at all
            raise _missing_key(e) from e
        seconds = time.monotonic() - t0
        if getattr(resp, "stop_reason", None) == "refusal":
            details = getattr(resp, "stop_details", None)
            cat = getattr(details, "category", None) if details else None
            raise make_error("模型拒絕回答這一題（安全規則）" + (f"，類別：{cat}" if cat else ""),
                             kind_hint="unknown", code="refusal")
        text = "".join(getattr(b, "text", "") or "" for b in (resp.content or [])
                       if getattr(b, "type", "") == "text")
        usage = getattr(resp, "usage", None)
        finish = {"end_turn": "stop", "max_tokens": "length", "stop_sequence": "stop"}.get(
            getattr(resp, "stop_reason", None) or "", getattr(resp, "stop_reason", None))
        return ChatResult(content=text, finish_reason=finish,
                          prompt_tokens=getattr(usage, "input_tokens", None) if usage else None,
                          completion_tokens=getattr(usage, "output_tokens", None) if usage else None,
                          seconds=seconds)

    def list_models(self):
        try:
            out = []
            for m in self.sdk_client().models.list():
                d = {"id": m.id, "display_name": getattr(m, "display_name", "") or ""}
                ctx = getattr(m, "max_input_tokens", None)
                d["context_length"] = ctx if isinstance(ctx, int) else None
                out.append(d)
            return out
        except self._sdk.AnthropicError as e:
            raise self._err(e) from e
        except TypeError as e:
            raise _missing_key(e) from e


def _missing_key(e) -> LLMError:
    if "authentication" not in str(e).lower():
        return make_error(f"Claude 呼叫失敗：{e}", kind_hint="unknown", code="request_failed")
    return make_error("還沒有填 API 金鑰（也找不到 ANTHROPIC_API_KEY 或 ant auth login 的登入）",
                      kind_hint="auth", code="missing_key")


def _retry_after(e):
    try:
        v = e.response.headers.get("retry-after")
        return float(v) if v not in (None, "") else None
    except (AttributeError, TypeError, ValueError):
        return None
