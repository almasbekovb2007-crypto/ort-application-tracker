from uuid import uuid4


class RequestIdMiddleware:
    def __init__(self, get_response): self.get_response = get_response
    def __call__(self, request):
        request.request_id = str(uuid4())
        response = self.get_response(request)
        response['X-Request-ID'] = request.request_id
        response['Cache-Control'] = 'no-store'
        return response


class AdminWorkspaceMiddleware:
    """Expose a session-selected workspace only for the prepared demo admin."""
    def __init__(self, get_response): self.get_response = get_response
    def __call__(self, request):
        user = getattr(request, 'user', None)
        if user is not None and user.is_authenticated and not user.is_blocked:
            active = user.role.name
            if active == 'admin':
                selected = request.session.get('admin_workspace_role')
                if selected in ('center', 'student') and user.can_switch_workspace:
                    active = selected
            user._workspace_role = active
        return self.get_response(request)
