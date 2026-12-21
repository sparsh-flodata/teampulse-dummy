"""LangSmith tracing for the chatbot layer.

Off unless LANGSMITH_TRACING=true and LANGSMITH_API_KEY are set (.env, loaded by core.config). When on, each chat
message (in-app or Google Chat) is one trace:

    chat_turn                        proactive.handle_inbound; the steps below run only when the message reaches them
      ├─ expand_references           "#190" / "#ARI" -> full names
      ├─ command                     undo, help and other fixed commands
      ├─ manager_chat                projects, deadlines, pings, reminders answered from records
      ├─ status_report               status questions answered from records
      ├─ checkin_confirmation        yes/no on a pending confirmation
      ├─ checkin_reply               a reply to an open check-in
      │    └─ checkin_extract (llm)  the reply read by the model
      ├─ guardrails                  off-topic, prompt injection, rate limit
      └─ assistant_graph             the LangGraph run, one child per node (traced by LangGraph itself)
           └─ assistant_model (llm)  the provider call made by the model agent

Turns are grouped per person as LangSmith threads (metadata thread_id = employee-<id>). Traces carry the person's
messages, their work and team names and the model's replies, like data/logs/llm.log: keep the LangSmith project
private. LANGSMITH_HIDE_INPUTS / LANGSMITH_HIDE_OUTPUTS=true keep the text out and still send timings and errors.
API keys, ORM objects and database sessions are never sent.
"""
import logging
import os

from langsmith import get_current_run_tree, traceable  # noqa: F401  (re-exported for the chatbot modules)

log = logging.getLogger('teampulse.tracing')


def _env(name: str) -> str:
    return (os.getenv('LANGSMITH_' + name) or os.getenv('LANGCHAIN_' + name) or '').strip()


def enabled() -> bool:
    on = (_env('TRACING') or _env('TRACING_V2')).lower() == 'true'
    return on and bool(_env('API_KEY'))


def describe() -> str:
    if not enabled():
        return 'LangSmith tracing off'
    hidden = [part for part in ('inputs', 'outputs') if _env('HIDE_' + part.upper()).lower() == 'true']
    note = f'; {" and ".join(hidden)} hidden by LANGSMITH_HIDE_{"/".join(h.upper() for h in hidden)}, runs show no text' if hidden else ''
    return f'LangSmith tracing on (project {_env("PROJECT") or "default"}{note})'


def person(employee) -> dict:
    """Run metadata for one person: their id groups their turns into one LangSmith thread. No name or email."""
    return {'employee_id': employee.id, 'role': employee.role, 'thread_id': f'employee-{employee.id}'}


def safe(value, depth: int = 0):
    """JSON-like data as is; anything else (a session, an ORM row, a set of names) as a short label such as
    'AgentAction #42'. Reads only already-loaded attributes, so it never queries the database."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if depth < 5 and isinstance(value, (list, tuple)):
        return [safe(v, depth + 1) for v in value]
    if depth < 5 and isinstance(value, dict):
        return {str(k): safe(v, depth + 1) for k, v in value.items()}
    row_id = getattr(value, '__dict__', {}).get('id')
    return f'{type(value).__name__} #{row_id}' if isinstance(row_id, int) else type(value).__name__


def _safe_inputs(inputs: dict) -> dict:
    return {k: safe(v) for k, v in (inputs or {}).items()}


def _safe_outputs(result) -> dict:
    """process_outputs gets the function's return value as is: a reply string, None, a list or a dict."""
    return _safe_inputs(result) if isinstance(result, dict) else {'output': safe(result)}


def span(name: str, fn):
    """`fn` as a named step of the current trace, e.g. span('guardrails', guardrails.check_input)(employee, text, names).
    Records its arguments and result through `safe`. Works for sync and async functions; a no-op when not tracing."""
    return traceable(name=name, run_type='chain', process_inputs=_safe_inputs, process_outputs=_safe_outputs)(fn)


def annotate(**metadata) -> None:
    """Add metadata to the run in progress (e.g. which path answered). Does nothing when not tracing."""
    run = get_current_run_tree()
    if run is not None:
        run.metadata.update({k: v for k, v in metadata.items() if v is not None})


def flush() -> None:
    """Send queued runs before the process exits."""
    if not enabled():
        return
    try:
        from langchain_core.tracers.langchain import wait_for_all_tracers
        from langsmith.run_trees import get_cached_client
        wait_for_all_tracers()
        get_cached_client().flush()
    except Exception:  # tracing must never break shutdown
        log.warning('Could not flush LangSmith traces', exc_info=True)
