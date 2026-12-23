"""Evaluate the knowledge base summarizer (services/knowledge/summarize.py) on dataset.json.

    python backend/tests/kb_eval/run_eval.py --live             ask the configured model (AI_* in .env) and score it
    python backend/tests/kb_eval/run_eval.py --perfect          score the expected events themselves (checks the scorer)
    python backend/tests/kb_eval/run_eval.py --push-langsmith   upload the examples as a LangSmith dataset

The model gets exactly the production prompt (summarize.render_prompt) and its answer goes through the production
validator (summarize.validate) before scoring, so what is scored is what would be stored.

An expected event matches a predicted one when kind and actor are equal, the task and superseded event are equal
where the expectation names them, every expected mention is present, and every keyword appears in the text.
Run it whenever the summarizer prompt or model changes. --live costs one model call per example.
"""
import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def load() -> list[dict]:
    data = json.loads((HERE / 'dataset.json').read_text(encoding='utf-8'))
    shared = data['context']
    out = []
    for x in data['examples']:
        out.append(x | {'people': {int(k): v for k, v in shared['people'].items()},
                        'projects': {int(k): v for k, v in shared['projects'].items()},
                        'tasks': {int(k): (v[0], v[1]) for k, v in shared['tasks'].items()},
                        'open': {int(k): (v[0], v[1]) for k, v in x.get('open_events', {}).items()}})
    return out


def _ctx(x: dict) -> dict:
    return {'people': x['people'], 'projects': x['projects'], 'tasks': x['tasks'], 'open': x['open'],
            'space_project': x.get('space_project')}


def _messages(x: dict) -> list[SimpleNamespace]:
    return [SimpleNamespace(id=m['id'], sender_employee_id=m['sender'], sent_at=datetime.fromisoformat(m['time']),
                            text=m['text'], thread_key=m.get('thread', '')) for m in x['messages']]


def prompt(x: dict) -> list[dict]:
    from backend.app.services.knowledge import summarize
    lines = []
    for m in x['messages']:
        who = f'{x["people"][m["sender"]]} (employee {m["sender"]})' if m['sender'] else f'{m.get("sender_name") or "Someone"} (outside TeamPulse)'
        lines.append(summarize.line(m['id'], who, datetime.fromisoformat(m['time']), m['text']))
    return summarize.render_prompt(x['space'], _ctx(x), lines)


def perfect_predictions(dataset: list[dict]) -> dict:
    """The expected events as a model answer (checks the scorer and the validator agree)."""
    return {x['id']: {'events': [{
        'kind': e['kind'], 'actor_employee_id': e.get('actor'), 'project_id': None, 'work_item_id': e.get('work_item_id'),
        'text': ' '.join(e.get('keywords') or ['Event']) + '.', 'confidence': 1.0, 'source_message_ids': e['sources'],
        'supersedes': e.get('supersedes'), 'mentioned_employee_ids': e.get('mentioned', [])} for e in x['expected']]} for x in dataset}


def _matches(expected: dict, got: dict) -> bool:
    if got['kind'] != expected['kind'] or got['actor'] != expected.get('actor'):
        return False
    if 'work_item_id' in expected and got['work_item_id'] != expected['work_item_id']:
        return False
    if 'supersedes' in expected and got['supersedes'] != expected['supersedes']:
        return False
    if not set(expected.get('mentioned', [])) <= set(got['mentioned']):
        return False
    return all(k.lower() in got['text'].lower() for k in expected.get('keywords', []))


def evaluate(dataset: list[dict], predictions: dict) -> dict:
    """Precision and recall over all examples, plus what went wrong where."""
    from backend.app.services.knowledge import summarize
    tp = predicted = expected = 0
    report = []
    for x in dataset:
        got = summarize.validate(predictions.get(x['id']) or {'events': []}, _messages(x), _ctx(x))
        used, hits = set(), 0
        for e in x['expected']:
            match = next((i for i, g in enumerate(got) if i not in used and _matches(e, g)), None)
            if match is not None:
                used.add(match)
                hits += 1
        tp, predicted, expected = tp + hits, predicted + len(got), expected + len(x['expected'])
        if hits != len(x['expected']) or len(got) != hits:
            report.append({'id': x['id'], 'missed': len(x['expected']) - hits, 'extra': len(got) - hits,
                           'got': [{k: g[k] for k in ('kind', 'actor', 'work_item_id', 'supersedes', 'text')} for g in got]})
    return {'precision': round(tp / predicted, 3) if predicted else 1.0, 'recall': round(tp / expected, 3) if expected else 1.0,
            'examples': len(dataset), 'problems': report}


async def _live(dataset: list[dict]) -> dict:
    from backend.app.core import llm
    from backend.app.services.knowledge import summarize
    if not llm.configured():
        raise SystemExit('No model configured (AI_BASE_URL, AI_MODEL, AI_API_KEY).')
    out = {}
    for x in dataset:
        try:
            out[x['id']] = await summarize._ask(prompt(x))
        except summarize.ModelFailed as exc:
            print(f'{x["id"]}: model failed ({exc})')
            out[x['id']] = {'events': []}
    return out


def push_langsmith(dataset: list[dict]) -> None:
    from langsmith import Client
    client = Client()
    name = 'teampulse-kb-summarize'
    existing = next(iter(client.list_datasets(dataset_name=name)), None)
    ds = existing or client.create_dataset(name, description='Knowledge base summarizer: conversations and expected events.')
    client.create_examples(dataset_id=ds.id, inputs=[{'id': x['id'], 'messages': prompt(x)} for x in dataset],
                           outputs=[{'expected': x['expected']} for x in dataset])
    print(f'Uploaded {len(dataset)} examples to LangSmith dataset "{name}".')


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--perfect', action='store_true')
    parser.add_argument('--push-langsmith', action='store_true')
    args = parser.parse_args(argv)
    dataset = load()
    if args.push_langsmith:
        push_langsmith(dataset)
    if args.live:
        print(json.dumps(evaluate(dataset, asyncio.run(_live(dataset))), indent=2))
    elif args.perfect or not args.push_langsmith:
        print(json.dumps(evaluate(dataset, perfect_predictions(dataset)), indent=2))


if __name__ == '__main__':
    main()
