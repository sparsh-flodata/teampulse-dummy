"""LangSmith tracing for the chatbot layer.

Off unless LANGSMITH_TRACING=true and LANGSMITH_API_KEY are set (.env, loaded by core.config). When on, each chat
message (in-app or Google Chat) is one trace:

    chat_turn                        proactive.handle_inbound: commands, records answers, check-in replies, guardrails
      ├─ checkin_extract (llm)       a reply to a check-in, read by the model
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
    return f'LangSmith tracing on (project {_env("PROJECT") or "default"})' if enabled() else 'LangSmith tracing off'


def person(employee) -> dict:
    """Run metadata for one person: their id groups their turns into one LangSmith thread. No name or email."""
    return {'employee_id': employee.id, 'role': employee.role, 'thread_id': f'employee-{employee.id}'}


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
