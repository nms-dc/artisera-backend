from contextvars import ContextVar

_current_request = ContextVar("audit_current_request", default=None)


def current_user():
    """The signed-in user of the request being handled, or None (jobs, public API)."""
    request = _current_request.get()
    user = getattr(request, "user", None)
    return (
        user if user is not None and getattr(user, "is_authenticated", False) else None
    )


class CurrentRequestMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = _current_request.set(request)
        try:
            return self.get_response(request)
        finally:
            _current_request.reset(token)
