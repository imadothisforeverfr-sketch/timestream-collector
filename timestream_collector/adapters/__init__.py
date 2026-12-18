from .external_adapter import ExternalAdapter
from .local_cv import LocalCV
from .manual_import import ManualImport

REGISTRY = {a.name: a for a in (ManualImport, LocalCV, ExternalAdapter)}
