"""One chat-completions call to the configured provider (AI_BASE_URL / AI_MODEL / AI_API_KEY, OpenAI-compatible).

Shared by the assistant's model agent and the check-in reply reader, and traced in LangSmith as an LLM run
(see core.tracing). The API key is read here, never passed in, so it cannot reach a trace.
"""
import os
from urllib.parse import urlparse
import httpx
from backend.app.core.tracing import annotate, traceable


def settings() -> tuple[str, str, str]:
    return tuple(os.getenv(k, '').strip() for k in ('AI_BASE_URL', 'AI_MODEL', 'AI_API_KEY'))


def configured() -> bool:
    return all(settings())


def _trace_inputs(inputs: dict) -> dict:
    return {'messages': inputs.get('messages'), 'model': settings()[1], **(inputs.get('params') or {})}


def _trace_outputs(outputs: dict) -> dict:
    """The provider's response, plus token counts in the shape LangSmith reads."""
    usage = (outputs or {}).get('usage') or {}
    if not usage:
        return outputs
    return outputs | {'usage_metadata': {'input_tokens': usage.get('prompt_tokens', 0),
                                         'output_tokens': usage.get('completion_tokens', 0),
                                         'total_tokens': usage.get('total_tokens', 0)}}


@traceable(run_type='llm', name='chat_completion', process_inputs=_trace_inputs, process_outputs=_trace_outputs)
async def _chat_completion(messages: list[dict], params: dict | None = None) -> dict:
    base, model, key = settings()
    annotate(ls_provider=urlparse(base).hostname or 'unknown', ls_model_name=model, ls_model_type='chat')
    async with httpx.AsyncClient(timeout=float(os.getenv('AI_TIMEOUT_SECONDS', '60'))) as client:
        response = await client.post(base.rstrip('/') + '/chat/completions', headers={'Authorization': 'Bearer ' + key},
                                     json={'model': model, 'messages': messages, **(params or {})})
        response.raise_for_status()
        return response.json()


_default_temperature_only: set[str] = set()


def _report_usage(on_usage, data: dict) -> None:
    """Hand the provider's token counts to a caller that keeps them (the knowledge base's cost per space); never fails."""
    if on_usage:
        try:
            on_usage((data or {}).get('usage') or {})
        except Exception:  # bookkeeping must not break the answer
            import logging
            logging.getLogger('teampulse.llm').exception('Usage bookkeeping failed.')


async def chat_json(messages: list[dict], *, name: str, on_usage=None, **params) -> str:
    """The reply text of one JSON-mode completion. Raises httpx errors, KeyError/IndexError on a malformed response.
    `name` labels the run in LangSmith (e.g. assistant_model, checkin_extract). `on_usage(usage)` receives the
    provider's token counts ({'prompt_tokens', 'completion_tokens', ...}) after a successful call."""
    model = settings()[1]
    if model in _default_temperature_only:
        params.pop('temperature', None)
    call = lambda: _chat_completion(messages, {'response_format': {'type': 'json_object'}, **params}, langsmith_extra={'name': name})
    try:
        data = await call()
    except httpx.HTTPStatusError as exc:
        # Some models take only their default temperature and refuse the whole request: ask again without it, and remember.
        if 'temperature' not in params or exc.response.status_code != 400 or 'temperature' not in exc.response.text:
            raise
        _default_temperature_only.add(model)
        params.pop('temperature')
        data = await call()
    _report_usage(on_usage, data)  # paid for, whatever the reply looks like
    return data['choices'][0]['message']['content']


def _embed_inputs(inputs: dict) -> dict:
    texts = inputs.get('texts') or []
    return {'count': len(texts), 'model': inputs.get('model')}


@traceable(run_type='embedding', name='kb_embed', process_inputs=_embed_inputs, process_outputs=lambda out: {'count': len(out or [])})
def embed(texts: list[str], model: str, on_usage=None) -> list[list[float]]:
    """Vectors for `texts` from the configured provider's OpenAI-compatible /embeddings endpoint (AI_BASE_URL, AI_API_KEY).
    Blocking; raises httpx errors or KeyError/IndexError on a malformed response. Texts are not sent to the trace."""
    base, _, key = settings()
    response = httpx.post(base.rstrip('/') + '/embeddings', headers={'Authorization': 'Bearer ' + key},
                          json={'model': model, 'input': texts}, timeout=float(os.getenv('AI_TIMEOUT_SECONDS', '60')))
    response.raise_for_status()
    data = response.json()
    rows = sorted(data['data'], key=lambda r: r.get('index', 0))
    _report_usage(on_usage, data)
    return [r['embedding'] for r in rows]
