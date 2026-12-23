"""The company knowledge base (docs/KNOWLEDGE_BASE_PLAN.md).

    recording.py   who may ask to record a group space, the administrator's decision, stopping, and the Google
                   subscription that follows the decision (created, renewed, deleted by jobs.py)
    capture.py     what Pub/Sub delivers: messages stored once, edits, deletes, who sent them, retention
    chat.py        the Google Chat side: commands in a space, approval cards, buttons
    jobs.py        the workflow tick's share: subscriptions, retention, reminders, member lists

Built so far: steps 1–2 (capture). Summaries into events, answers and search are steps 3–5.
"""
