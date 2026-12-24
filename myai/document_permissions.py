"""Turn-local document authority for the restricted assistant."""

from contextlib import contextmanager
from contextvars import ContextVar


_authority = ContextVar("myai_document_authority", default=None)


@contextmanager
def document_access(owner, check):
    """Bind the owner and a live privilege check to this assistant run."""
    token = _authority.set((owner, check))
    try:
        yield
    finally:
        _authority.reset(token)


def documents_allowed(owner=None):
    """Check current authority, failing closed on owner mismatch or errors.

    Unscoped callers retain the existing standalone behaviour. Product chat
    entry points must always establish a scope before starting an agent run.
    """
    authority = _authority.get()
    if authority is None:
        return True
    scope_owner, check = authority
    if owner is not None and owner != scope_owner:
        return False
    try:
        return check() is not False
    except Exception:
        return False
