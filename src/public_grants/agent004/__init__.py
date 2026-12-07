"""AGENT-004 y sus interfaces conversacionales operativas."""
from importlib import import_module
__all__=['chat','run_turn']

def __getattr__(name):
    if name=='chat':
        return getattr(import_module('.service',__name__),'chat')
    if name=='run_turn':
        from .operational import run_turn
        return run_turn
    raise AttributeError(name)
