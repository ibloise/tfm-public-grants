"""AGENT-002; las interfaces históricas se importan de forma diferida."""
from importlib import import_module
__all__=['EvaluationController','evaluate_call','resume_evaluation','investigate']

def __getattr__(name):
    if name=='EvaluationController':
        from .evaluator import EvaluationController
        return EvaluationController
    if name in {'evaluate_call','resume_evaluation'}:
        return getattr(import_module('.service',__name__),name)
    if name=='investigate':
        from .operational import investigate
        return investigate
    raise AttributeError(name)
