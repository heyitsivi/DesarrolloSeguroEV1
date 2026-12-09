"""Production database checks shared by the web and migration entry points."""

import os
import re
import sys

import django
from django.core.management import call_command
from django.db import connections
from django.db.migrations.executor import MigrationExecutor


class GateError(Exception):
    """A database policy check failed."""


# Full SELECT is needed by the ORM. Each write is a column grant, except session DELETE.
WRITES = {
    "auth_user": {"UPDATE": {"email", "last_login"}},
    "django_session": {
        "INSERT": {"session_key", "session_data", "expire_date"},
        "UPDATE": {"session_data", "expire_date"},
    },
    "empleados_perfilempleado": {
        "INSERT": {"usuario_id", "rut", "telefono"},
        "UPDATE": {"rut", "telefono"},
    },
    "vacaciones_solicitudvacaciones": {
        "INSERT": {"empleado_id", "fecha_inicio", "fecha_termino", "motivo", "fecha_solicitud"},
    },
}
READS = set(WRITES) | {"django_migrations", "liquidaciones_liquidacion"}
# Django uses identity columns. USAGE is permitted on these sequences for serial
# installations, but is not needed for inserts into identity columns.
SEQUENCES = {
    "empleados_perfilempleado_id_seq",
    "vacaciones_solicitudvacaciones_id_seq",
}
ROLE_SQL = """
    SELECT current_database(), current_user, session_user, ssl,
           rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls, rolinherit
    FROM pg_stat_ssl
    JOIN pg_roles ON rolname = current_user
    WHERE pid = pg_backend_pid()
"""
ADMIN_SQL = """
    SELECT has_database_privilege(current_database(), 'CREATE, TEMPORARY, CONNECT WITH GRANT OPTION')
        OR EXISTS (
            SELECT FROM pg_database WHERE datname = current_database()
                AND datdba = (SELECT oid FROM pg_roles WHERE rolname = current_user)
        )
        OR EXISTS (
            SELECT FROM pg_roles WHERE rolname <> current_user
                AND pg_has_role(oid, 'MEMBER')
        )
        OR EXISTS (
            SELECT FROM pg_namespace
            WHERE has_schema_privilege(oid, 'CREATE, USAGE WITH GRANT OPTION')
        )
        OR EXISTS (
            SELECT FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
                AND (p.proowner = (SELECT oid FROM pg_roles WHERE rolname = current_user)
                    OR (p.prosecdef AND has_function_privilege(p.oid, 'EXECUTE')))
        )
        OR NOT has_schema_privilege('public', 'USAGE')
"""
TABLE_SQL = """
    SELECT n.nspname, c.relname, pg_table_is_visible(c.oid),
           c.relowner = (SELECT oid FROM pg_roles WHERE rolname = current_user),
           has_table_privilege(c.oid, 'SELECT'),
           has_table_privilege(c.oid, 'DELETE'),
           has_table_privilege(c.oid, 'TRUNCATE, TRIGGER, MAINTAIN'),
           has_table_privilege(c.oid,
               'SELECT WITH GRANT OPTION, INSERT WITH GRANT OPTION, UPDATE WITH GRANT OPTION,
                DELETE WITH GRANT OPTION, REFERENCES WITH GRANT OPTION, TRIGGER WITH GRANT OPTION,
                TRUNCATE WITH GRANT OPTION, MAINTAIN WITH GRANT OPTION'),
           a.attname,
           has_column_privilege(c.oid, a.attnum, 'SELECT'),
           has_column_privilege(c.oid, a.attnum, 'INSERT'),
           has_column_privilege(c.oid, a.attnum, 'UPDATE'),
           has_column_privilege(c.oid, a.attnum, 'REFERENCES'),
           has_column_privilege(c.oid, a.attnum,
               'SELECT WITH GRANT OPTION, INSERT WITH GRANT OPTION, UPDATE WITH GRANT OPTION,
                REFERENCES WITH GRANT OPTION')
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    LEFT JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
    WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
        AND n.nspname NOT IN ('pg_catalog', 'information_schema')
        AND n.nspname NOT LIKE 'pg_toast%'
"""
SEQUENCE_SQL = """
    SELECT n.nspname, c.relname, c.relowner = (SELECT oid FROM pg_roles WHERE rolname = current_user),
           has_sequence_privilege(c.oid, 'USAGE'),
           has_sequence_privilege(c.oid, 'UPDATE, SELECT, USAGE WITH GRANT OPTION')
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind = 'S' AND n.nspname NOT LIKE 'pg_toast%'
"""


def _check_tls_configuration(db, role):
    if db.vendor != "postgresql":
        raise GateError("PostgreSQL es obligatorio.")
    options = db.settings_dict["OPTIONS"]
    host = db.settings_dict.get("HOST", "")
    port = db.settings_dict.get("PORT")
    if (
        not host or host != host.strip() or "," in host
        or any(char.isspace() for char in host) or "/" in host
        or port not in (None, "", 5432, "5432")
        or any(key in options for key in ("host", "port", "hostaddr", "service"))
        or any(os.environ.get(key) for key in ("PGHOSTADDR", "PGSERVICE", "PGPORT"))
    ):
        raise GateError("Destino PostgreSQL ambiguo o no autorizado.")

    mode = options.get("sslmode")
    if mode == "verify-full":
        return

    approved_host = os.environ.get("EV4_RENDER_INTERNAL_DB_HOST")
    # A single private Render hostname, not a suffix, public address or host list.
    if (
        role == "ev4_runtime"
        and mode == "require"
        and os.environ.get("RENDER") == "true"
        and os.environ.get("EV4_RENDER_INTERNAL_TLS_APPROVED") == "1"
        and host
        and re.fullmatch(r"dpg-[a-z0-9]+(?:-[a-z0-9]+)?", host)
        and host == approved_host
    ):
        return
    raise GateError("Politica TLS de PostgreSQL incompatible.")


def check_identity(db, role):
    if role not in {"ev4_app", "ev4_runtime"}:
        raise GateError("Rol de PostgreSQL no autorizado.")
    _check_tls_configuration(db, role)
    with db.cursor() as cursor:
        cursor.execute(ROLE_SQL)
        row = cursor.fetchone()
    if row is None or row[:4] != ("ev4_prod", role, role, True):
        raise GateError("Identidad o TLS de PostgreSQL incompatibles.")
    superuser, createdb, createrole, replication, bypassrls, inherit = row[4:]
    if superuser or replication or bypassrls:
        raise GateError("Atributos de PostgreSQL incompatibles.")
    if role == "ev4_runtime" and any((createdb, createrole, inherit)):
        raise GateError("El runtime exige NOINHERIT y carecer de privilegios administrativos.")


def check_privileges(db):
    with db.cursor() as cursor:
        cursor.execute(ADMIN_SQL)
        if cursor.fetchone() != (False,):
            raise GateError("El runtime tiene privilegios incompatibles o carece de USAGE.")
        cursor.execute(TABLE_SQL)
        tables = cursor.fetchall()
        cursor.execute(SEQUENCE_SQL)
        sequences = cursor.fetchall()

    visible_reads = set()
    observed_writes = set()
    for (schema, table, visible, owner, read, delete, ddl, grant,
         column, column_read, insert, update, references, column_grant) in tables:
        allowed = schema == "public" and table in READS
        if owner or ddl or grant or references or column_grant:
            raise GateError("Privilegios de tabla o columna incompatibles.")
        if (read or column_read) and not allowed:
            raise GateError("Acceso de lectura fuera del perfil runtime.")
        if delete != (allowed and table == "django_session"):
            raise GateError("Privilegio DELETE incompatible con el perfil runtime.")
        if allowed and read and visible:
            visible_reads.add(table)

        for action, granted in (("INSERT", insert), ("UPDATE", update)):
            expected = allowed and column in WRITES.get(table, {}).get(action, set())
            if bool(granted) != expected:
                raise GateError("Privilegio de escritura incompatible con el perfil runtime.")
            if expected:
                observed_writes.add((table, action, column))

    required_writes = {
        (table, action, column)
        for table, actions in WRITES.items()
        for action, columns in actions.items()
        for column in columns
    }
    if visible_reads != READS or observed_writes != required_writes:
        raise GateError("Faltan tablas visibles o privilegios requeridos.")
    for schema, name, owner, usage, excessive in sequences:
        if owner or excessive or (usage and (schema != "public" or name not in SEQUENCES)):
            raise GateError("Privilegios de secuencia incompatibles.")


def verify_runtime(db):
    check_identity(db, "ev4_runtime")
    check_privileges(db)
    executor = MigrationExecutor(db)
    executor.loader.check_consistent_history(db)
    if executor.migration_plan(executor.loader.graph.leaf_nodes()):
        raise GateError("Hay migraciones pendientes. Ejecutar el procedimiento administrativo.")


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in {"runtime", "migrate"}:
        raise SystemExit("Uso: python -m portal_empleado.database_gate runtime|migrate")
    if os.environ.get("DJANGO_ENV") != "production":
        raise SystemExit("Se requiere DJANGO_ENV=production.")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "portal_empleado.settings")
    try:
        django.setup()
        db = connections["default"]
        try:
            if sys.argv[1] == "runtime":
                verify_runtime(db)
            else:
                check_identity(db, "ev4_app")
                call_command("migrate", interactive=False)
        finally:
            db.close()
    except GateError as error:
        raise SystemExit(str(error)) from None
    except Exception:
        raise SystemExit("Fallo de verificacion u operacion de PostgreSQL.") from None
    print("PostgreSQL: operacion verificada.")


if __name__ == "__main__":
    main()
