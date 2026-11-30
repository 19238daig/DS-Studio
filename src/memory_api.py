"""Authenticated four-layer memory views and explicit fact changes."""
from datetime import date, datetime

from src.agentic_memory import FactChange, MemoryPolicy


def register_memory(app, store, prefix):
    @app.get(prefix + '/memory/v2')
    def memory_overview(valid_on: date | None = None, known_at: datetime | None = None):
        policy = MemoryPolicy(store)
        view = policy.overview(valid_on, known_at)
        view['summaries'] = [
            {k: item[k] for k in ('event_id', 'task_id', 'session_id', 'category', 'recorded_at', 'status')}
            for item in policy.history(limit=8)]
        return view

    @app.post(prefix + '/memory/v2/facts')
    def change_fact(change: FactChange):
        return MemoryPolicy(store).remember(change, {'channel': 'workbench', 'action': 'confirmed_edit'})

    @app.post(prefix + '/memory/v2/rebuild')
    def rebuild():
        return MemoryPolicy(store).rebuild_history()
