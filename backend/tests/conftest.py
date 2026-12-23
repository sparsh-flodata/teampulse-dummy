"""Tests never leave this computer: no AI provider, LangSmith or Google call can cost money or send data.

This runs before any test module, so these values win over .env (load_dotenv keeps what is already set). A connection to
another host is refused, and the hosts that were tried are listed at the end of the run.
"""
import os
import socket
from collections import Counter

for _name in ('AI_BASE_URL', 'AI_API_KEY', 'TRANSCRIBE_BASE_URL', 'TRANSCRIBE_API_KEY', 'TALENT_MODEL_URL', 'TALENT_MODEL_TOKEN'):
    os.environ[_name] = ''
os.environ['LANGSMITH_TRACING'] = os.environ['LANGCHAIN_TRACING_V2'] = 'false'
os.environ['DATABASE_URL'] = 'sqlite://'

LOCAL = {'localhost', '127.0.0.1', '::1', '0.0.0.0', '', None}
blocked = Counter()
_getaddrinfo, _connect = socket.getaddrinfo, socket.socket.connect


def _name_of(host):
    return host.decode(errors='replace') if isinstance(host, bytes) else host


def _guarded_getaddrinfo(host, *args, **kwargs):
    if _name_of(host) not in LOCAL:
        blocked[_name_of(host)] += 1
        raise socket.gaierror(f'Tests may not reach {_name_of(host)}.')
    return _getaddrinfo(host, *args, **kwargs)


def _guarded_connect(self, address):
    if isinstance(address, tuple) and _name_of(address[0]) not in LOCAL:
        blocked[_name_of(address[0])] += 1
        raise ConnectionRefusedError(f'Tests may not reach {_name_of(address[0])}.')
    return _connect(self, address)


socket.getaddrinfo, socket.socket.connect = _guarded_getaddrinfo, _guarded_connect


def pytest_terminal_summary(terminalreporter):
    tried = ', '.join(f'{host} ({count})' for host, count in blocked.most_common()) or 'none'
    terminalreporter.write_line(f'Outside connections attempted and blocked: {tried}')
