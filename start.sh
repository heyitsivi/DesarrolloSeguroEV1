#!/usr/bin/env bash
set -euo pipefail

if [ "${DJANGO_ENV:-}" != "production" ]; then
    echo "Production environment required" >&2
    exit 1
fi

python -m portal_empleado.database_gate runtime

exec python -m gunicorn portal_empleado.wsgi:application --bind "0.0.0.0:${PORT:?PORT required}" --workers 1 --threads 2 --timeout 60
