#!/usr/bin/env bash
set -euo pipefail

if [ "${DJANGO_ENV:-}" != "production" ]; then
    echo "Production environment required" >&2
    exit 1
fi

python -m pip install -r requirements.txt
python -m pip check
python manage.py check --deploy --fail-level ERROR
python manage.py collectstatic --noinput
python manage.py migrate --noinput
