"""Request-local identity delegation owned exclusively by the ERP mutation broker."""
from contextlib import contextmanager
from contextvars import ContextVar

_actor = ContextVar('erp_write_delegated_actor', default=None)
_source = ContextVar('erp_write_delegated_source', default=None)


def delegated_actor():
    """Return a broker-verified identity only while dispatching its selected ERP view."""
    return _actor.get()


@contextmanager
def delegate(actor, source=None):
    """Scope the verified identity to one original, decorated ERP route invocation."""
    token = _actor.set(actor)
    source_token = _source.set(source)
    try:
        yield
    finally:
        _source.reset(source_token)
        _actor.reset(token)


def delegated_source():
    """Return the immutable prepared instruction only during its original business route invocation."""
    return _source.get()


def delegated_role(role):
    """The designated server principal owns business roles only inside its broker invocation."""
    actor = delegated_actor()
    return actor['email'] if actor and actor.get('principal') == 'david' and role in actor['roles'] else None
