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
python - <<'PY'
import os
import django

try:
    os.environ.setdefault(
        "DJANGO_SETTINGS_MODULE", "portal_empleado.settings"
    )
    django.setup()

    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute('''
            SELECT current_database(), current_user,
                   s.ssl, s.version, s.cipher,
                   r.rolsuper, r.rolcreatedb,
                   r.rolcreaterole, r.rolbypassrls
            FROM pg_stat_ssl s
            JOIN pg_roles r ON r.rolname = current_user
            WHERE s.pid = pg_backend_pid()
        ''')
        row = cursor.fetchone()

    if not row:
        raise SystemExit("DB security metadata unavailable")

    database, user, tls, version, cipher, superuser, createdb, createrole, bypassrls = row

    if database != "ev4_prod" or user != "ev4_app":
        raise SystemExit("Unexpected database or role")

    if not tls or superuser:
        raise SystemExit("Database security gate failed")

    print("=== EV4 - DATABASE SECURITY ===")
    print("Database identity: OK")
    print("TLS active:", tls)
    print("TLS version:", version)
    print("Cipher:", cipher)
    print("Superuser:", superuser)
    print("Create databases:", createdb)
    print("Create roles:", createrole)
    print("Bypass RLS:", bypassrls)
    print("DATABASE SECURITY GATE: PASSED")

except Exception:
    raise SystemExit("Database verification failed") from None
PY

python manage.py migrate --noinput
