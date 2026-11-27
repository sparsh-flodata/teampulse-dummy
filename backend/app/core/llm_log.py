"""Plain log of every LLM request and response, with the full text.

Written to <LOG_DIR>/llm.log (default /app/data/logs/llm.log in the container, which is ./data/logs on your PC).
Each call gets a short id, so the request, its response and any error can be matched.
The file contains team task names and messages: keep it private.
"""
import logging
import os
from pathlib import Path

LOG_DIR = Path(os.getenv('LOG_DIR', '/app/data/logs'))
_logger = None


def _log():
    global _logger
    if _logger is None:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        _logger = logging.getLogger('teampulse.llm')
        formatter = logging.Formatter('%(asctime)s  %(message)s')
        file_handler = logging.FileHandler(LOG_DIR / 'llm.log', encoding='utf-8')
        file_handler.setFormatter(formatter)
        console = logging.StreamHandler()  # shows in `docker compose logs app`
        console.setFormatter(formatter)
        _logger.addHandler(file_handler)
        _logger.addHandler(console)
        _logger.setLevel(logging.INFO)
        _logger.propagate = False
    return _logger


def log_request(call_id: str, model: str, base: str, messages: list[dict]) -> None:
    parts = [f'📤 REQUEST {call_id} · model={model} · {base}']
    for m in messages:
        parts.append(f'  ── {m.get("role", "?")} ──\n{m.get("content", "")}')
    _log().info('\n'.join(parts))


def log_response(call_id: str, seconds: float, content: str) -> None:
    _log().info(f'📥 RESPONSE {call_id} · {seconds:.1f}s\n{content}')


def log_error(call_id: str, seconds: float, exc: Exception) -> None:
    status = getattr(getattr(exc, 'response', None), 'status_code', None)
    detail = f' · HTTP {status}' if status else ''
    _log().info(f'❌ ERROR {call_id} · {seconds:.1f}s · {type(exc).__name__}{detail}')
