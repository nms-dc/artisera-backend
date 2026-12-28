from contextlib import contextmanager
from contextvars import ContextVar

_current_request = ContextVar("audit_current_request", default=None)
_current_note = ContextVar("audit_current_note", default="")


def current_user():
    """The signed-in user of the request being handled, or None (jobs, public API)."""
    request = _current_request.get()
    user = getattr(request, "user", None)
    return (
        user if user is not None and getattr(user, "is_authenticated", False) else None
    )


def current_note():
    return _current_note.get()


@contextmanager
def audit_note(text):
    """with audit_note("Merged from INQ-00040"): customer.save()
    The note is attached to the history entry of that save."""
    token = _current_note.set(text[:255])
    try:
        yield
    finally:
        _current_note.reset(token)


class CurrentRequestMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = _current_request.set(request)
        try:
            return self.get_response(request)
        finally:
            _current_request.reset(token)
