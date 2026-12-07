"""AGENT-003 con contratos documentales compartidos y servicios operativos."""
from importlib import import_module
__all__=['assess_eligibility','verify_evaluation','OperationalEligibilityService']

def __getattr__(name):
    if name in {'assess_eligibility','verify_evaluation'}:
        return getattr(import_module('.service',__name__),name)
    if name=='OperationalEligibilityService':
        from .operational import OperationalEligibilityService
        return OperationalEligibilityService
    raise AttributeError(name)
