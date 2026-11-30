"""Chat Completions adapter with optional multi-provider fallback.

build_model returns a ChatOpenAI (primary). When Settings.llm_fallbacks lists
extra providers, the primary is wrapped in FallbackModel so a transient failure
(timeout/429/5xx) fails over to the next provider instead of killing the task.
The primary model name is preserved for usage/cost accounting; fallback
providers serve the SAME model name where possible.
"""
from __future__ import annotations

import json
from contextvars import ContextVar
from typing import Any

from langchain_openai import ChatOpenAI
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.outputs import ChatGeneration, ChatResult
from src.config import Settings

# Scoped by the application call middleware; inherited safely by async calls,
# and explicitly copied into each workflow node thread.
fallback_attempt_hook = ContextVar('ds_fallback_attempt_hook', default=None)


def _before_provider(position, provider):
    hook = fallback_attempt_hook.get()
    if position and hook is not None:
        hook(position, getattr(provider, 'model_name', ''))

# Transient failures worth failing over to another provider. Non-transient
# errors (invalid key on every provider, malformed request) still surface.
_TRANSIENT_MARKERS = (
    'timed out', 'timeout', 'connection error', 'connection reset', 'apiconnection',
    'rate limit', 'ratelimit', 'error code: 429', 'error code: 500', 'error code: 502',
    'error code: 503', 'error code: 504', 'internal server error', 'service unavailable',
    'overloaded', 'temporarily unavailable', 'bad gateway',
)


def _transient(exc: BaseException) -> bool:
    low = str(exc).lower()
    return any(marker in low for marker in _TRANSIENT_MARKERS)


def _chat_openai(settings: Settings, role: str, base_url: str | None = None, api_key=None, model=None, *, overrides=None):
    from src.roles.registry import role_spec
    prefix = role_spec(role).model_prefix
    extra = {'enable_thinking': getattr(settings, prefix + '_enable_thinking')}
    if prefix == 'analyst' and extra['enable_thinking']:
        extra['thinking_budget'] = settings.analyst_thinking_budget
    configured_model = getattr(settings, role + '_model', '') or getattr(settings, prefix + '_model')
    options = dict(model=model or configured_model, api_key=api_key or settings.api_key,
                      base_url=base_url or settings.base_url, use_responses_api=False,
                      max_tokens=getattr(settings, role + '_max_output_tokens', getattr(settings, prefix + '_max_output_tokens')),
                      extra_body=extra, timeout=settings.model_timeout_seconds,
                      max_retries=0, temperature=getattr(settings, prefix + '_temperature'),
                      streaming=getattr(settings, 'model_streaming_enabled', False),
                      stream_usage=True if getattr(settings, 'model_streaming_enabled', False) else None)
    return ChatOpenAI(**{**options, **(overrides or {})})


def _fallback_providers(settings: Settings) -> list[dict]:
    raw = getattr(settings, 'llm_fallbacks', '') or ''
    if not raw.strip():
        return []
    try:
        providers = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if not isinstance(providers, list):
        return []
    result = []
    for provider in providers:
        if isinstance(provider, dict) and provider.get('base_url'):
            result.append(provider)
    return result


class FallbackModel(BaseChatModel):
    """Delegates to a list of ChatOpenAI models, failing over on transient errors.

    Keeps the ChatModel surface (bind_tools/invoke/stream/...) so deepagents can
    bind tools before any call. The primary model's name is the reported name.
    """

    providers: list[Any]

    def __init__(self, providers, **kwargs):
        if not providers:
            raise ValueError('FallbackModel needs at least one provider')
        super().__init__(providers=list(providers), **kwargs)

    @property
    def _llm_type(self):
        return 'ds-provider-fallback'

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        message = self.invoke(messages, stop=stop, **kwargs)
        return ChatResult(generations=[ChatGeneration(message=message)])

    @property
    def model_name(self):
        return getattr(self.providers[0], 'model_name', None)

    def _attempt(self, name, args, kwargs):
        last: BaseException | None = None
        for position, provider in enumerate(self.providers):
            _before_provider(position, provider)
            try:
                return getattr(provider, name)(*args, **kwargs)
            except Exception as exc:
                if not _transient(exc):
                    raise
                last = exc
        raise last  # type: ignore[misc]

    def bind_tools(self, tools, **kwargs):
        return FallbackModel([provider.bind_tools(tools, **kwargs) for provider in self.providers])

    def invoke(self, *args, **kwargs):
        return self._attempt('invoke', args, kwargs)

    async def ainvoke(self, *args, **kwargs):
        for pos, provider in enumerate(self.providers):
            _before_provider(pos, provider)
            try:
                return await provider.ainvoke(*args, **kwargs)
            except Exception as exc:
                if not _transient(exc) or pos == len(self.providers) - 1:
                    raise

    def stream(self, *args, **kwargs):
        for pos, provider in enumerate(self.providers):
            _before_provider(pos, provider)
            emitted = False
            try:
                for chunk in provider.stream(*args, **kwargs):
                    emitted = True
                    yield chunk
                return
            except Exception as exc:
                # Never concatenate tool arguments or text from two attempts.
                if emitted or not _transient(exc) or pos == len(self.providers) - 1:
                    raise

    async def astream(self, *args, **kwargs):
        for pos, provider in enumerate(self.providers):
            _before_provider(pos, provider)
            emitted = False
            try:
                async for chunk in provider.astream(*args, **kwargs):
                    emitted = True
                    yield chunk
                return
            except Exception as exc:
                if emitted or not _transient(exc) or pos == len(self.providers) - 1:
                    raise


def build_model(settings: Settings, role: str):
    primary = _chat_openai(settings, role)
    fallbacks = [_chat_openai(settings, role, base_url=p['base_url'],
                              api_key=p.get('api_key') or settings.api_key.get_secret_value(),
                              model=(p.get('models') or {}).get(role))
                 for p in _fallback_providers(settings)]
    return FallbackModel([primary, *fallbacks]) if fallbacks else primary


def build_source_router(settings: Settings):
    # One network attempt, without tools, streaming or provider fallback.
    return _chat_openai(settings, 'main', overrides={
        'streaming': False, 'stream_usage': False, 'max_tokens': 160,
        'extra_body': {'enable_thinking': False}, 'temperature': 0,
        'timeout': settings.auto_source_router_timeout_seconds,
    })
