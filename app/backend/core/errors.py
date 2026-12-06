from rest_framework.exceptions import APIException
from rest_framework.views import exception_handler


class Conflict(APIException):
    status_code = 409
    default_detail = 'Состояние изменилось. Обновите страницу.'
    default_code = 'state_conflict'


def api_exception_handler(exc, context):
    response = exception_handler(exc, context)
    if response is not None:
        data = response.data
        if isinstance(data, dict) and 'detail' in data:
            message = str(data['detail'])
            fields = {}
        else:
            fields = data
            messages = []
            if isinstance(data, dict):
                for key, value in data.items():
                    messages.append(f'{key}: ' + ', '.join(map(str, value)) if isinstance(value, list) else str(value))
            message = '; '.join(messages) or 'Проверьте введённые данные.'
        response.data = {'error': {'message': message, 'fields': fields, 'request_id': getattr(context['request'], 'request_id', '')}}
    return response
