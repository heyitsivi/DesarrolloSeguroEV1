-- SCRUM-20. Borrador revisable. Ejecutar solo en una sesion DBA autorizada.
-- En psql usar -v ON_ERROR_STOP=1. El ROLLBACK final es intencional.
-- El DBA necesita autoridad sobre las ACL y ADMIN OPTION sobre ev4_runtime
-- para ALTER ROLE cuando no es SUPERUSER.
-- Revisar impacto de revocar TEMPORARY a PUBLIC antes de autorizar COMMIT.
BEGIN;

DO $check$
BEGIN
    IF current_database() <> 'ev4_prod' OR current_user = 'ev4_runtime' THEN
        RAISE EXCEPTION 'La reconciliacion exige ev4_prod y una identidad DBA autorizada';
    END IF;
    IF EXISTS (
        SELECT 1
        FROM (VALUES
            ('public.auth_user', 'email', 'UPDATE'),
            ('public.auth_user', 'last_login', 'UPDATE'),
            ('public.django_session', 'session_key', 'INSERT'),
            ('public.django_session', 'session_data', 'INSERT'),
            ('public.django_session', 'expire_date', 'INSERT'),
            ('public.django_session', 'session_data', 'UPDATE'),
            ('public.django_session', 'expire_date', 'UPDATE'),
            ('public.empleados_perfilempleado', 'usuario_id', 'INSERT'),
            ('public.empleados_perfilempleado', 'rut', 'INSERT'),
            ('public.empleados_perfilempleado', 'telefono', 'INSERT'),
            ('public.empleados_perfilempleado', 'rut', 'UPDATE'),
            ('public.empleados_perfilempleado', 'telefono', 'UPDATE'),
            ('public.vacaciones_solicitudvacaciones', 'empleado_id', 'INSERT'),
            ('public.vacaciones_solicitudvacaciones', 'fecha_inicio', 'INSERT'),
            ('public.vacaciones_solicitudvacaciones', 'fecha_termino', 'INSERT'),
            ('public.vacaciones_solicitudvacaciones', 'motivo', 'INSERT'),
            ('public.vacaciones_solicitudvacaciones', 'fecha_solicitud', 'INSERT')
        ) AS target(relation, attribute, privilege)
        WHERE NOT has_column_privilege('ev4_runtime', relation, attribute, privilege)
    ) THEN
        RAISE EXCEPTION 'Falta una escritura efectiva. Detenido para evitar ampliar privilegios';
    END IF;
END;
$check$;

ALTER ROLE ev4_runtime NOINHERIT;

REVOKE UPDATE ON TABLE public.auth_user FROM ev4_runtime;
REVOKE UPDATE (password, is_superuser, username, first_name, last_name, is_staff,
               is_active, date_joined, id) ON TABLE public.auth_user FROM ev4_runtime;
GRANT UPDATE (email, last_login) ON TABLE public.auth_user TO ev4_runtime;

REVOKE INSERT, UPDATE ON TABLE public.django_session FROM ev4_runtime;
REVOKE UPDATE (session_key) ON TABLE public.django_session FROM ev4_runtime;
GRANT INSERT (session_key, session_data, expire_date),
      UPDATE (session_data, expire_date) ON TABLE public.django_session TO ev4_runtime;

REVOKE INSERT, UPDATE ON TABLE public.empleados_perfilempleado FROM ev4_runtime;
REVOKE INSERT (id), UPDATE (id, usuario_id) ON TABLE public.empleados_perfilempleado FROM ev4_runtime;
GRANT INSERT (usuario_id, rut, telefono),
      UPDATE (rut, telefono) ON TABLE public.empleados_perfilempleado TO ev4_runtime;

REVOKE INSERT ON TABLE public.vacaciones_solicitudvacaciones FROM ev4_runtime;
REVOKE INSERT (id) ON TABLE public.vacaciones_solicitudvacaciones FROM ev4_runtime;
GRANT INSERT (empleado_id, fecha_inicio, fecha_termino, motivo, fecha_solicitud)
    ON TABLE public.vacaciones_solicitudvacaciones TO ev4_runtime;

REVOKE SELECT ON TABLE public.auth_group, public.auth_permission,
    public.auth_group_permissions, public.auth_user_groups, public.auth_user_user_permissions,
    public.django_content_type, public.django_admin_log FROM ev4_runtime;
REVOKE TEMPORARY ON DATABASE ev4_prod FROM ev4_runtime, PUBLIC;

DO $check$
BEGIN
    IF has_database_privilege('ev4_runtime', current_database(), 'TEMPORARY')
       OR has_column_privilege('ev4_runtime', 'public.auth_user', 'password', 'UPDATE')
       OR has_column_privilege('ev4_runtime', 'public.auth_user', 'is_staff', 'UPDATE')
       OR has_column_privilege('ev4_runtime', 'public.auth_user', 'is_superuser', 'UPDATE')
       OR EXISTS (SELECT FROM pg_roles WHERE rolname = 'ev4_runtime' AND rolinherit)
       OR NOT has_table_privilege('ev4_runtime', 'public.liquidaciones_liquidacion', 'SELECT') THEN
        RAISE EXCEPTION 'ACL efectivas incompatibles. Revisar el origen de los privilegios';
    END IF;
END;
$check$;

-- SELECT de liquidaciones ya concedido. No se crea ni se amplia aqui.
-- Validar todas las ACL efectivas con el gate antes de habilitar el servicio.
ROLLBACK;
