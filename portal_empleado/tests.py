import os
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from . import database_gate as gate


class DatabaseGateTests(SimpleTestCase):
    def database(self, *results, mode="verify-full", host="localhost"):
        db = MagicMock(
            vendor="postgresql", settings_dict={"OPTIONS": {"sslmode": mode}, "HOST": host}
        )
        cursor = db.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = results
        return db

    def identity(self, role="ev4_runtime", **overrides):
        fields = {
            "database": "ev4_prod", "current_user": role, "session_user": role, "tls": True,
            "superuser": False, "createdb": False, "createrole": False, "replication": False,
            "bypassrls": False, "inherit": False,
        }
        return tuple((fields | overrides).values())

    def test_runtime_identity_with_verified_tls(self):
        gate.check_identity(self.database(self.identity()), "ev4_runtime")

    def test_rejects_wrong_identity_tls_and_attributes(self):
        invalid = (
            {"database": "other"}, {"current_user": "ev4_app"}, {"session_user": "ev4_app"},
            {"tls": False}, {"superuser": True}, {"createdb": True}, {"createrole": True},
            {"replication": True}, {"bypassrls": True}, {"inherit": True},
        )
        for overrides in invalid:
            with self.subTest(overrides=overrides), self.assertRaises(gate.GateError):
                gate.check_identity(self.database(self.identity(**overrides)), "ev4_runtime")
        with self.assertRaises(gate.GateError):
            gate.check_identity(self.database(None), "ev4_runtime")

    def test_migration_role_allows_createdb_and_createrole_only(self):
        gate.check_identity(
            self.database(self.identity("ev4_app", createdb=True, createrole=True, inherit=True)),
            "ev4_app",
        )
        for attribute in ("superuser", "replication", "bypassrls"):
            with self.subTest(attribute=attribute), self.assertRaises(gate.GateError):
                gate.check_identity(
                    self.database(self.identity("ev4_app", **{attribute: True})), "ev4_app"
                )

    def test_render_runtime_requires_explicit_approval_and_exact_internal_host(self):
        host = "dpg-synthetic-a"
        approved = {
            "RENDER": "true",
            "EV4_RENDER_INTERNAL_TLS_APPROVED": "1",
            "EV4_RENDER_INTERNAL_DB_HOST": host,
        }
        with patch.dict(os.environ, approved, clear=True):
            gate.check_identity(self.database(self.identity(), mode="require", host=host), "ev4_runtime")
            for mode, target, role in (
                ("require", "dpg-other-a", "ev4_runtime"),
                ("require", f"{host}.example.invalid", "ev4_runtime"),
                ("require", f"{host},dpg-other-a", "ev4_runtime"),
                ("require", host, "ev4_app"),
                ("prefer", host, "ev4_runtime"),
                ("allow", host, "ev4_runtime"),
                ("disable", host, "ev4_runtime"),
                ("verify-ca", host, "ev4_runtime"),
            ):
                with self.subTest(mode=mode, host=target, role=role):
                    db = self.database(mode=mode, host=target)
                    with self.assertRaises(gate.GateError):
                        gate.check_identity(db, role)
                    db.cursor.assert_not_called()
            with self.assertRaisesRegex(gate.GateError, "Identidad o TLS"):
                gate.check_identity(
                    self.database(self.identity(tls=False), mode="require", host=host), "ev4_runtime"
                )

        for overrides in (
            {"EV4_RENDER_INTERNAL_TLS_APPROVED": "0"}, {"RENDER": ""},
            {"EV4_RENDER_INTERNAL_DB_HOST": ""}, {"PGHOSTADDR": "192.0.2.1"},
            {"PGSERVICE": "other"},
            {"EV4_RENDER_INTERNAL_DB_HOST": "dpg-test.external.example.invalid"},
        ):
            with self.subTest(overrides=overrides), patch.dict(os.environ, approved | overrides, clear=True):
                db = self.database(mode="require", host=os.environ["EV4_RENDER_INTERNAL_DB_HOST"])
                with self.assertRaises(gate.GateError):
                    gate.check_identity(db, "ev4_runtime")
                db.cursor.assert_not_called()

    def test_verify_full_rejects_ambiguous_connection_parameters(self):
        for field, value in (
            ("HOST", ""), ("HOST", "one,two"), ("HOST", "/var/run/postgresql"),
            ("PORT", "5433"), ("PORT", "5432,5433"),
            ("OPTIONS", {"sslmode": "verify-full", "hostaddr": "192.0.2.1"}),
            ("OPTIONS", {"sslmode": "verify-full", "service": "other"}),
            ("OPTIONS", {"sslmode": "verify-full", "host": "other"}),
        ):
            with self.subTest(field=field, value=value), patch.dict(os.environ, {}, clear=True):
                db = self.database()
                db.settings_dict[field] = value
                with self.assertRaisesRegex(gate.GateError, "Destino"):
                    gate.check_identity(db, "ev4_runtime")
                db.cursor.assert_not_called()
        for name in ("PGHOSTADDR", "PGSERVICE", "PGPORT"):
            with self.subTest(name=name), patch.dict(os.environ, {name: "override"}, clear=True):
                db = self.database()
                with self.assertRaisesRegex(gate.GateError, "Destino"):
                    gate.check_identity(db, "ev4_runtime")
                db.cursor.assert_not_called()

    def test_rejects_admin_privileges_and_missing_grants(self):
        with self.assertRaisesRegex(gate.GateError, "privilegios incompatibles"):
            gate.check_privileges(self.database((True,)))
        db = self.database((False,))
        db.cursor.return_value.__enter__.return_value.fetchall.side_effect = ([], [])
        with self.assertRaisesRegex(gate.GateError, "Faltan tablas"):
            gate.check_privileges(db)

    def test_runtime_checks_migration_history_and_rejects_pending_migrations(self):
        db = self.database()
        with patch.object(gate, "check_identity") as identity, patch.object(
            gate, "check_privileges"
        ) as privileges, patch.object(gate, "MigrationExecutor") as executor_class:
            executor = executor_class.return_value
            executor.migration_plan.side_effect = ([], [object()])
            gate.verify_runtime(db)
            identity.assert_called_with(db, "ev4_runtime")
            privileges.assert_called_with(db)
            executor.loader.check_consistent_history.assert_called_with(db)
            with self.assertRaisesRegex(gate.GateError, "migraciones pendientes"):
                gate.verify_runtime(db)
