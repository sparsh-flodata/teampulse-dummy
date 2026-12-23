"""LangSmith tracing of the chatbot: one trace per chat turn, the graph and the provider call nested in it,
per-person thread metadata, and nothing secret or unserializable sent."""
import asyncio
import json
import httpx
from langsmith import Client, tracing_context
from test_workflows import ctx  # noqa: F401  (fixture)
from backend.app.core import llm, tracing
from backend.app.models import Employee
from backend.app.services import proactive

KEY = 'sk-test-secret-key'


class Recorder(Client):
    """A LangSmith client that keeps runs in memory instead of sending them."""

    def __init__(self):
        super().__init__(api_key='ls-test', api_url='http://127.0.0.1:9', auto_batch_tracing=False)
        self.recorded = {}

    def create_run(self, name, inputs, run_type, **kwargs):
        run_id = str(kwargs['id'])
        self.recorded[run_id] = {**self.recorded.get(run_id, {}), 'name': name, 'inputs': inputs, 'run_type': run_type,
                                 **kwargs, 'id': run_id}

    def update_run(self, run_id, **kwargs):
        self.recorded.setdefault(str(run_id), {}).update({k: v for k, v in kwargs.items() if v is not None})

    def named(self, name):
        return [r for r in self.recorded.values() if r.get('name') == name]

    def ancestors(self, run):
        names = []
        while run.get('parent_run_id'):
            run = self.recorded[str(run['parent_run_id'])]
            names.append(run['name'])
        return names


def provider(monkeypatch, content):
    monkeypatch.setenv('AI_BASE_URL', 'https://llm.example.test/v1')
    monkeypatch.setenv('AI_MODEL', 'test-model')
    monkeypatch.setenv('AI_API_KEY', KEY)
    real = httpx.AsyncClient
    body = {'choices': [{'message': {'content': json.dumps(content)}}],
            'usage': {'prompt_tokens': 120, 'completion_tokens': 8, 'total_tokens': 128}}
    monkeypatch.setattr(llm.httpx, 'AsyncClient',
                        lambda **kw: real(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body)), **kw))


def test_tracing_is_off_without_a_key(monkeypatch):
    for name in ('LANGSMITH_TRACING', 'LANGCHAIN_TRACING_V2', 'LANGSMITH_API_KEY', 'LANGCHAIN_API_KEY'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('LANGSMITH_TRACING', 'true')
    assert not tracing.enabled()
    monkeypatch.setenv('LANGSMITH_API_KEY', 'ls-key')
    assert tracing.enabled() and 'on' in tracing.describe()


def test_llm_call_is_an_llm_run_without_the_api_key(monkeypatch):
    provider(monkeypatch, {'reply': 'ok'})
    rec = Recorder()
    with tracing_context(enabled=True, client=rec, project_name='test'):
        text = asyncio.run(llm.chat_json([{'role': 'user', 'content': 'hi'}], name='checkin_extract', temperature=0))
    assert json.loads(text) == {'reply': 'ok'}
    [run] = rec.named('checkin_extract')
    assert run['run_type'] == 'llm'
    assert run['inputs']['messages'] == [{'role': 'user', 'content': 'hi'}] and run['inputs']['temperature'] == 0
    assert run['outputs']['usage_metadata'] == {'input_tokens': 120, 'output_tokens': 8, 'total_tokens': 128}
    assert run['extra']['metadata']['ls_model_name'] == 'test-model'
    assert KEY not in json.dumps(rec.recorded, default=str)


def test_a_chat_turn_is_one_trace_in_the_persons_thread(ctx, monkeypatch):
    _, sessions = ctx
    provider(monkeypatch, {'reply': 'You have two commitments due this week.'})
    rec = Recorder()
    with sessions() as db:
        employee = db.get(Employee, 3)
        with tracing_context(enabled=True, client=rec, project_name='test'):
            result = asyncio.run(proactive.handle_inbound(db, employee, 'Summarize my commitments for this week', 'in_app'))
    assert result['agent'] == 'Language model' and result['mode'] == 'connected'

    [turn] = rec.named('chat_turn')
    assert turn['inputs']['text'] == 'Summarize my commitments for this week' and 'db' not in turn['inputs']
    assert 'employee' not in turn['inputs']
    meta = turn['extra']['metadata']
    assert meta['thread_id'] == f'employee-{employee.id}' and meta['channel'] == 'in_app' and 'name' not in meta
    assert turn['outputs']['agent'] == 'Language model'

    [graph] = rec.named('assistant_graph')
    [model] = rec.named('assistant_model')
    assert not turn.get('parent_run_id') and str(graph['parent_run_id']) == turn['id']
    assert rec.ancestors(model) == ['model', 'assistant_graph', 'chat_turn']
    assert str(graph['trace_id']) == str(model['trace_id']) == turn['id']
    assert model['run_type'] == 'llm' and model['outputs']['usage_metadata']['total_tokens'] == 128
    assert {r['name'] for r in rec.recorded.values()} >= {'gather_context', 'route', 'model', 'validate', 'policy'}
    dumped = json.dumps(rec.recorded, default=str)
    assert KEY not in dumped and 'Session object' not in dumped


def test_openai_voice_model_default_and_llm_settings_strip(monkeypatch):
    from backend.app.services import voice
    monkeypatch.setenv('AI_BASE_URL', ' https://api.openai.com/v1 ')
    monkeypatch.setenv('AI_MODEL', ' gpt-4o-mini ')
    monkeypatch.setenv('AI_API_KEY', ' sk-test ')
    monkeypatch.delenv('TRANSCRIBE_BASE_URL', raising=False)
    monkeypatch.delenv('TRANSCRIBE_MODEL', raising=False)
    assert llm.settings() == ('https://api.openai.com/v1', 'gpt-4o-mini', 'sk-test')
    assert voice.model() == 'whisper-1'
    monkeypatch.setenv('AI_BASE_URL', 'https://api.groq.com/openai/v1')
    assert voice.model() == 'whisper-large-v3-turbo'
    monkeypatch.setenv('TRANSCRIBE_MODEL', 'gpt-4o-mini-transcribe')
    assert voice.model() == 'gpt-4o-mini-transcribe'
