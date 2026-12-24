# services/__init__.py
"""
Service layer — plug-in capabilities for the chat core.

Each service:
- Does one thing well
- Exposes a clean async interface
- Can run in-process or as a standalone HTTP service
"""

from importlib import import_module

__all__ = [
    # Search
    "SearchService",
    "SearchResult",
    "SearchResponse",
]

_EXPORT_MODULES = {
    **dict.fromkeys(('SearchService', 'SearchResult', 'SearchResponse'), 'search'),
}


def __getattr__(name):
    module = _EXPORT_MODULES.get(name)
    if module is None:
        raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
    value = getattr(import_module(f'.{module}', __name__), name)
    globals()[name] = value
    return value
