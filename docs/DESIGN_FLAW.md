# Design flaw: regex intent recognition

## What's wrong
The chatbot decides what a message means with regex rules (`manager_chat.py`, `status_report.py`, `graph.py`). Every new phrasing needs a new pattern.

## Why it matters
- Phrasings slip through: "terra brief", "status of projects", "who is modi" all misrouted.
- Patterns collide: "who" triggered team briefings.
- The rule list only grows and becomes hard to maintain.

Executing actions (permissions, queries, pings, confirmations, cards) in code is correct and stays.

## How to fix
1. **Action registry:** define each action once: name, description, arguments, permission, handler.
2. **Fast path:** keep exact commands (`status`, `brief`, `help`, `#190`, `layout`) rule-based: instant, no tokens.
3. **AI router:** for everything else, the model picks an action and its arguments via tool calling (e.g. `project_status(project="terra")`). Code validates and executes.
4. **AI answers** only open questions, using data the code supplies.
5. Retire regex patterns as the router proves reliable.

Needs a model good at tool calling: `qwen2.5:7b` or an API model; 3B is too weak.
