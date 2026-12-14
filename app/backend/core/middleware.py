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
            if user.role.name == 'admin':
                active = request.session.get('admin_workspace_role', 'admin')
                if active not in {'admin', 'center', 'student'}:
                    active = 'admin'
                demo_enabled = request.session.get('admin_workspace_demo', False)
                center = getattr(user, 'owned_center', None)
                if active in {'center', 'student'} and (
                    not demo_enabled or center is None or center.name != 'Демо-центр администратора'
                ):
                    active = 'admin'
            user._workspace_role = active
        return self.get_response(request)
