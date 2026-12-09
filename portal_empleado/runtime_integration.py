"""SCRUM-20 integration against the disposable loopback PostgreSQL fixture."""

import os
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import django
import psycopg
from psycopg import sql

from portal_empleado.database_gate import READS, SEQUENCES, WRITES


ROOT = Path(__file__).resolve().parents[1]
SYSTEM_ENV = ("PATH", "SystemRoot", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR",
              "COMSPEC", "PATHEXT", "LANG", "LC_ALL")


def disposable_source():
    raw = os.environ.get("DJANGO_CI_DATABASE_URL", "")
    source = urlsplit(raw)
    if (
        os.environ.get("SCRUM20_DISPOSABLE_DB") != "1"
        or os.environ.get("DJANGO_ENV") != "ci"
        or os.environ.get("DJANGO_DATABASE_URL")
        or (source.scheme, source.hostname, source.port, source.path, source.username)
        != ("postgresql", "127.0.0.1", 5432, "/ev4_ci", "ev4_ci")
        or not source.password or source.query or source.fragment
        or any(os.environ.get(key) for key in ("PGSERVICE", "PGHOSTADDR", "PGPORT"))
    ):
        raise RuntimeError("Disposable loopback configuration required.")

    # The launcher creates this certificate for its disposable server. Verify the
    # exact peer certificate before sending credentials or issuing any SQL.
    ca = Path(os.environ["PGSSLROOTCERT"]).resolve(strict=True)
    expected = ssl.PEM_cert_to_DER_cert(ca.read_text(encoding="ascii"))
    context = ssl.create_default_context(cafile=str(ca))
    with socket.create_connection(("127.0.0.1", 5432), timeout=5) as probe:
        probe.sendall(struct.pack("!II", 8, 80877103))
        if probe.recv(1) != b"S":
            raise RuntimeError("Disposable server did not offer TLS.")
        with context.wrap_socket(probe, server_hostname="127.0.0.1") as encrypted:
            if encrypted.getpeercert(binary_form=True) != expected:
                raise RuntimeError("Disposable server certificate mismatch.")
    return raw, source.password, str(ca)


def connection_options(role, secret):
    return {
        "host": "127.0.0.1", "port": 5432, "dbname": "ev4_prod",
        "user": role, "password": secret, "sslmode": "verify-full",
    }


def django_environment(options, ca):
    env = {name: os.environ[name] for name in SYSTEM_ENV if name in os.environ}
    env.update(
        DJANGO_ENV="production", DJANGO_TRUST_PROXY="0", DJANGO_ALLOWED_HOSTS="testserver",
        PYTHON_DOTENV_DISABLED="1", PYTHONDONTWRITEBYTECODE="1",
        DJANGO_SETTINGS_MODULE="portal_empleado.settings",
        DJANGO_SECRET_KEY=secrets.token_urlsafe(48), PGSSLROOTCERT=ca,
        DJANGO_DATABASE_URL=(
            f"postgresql://{options['user']}:{options['password']}@127.0.0.1:5432/ev4_prod"
            "?sslmode=verify-full"
        ),
    )
    return env


def child(arguments, env, *, input_text=None):
    return subprocess.run(
        [sys.executable, "-B", "-m", *arguments], cwd=ROOT, env=env,
        input=input_text, capture_output=True, text=True, timeout=90, check=False,
    )


def provision(source, ca, login_secret):
    admin_options = connection_options("ev4_app", secrets.token_urlsafe(32))
    runtime = connection_options("ev4_runtime", secrets.token_urlsafe(32))
    with psycopg.connect(source, sslmode="verify-full", autocommit=True) as bootstrap:
        bootstrap.execute(sql.SQL("CREATE ROLE ev4_app LOGIN NOSUPERUSER CREATEDB CREATEROLE PASSWORD {}")
                          .format(sql.Literal(admin_options["password"])))
        bootstrap.execute(sql.SQL("CREATE ROLE ev4_runtime LOGIN NOINHERIT PASSWORD {}")
                          .format(sql.Literal(runtime["password"])))
        bootstrap.execute("CREATE DATABASE ev4_prod OWNER ev4_app")

    admin_env = django_environment(admin_options, ca)
    result = child(["portal_empleado.database_gate", "migrate"], admin_env)
    if result.returncode or "operacion verificada" not in result.stdout:
        raise RuntimeError("Administrative migration CLI failed.")
    os.environ.update(admin_env)
    django.setup()
    from django.db import connection

    seed_portal_data(login_secret)
    connection.close()

    with psycopg.connect(**admin_options, autocommit=True) as admin:
        admin.execute("REVOKE CREATE, TEMPORARY ON DATABASE ev4_prod FROM PUBLIC")
        admin.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        admin.execute("GRANT USAGE ON SCHEMA public TO ev4_runtime")
        for table in sorted(READS):
            admin.execute(sql.SQL("GRANT SELECT ON TABLE {} TO ev4_runtime").format(
                sql.Identifier("public", table)
            ))
        for table, actions in WRITES.items():
            for action, columns in actions.items():
                admin.execute(sql.SQL("GRANT {} ({}) ON TABLE {} TO ev4_runtime").format(
                    sql.SQL(action), sql.SQL(", ").join(map(sql.Identifier, sorted(columns))),
                    sql.Identifier("public", table),
                ))
        admin.execute("GRANT DELETE ON TABLE django_session TO ev4_runtime")
        for sequence in sorted(SEQUENCES):
            admin.execute(sql.SQL("GRANT USAGE ON SEQUENCE {} TO ev4_runtime").format(
                sql.Identifier("public", sequence)
            ))
    return admin_options, runtime


def seed_portal_data(login_secret):
    from datetime import date

    from django.contrib.auth import get_user_model
    from django.contrib.auth.hashers import PBKDF2PasswordHasher
    from liquidaciones.models import Liquidacion
    from vacaciones.models import SolicitudVacaciones

    users = get_user_model().objects
    users.create_user(username="empleado_ci", password=login_secret)
    hasher = PBKDF2PasswordHasher()
    legacy = hasher.encode(login_secret, hasher.salt(), iterations=hasher.iterations - 1)
    users.create(username="empleado_historico_ci", password=legacy)
    other = users.create_user(username="otro_empleado_ci")
    Liquidacion.objects.create(empleado=users.get(username="empleado_ci"),
                              periodo=date(2026, 7, 1), monto_liquido=100)
    Liquidacion.objects.create(empleado=other, periodo=date(2026, 8, 1), monto_liquido=200)
    SolicitudVacaciones.objects.create(empleado=other, fecha_inicio=date(2027, 1, 1),
                                      fecha_termino=date(2027, 1, 1), motivo="ajeno ficticio")



def web_flows(mode):
    from django.contrib.auth import get_user_model
    from django.contrib.auth.hashers import verify_password
    from django.core.management import call_command
    from django.db import ProgrammingError, connection
    from django.test import Client, override_settings

    if set(os.environ) - set(SYSTEM_ENV) - {
        "DJANGO_ENV", "DJANGO_TRUST_PROXY", "DJANGO_ALLOWED_HOSTS",
        "PYTHON_DOTENV_DISABLED", "PYTHONDONTWRITEBYTECODE", "DJANGO_SETTINGS_MODULE",
        "DJANGO_SECRET_KEY", "PGSSLROOTCERT", "DJANGO_DATABASE_URL",
    }:
        raise RuntimeError("Unexpected environment key in web child.")
    target = urlsplit(os.environ["DJANGO_DATABASE_URL"])
    if (target.hostname, target.port, target.path, target.username, target.query) != (
        "127.0.0.1", 5432, "/ev4_prod", "ev4_runtime", "sslmode=verify-full",
    ):
        raise RuntimeError("Unexpected runtime URL.")
    login_secret = sys.stdin.read().strip()
    django.setup()
    from portal_empleado.database_gate import verify_runtime

    if connection.settings_dict["USER"] != "ev4_runtime":
        raise RuntimeError("Unexpected Django role.")
    verify_runtime(connection)
    print("Runtime identity and isolated environment verified.")

    class PortalFlows(unittest.TestCase):
        def test_historical_hash(self):
            account = get_user_model().objects.get(username="empleado_historico_ci")
            original = account.password
            self.assertEqual(verify_password(login_secret, original), (True, True))
            client = Client(enforce_csrf_checks=True)
            self.assertEqual(client.get("/login/", secure=True).status_code, 200)
            attempted_rehash = False

            def observe_update(execute, statement, params, many, context):
                nonlocal attempted_rehash
                if statement.startswith('UPDATE "auth_user" SET "password"'):
                    attempted_rehash = True
                return execute(statement, params, many, context)

            with connection.execute_wrapper(observe_update), self.assertRaises(ProgrammingError) as failure:
                client.post("/login/", {
                    "username": account.username, "password": login_secret,
                    "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
                }, secure=True, HTTP_REFERER="https://testserver/")
            self.assertTrue(attempted_rehash)
            self.assertEqual(failure.exception.__cause__.sqlstate, "42501")
            account.refresh_from_db()
            self.assertTrue(account.password == original)
            self.assertIsNone(account.last_login)
            self.assertNotIn("_auth_user_id", client.session)
            self.assertEqual(client.get("/api/v1/vacaciones/", secure=True).status_code, 403)

        def test_remediated_hash(self):
            account = get_user_model().objects.get(username="empleado_historico_ci")
            self.assertEqual(verify_password(login_secret, account.password), (True, False))
            client = Client(enforce_csrf_checks=True)
            self.assertEqual(client.get("/login/", secure=True).status_code, 200)
            self.assertEqual(client.post("/login/", {
                "username": account.username, "password": login_secret,
                "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
            }, secure=True, HTTP_REFERER="https://testserver/").status_code, 302)
            self.assertIn("_auth_user_id", client.session)
            account.refresh_from_db()
            self.assertIsNotNone(account.last_login)

        def test_portal_flows_under_runtime(self):
            client = Client(enforce_csrf_checks=True)
            self.assertEqual(client.get("/login/", secure=True).status_code, 200)

            def post(url, **data):
                data["csrfmiddlewaretoken"] = client.cookies["csrftoken"].value
                return client.post(url, data, secure=True, HTTP_REFERER="https://testserver/")

            self.assertEqual(post("/login/", username="empleado_ci", password=login_secret).status_code, 302)
            self.assertIsNotNone(get_user_model().objects.get(username="empleado_ci").last_login)
            self.assertEqual(client.get("/perfil/", secure=True).status_code, 200)
            self.assertEqual(post("/perfil/", rut="12.345.678-5", email="ci@example.invalid",
                                  telefono="+56912345678").status_code, 200)
            self.assertEqual(get_user_model().objects.get(username="empleado_ci").email, "ci@example.invalid")
            self.assertEqual(post("/perfil/", rut="12.345.678-5", email="ci2@example.invalid",
                                  telefono="+56912345678").status_code, 200)
            self.assertEqual(get_user_model().objects.get(username="empleado_ci").email, "ci2@example.invalid")
            self.assertEqual(post("/vacaciones/solicitar/", fecha_inicio="2027-02-01",
                                  fecha_termino="2027-02-03", motivo="propio ficticio").status_code, 302)
            html = client.get("/vacaciones/mis-solicitudes/", secure=True)
            self.assertContainsText(html, "propio ficticio", "ajeno ficticio")
            liquidaciones = client.get("/liquidaciones/", secure=True)
            self.assertContainsText(liquidaciones, "07/2026", "08/2026")
            api = client.get("/api/v1/vacaciones/", secure=True)
            self.assertEqual(api.status_code, 200)
            self.assertEqual([row["fecha_inicio"] for row in api.json()["resultados"]], ["2027-02-01"])
            for anio, fechas in (("2027", ["2027-02-01"]), ("2026", [])):
                with self.subTest(anio=anio):
                    filtrada = client.get("/api/v1/vacaciones/", {"anio": anio}, secure=True)
                    self.assertEqual(filtrada.status_code, 200)
                    self.assertEqual(filtrada["Cache-Control"], "private, no-store")
                    datos = filtrada.json()
                    self.assertEqual(set(datos), {"resultados", "paginacion"})
                    self.assertEqual([fila["fecha_inicio"] for fila in datos["resultados"]], fechas)
                    self.assertEqual(
                        datos["paginacion"], {"pagina": 1, "tamano": 20, "hay_mas": False}
                    )
                    for fila in datos["resultados"]:
                        self.assertEqual(set(fila), {"fecha_inicio", "fecha_termino", "fecha_solicitud"})
            invalida = client.get("/api/v1/vacaciones/", {"anio": "0000"}, secure=True)
            self.assertEqual(invalida.status_code, 400)
            self.assertEqual(invalida["Cache-Control"], "private, no-store")
            self.assertEqual(invalida.json()["error"]["codigo"], "parametros_invalidos")
            self.assertEqual(post("/logout/").status_code, 302)
            self.assertEqual(client.get("/api/v1/vacaciones/", secure=True).status_code, 403)

        def assertContainsText(self, response, own, other):
            self.assertEqual(response.status_code, 200)
            self.assertIn(own, response.content.decode())
            self.assertNotIn(other, response.content.decode())

    with TemporaryDirectory(prefix="ev4-static-") as static_root, override_settings(
        STATIC_ROOT=static_root
    ):
        call_command("collectstatic", interactive=False, verbosity=0)
        test = {
            "portal": "test_portal_flows_under_runtime",
            "legacy": "test_historical_hash",
            "remediated": "test_remediated_hash",
        }[mode]
        try:
            return unittest.TextTestRunner(verbosity=2).run(PortalFlows(test)).wasSuccessful()
        finally:
            connection.close()


def run():
    source, bootstrap_secret, ca = disposable_source()
    login_secret = secrets.token_urlsafe(32)
    owner, runtime = provision(source, ca, login_secret)
    owner_env = django_environment(owner, ca)
    runtime_env = django_environment(runtime, ca)
    forbidden = (owner["password"], bootstrap_secret, owner_env["DJANGO_DATABASE_URL"])
    if any(secret in value for secret in forbidden for value in runtime_env.values()):
        raise RuntimeError("Administrative value detected in child environment.")

    class RuntimePostgreSQLTests(unittest.TestCase):
        def assert_clean(self, result):
            output = result.stdout + result.stderr
            self.assertTrue(all(value not in output for value in (*forbidden, runtime["password"], login_secret)))
            self.assertTrue("Traceback" not in output, "Child produced an internal traceback.")

        def gate(self, mode, env, expected=None):
            result = child(["portal_empleado.database_gate", mode], env)
            self.assert_clean(result)
            if expected is None:
                self.assertEqual(result.returncode, 0)
                self.assertIn("operacion verificada", result.stdout)
            else:
                self.assertEqual(result.returncode, 1)
                self.assertIn(expected, result.stderr)

        def web(self, mode):
            result = child(["portal_empleado.runtime_integration", "--web", mode], runtime_env,
                           input_text=login_secret)
            self.assert_clean(result)
            self.assertIn("Runtime identity and isolated environment verified.", result.stdout)
            self.assertEqual(result.returncode, 0, f"Runtime web case failed: {mode}")

        def test_gate_with_real_runtime_and_wrong_roles(self):
            self.gate("runtime", runtime_env)
            with psycopg.connect(**owner) as admin:
                before = admin.execute("SELECT count(*) FROM django_migrations").fetchone()
                self.gate("migrate", runtime_env, "Identidad o TLS")
                after = admin.execute("SELECT count(*) FROM django_migrations").fetchone()
                self.assertEqual(before, after)
            self.gate("runtime", owner_env, "Identidad o TLS")

        def test_gate_rejects_missing_liquidaciones_grant(self):
            with psycopg.connect(**owner, autocommit=True) as admin:
                admin.execute("REVOKE SELECT ON liquidaciones_liquidacion FROM ev4_runtime")
                try:
                    self.gate("runtime", runtime_env, "Faltan tablas")
                finally:
                    admin.execute("GRANT SELECT ON liquidaciones_liquidacion TO ev4_runtime")

        def test_tls_and_invalid_entrypoints(self):
            options = {**runtime, "host": "localhost", "hostaddr": "127.0.0.1"}
            with self.assertRaises(psycopg.OperationalError):
                with psycopg.connect(**options):
                    self.fail("A mismatched hostname was accepted.")
            weak_url = runtime_env["DJANGO_DATABASE_URL"].replace("verify-full", "prefer")
            self.gate("runtime", runtime_env | {"DJANGO_DATABASE_URL": weak_url}, "Fallo de verificacion")
            self.gate("runtime", runtime_env | {"DJANGO_ENV": "ci"}, "DJANGO_ENV=production")
            self.gate("invalid", runtime_env, "Uso:")

        def test_gate_rejects_excess_privilege_and_pending_migration(self):
            with psycopg.connect(**owner, autocommit=True) as admin:
                admin.execute("GRANT UPDATE (password) ON auth_user TO ev4_runtime")
                try:
                    self.gate("runtime", runtime_env, "escritura")
                finally:
                    admin.execute("REVOKE UPDATE (password) ON auth_user FROM ev4_runtime")
                removed = admin.execute(
                    "DELETE FROM django_migrations WHERE app = 'liquidaciones' AND name = '0001_initial' RETURNING app, name, applied"
                ).fetchone()
                try:
                    self.gate("runtime", runtime_env, "migraciones pendientes")
                finally:
                    admin.execute("INSERT INTO django_migrations (app, name, applied) VALUES (%s, %s, %s)", removed)

        def test_reconciliation_as_nonsuperuser_with_and_without_admin_option(self):
            script = (ROOT / "docs/SCRUM-20-reconciliacion-acl.sql").read_text(encoding="utf-8")
            with (
                psycopg.connect(source, dbname="ev4_prod", sslmode="verify-full", autocommit=True) as bootstrap,
                psycopg.connect(**owner, autocommit=True) as admin,
            ):
                self.assertEqual(admin.execute(
                    "SELECT current_user, rolsuper FROM pg_roles WHERE rolname = current_user"
                ).fetchone(), ("ev4_app", False))
                admin.execute("GRANT UPDATE ON auth_user TO ev4_runtime")
                admin.execute("GRANT SELECT ON auth_group TO ev4_runtime")
                admin.execute("GRANT TEMPORARY ON DATABASE ev4_prod TO PUBLIC")
                bootstrap.execute("ALTER ROLE ev4_runtime INHERIT")

                def acl_state():
                    return admin.execute("""
                        SELECT rolinherit,
                               has_database_privilege('ev4_runtime', current_database(), 'TEMPORARY'),
                               has_table_privilege('ev4_runtime', 'auth_group', 'SELECT'),
                               has_table_privilege('ev4_runtime', 'auth_user', 'UPDATE'),
                               has_column_privilege('ev4_runtime', 'auth_user', 'password', 'UPDATE')
                        FROM pg_roles WHERE rolname = 'ev4_runtime'
                    """).fetchone()

                before = acl_state()
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    admin.execute(script, prepare=False)
                admin.rollback()
                self.assertEqual(acl_state(), before)
                bootstrap.execute("GRANT ev4_runtime TO ev4_app WITH ADMIN TRUE, INHERIT FALSE, SET FALSE")
                try:
                    admin.execute(script, prepare=False)
                    self.assertEqual(acl_state(), before)
                    admin.execute(script.rstrip().removesuffix("ROLLBACK;") + "COMMIT;", prepare=False)
                    self.assertEqual(acl_state(), (False, False, False, False, False))
                    self.gate("runtime", runtime_env)
                finally:
                    bootstrap.execute("REVOKE ev4_runtime FROM ev4_app")

        def test_runtime_denied_ddl_and_admin_writes(self):
            statements = (
                "CREATE TABLE public.ci_forbidden (id integer)",
                "CREATE TEMP TABLE ci_forbidden (id integer)",
                "ALTER TABLE public.auth_user ADD COLUMN ci_forbidden integer",
                "DROP TABLE public.liquidaciones_liquidacion",
                "CREATE ROLE ci_forbidden",
                "CREATE SCHEMA ci_forbidden",
                "ALTER ROLE ev4_runtime SUPERUSER",
                "SET ROLE ev4_app",
                "UPDATE public.auth_user SET password = password",
                "UPDATE public.auth_user SET is_superuser = true",
                "UPDATE public.auth_user SET is_staff = true",
                "INSERT INTO public.auth_group (name) VALUES ('ci-forbidden')",
                "DELETE FROM public.auth_user_groups",
                "DELETE FROM public.auth_user_user_permissions",
                "DELETE FROM public.django_migrations",
            )
            with psycopg.connect(**runtime, autocommit=True) as restricted:
                for statement in statements:
                    with self.subTest(statement=statement), self.assertRaises(psycopg.errors.InsufficientPrivilege):
                        restricted.execute(statement)

        def test_historical_hash_denied_then_administratively_updated(self):
            self.web("legacy")
            from django.contrib.auth.hashers import make_password

            with psycopg.connect(**owner, autocommit=True) as admin:
                admin.execute("UPDATE auth_user SET password = %s WHERE username = %s",
                              (make_password(login_secret), "empleado_historico_ci"))
            self.web("remediated")

        def test_portal_flows_under_isolated_runtime(self):
            self.web("portal")

        def test_start_script_invokes_gunicorn_only_after_gate_success(self):
            bash = shutil.which("bash")
            if os.name == "nt":
                git_bash = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git/bin/bash.exe"
                bash = str(git_bash) if git_bash.is_file() else bash
            self.assertTrue(bash, "Bash is required for the startup integration test.")
            with TemporaryDirectory(prefix="ev4-gunicorn-") as temporary:
                shim = Path(temporary) / "python"
                shim.write_text(
                    '#!/usr/bin/env bash\n'
                    'if [[ "$1" == "-m" && "$2" == "gunicorn" ]]; then\n'
                    '  printf "%s\\n" "gunicorn invoked"\n'
                    '  exit 0\n'
                    'fi\n'
                    'exec "$EV4_FIXTURE_PYTHON" "$@"\n',
                    encoding="utf-8", newline="\n",
                )
                shim.chmod(0o700)
                extra = {"PORT": "8765", "EV4_FIXTURE_PYTHON": Path(sys.executable).as_posix()}
                for env, expected in ((runtime_env, 0), (owner_env, 1)):
                    shell_env = env | extra | {"PATH": temporary + os.pathsep + env["PATH"]}
                    result = subprocess.run([bash, "start.sh"], cwd=ROOT, env=shell_env,
                                            capture_output=True, text=True, timeout=90, check=False)
                    self.assert_clean(result)
                    self.assertEqual(result.returncode, expected)
                    self.assertEqual("gunicorn invoked" in result.stdout, expected == 0)
                    if expected:
                        self.assertIn("Identidad o TLS", result.stderr)

    return unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(RuntimePostgreSQLTests)
    ).wasSuccessful()


if __name__ == "__main__":
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "--web":
            success = web_flows(sys.argv[2])
        elif len(sys.argv) == 1:
            success = run()
        else:
            raise RuntimeError("Unsupported fixture mode.")
    except Exception:
        raise SystemExit("Disposable PostgreSQL setup or process isolation failed.") from None
    raise SystemExit(0 if success else 1)
