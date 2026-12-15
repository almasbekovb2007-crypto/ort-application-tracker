#!/bin/sh
set -eu
python manage.py migrate --noinput
python manage.py seed
exec gunicorn config.wsgi:application --bind 0.0.0.0:8000 \
    --workers "${WEB_WORKERS:-2}" --threads "${WEB_THREADS:-1}" \
    --timeout 45 --access-logfile - --error-logfile -
