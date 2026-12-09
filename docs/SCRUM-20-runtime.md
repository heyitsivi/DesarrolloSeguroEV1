# SCRUM-20 — Operación de migraciones y runtime

## Preparar el cambio

Mantener `RENDER_CD_ENABLED=false` y Auto-Deploy desactivado hasta la
autorización de una ventana de cambio. El servicio web recibe
`DJANGO_DATABASE_URL` con `ev4_runtime`. La URL de `ev4_app` se entrega
exclusivamente al proceso administrativo. Revisar las variables heredadas y
los archivos de configuración accesibles a Gunicorn. El gate comprueba la
identidad conectada, mientras que el aislamiento del secreto depende de la
configuración de los entornos.

Configurar `bash build.sh` y `bash start.sh`. El build valida Django y recoge
estáticos. Las migraciones se ejecutan en una tarea administrativa separada.
Si el build está aislado, las comprobaciones de configuración pueden usar una
URL ficticia con formato válido y destino inaccesible.

## TLS y destino

La tarea administrativa usa el hostname externo, `ev4_prod` y
`sslmode=verify-full`. Usar la CA aprobada y configurar `PGSSLROOTCERT` según
corresponda. La política predeterminada del runtime también exige
`verify-full`. El gate exige un host único y puerto 5432. Rechaza parámetros
ambiguos de host, puerto, `hostaddr` y `service`, incluidos `PGHOSTADDR`,
`PGSERVICE` y `PGPORT` en el entorno.

La excepción privada de Render exige `sslmode=require`, `RENDER=true`,
`EV4_RENDER_INTERNAL_TLS_APPROVED=1` y `EV4_RENDER_INTERNAL_DB_HOST` igual
al hostname interno exacto. Configurar estas variables solo tras aprobación
explícita de José. El gate verifica TLS activo mediante `pg_stat_ssl`.
`require` cifra el canal y carece de verificación de identidad del servidor.
Conservar la excepción deshabilitada hasta la ventana autorizada. Entregar
secretos por el gestor autorizado, sin argumentos de consola ni trazas.

## Migración y ACL

1. Revisar el commit, el plan de migración y la capacidad de restauración.
   Ensayar en PostgreSQL temporal antes de una operación autorizada.
2. En un proceso aislado, usar `DJANGO_ENV=production` y la URL de
   `ev4_app`. Ejecutar `python -m portal_empleado.database_gate migrate`.
   El gate verifica base, sesión, rol, TLS y atributos antes de ejecutar
   Django. `ev4_app` puede tener `CREATEDB` y `CREATEROLE`.
3. José confirmó que se aplicó la migración de liquidaciones, se concedió
   `SELECT` sobre su tabla, quedaron 21 migraciones aplicadas y ninguna
   pendiente, y se restauró el respaldo en un entorno aislado. Estos
   antecedentes no requieren repetir el grant ni la migración.
4. Revisar `SCRUM-20-reconciliacion-acl.sql` con el DBA. El operador necesita
   autoridad sobre las ACL de base y tablas. Para alterar `ev4_runtime` sin
   `SUPERUSER`, `CREATEROLE` por sí solo no basta. Acreditar `ADMIN OPTION`
   sobre el rol. Confirmar en Render la identidad capaz de revocar
   `TEMPORARY` a `PUBLIC` y evaluar su impacto. Si falta autoridad, detener
   ese paso y coordinarlo con el DBA. El script verifica escrituras existentes
   y termina en `ROLLBACK`. Cualquier `COMMIT` productivo requiere una
   autorización independiente.
5. Verificar que `ev4_runtime` conserva `NOINHERIT`, carece de membresías,
   propiedad, privilegios de creación y delegación, y recibe su secreto
   exclusivo durante la transición autorizada.

### Contrato de acceso

- `SELECT` en `auth_user`, `django_session`, `empleados_perfilempleado`,
  `vacaciones_solicitudvacaciones`, `liquidaciones_liquidacion` y
  `django_migrations`.
- `UPDATE` de `email` y `last_login` en `auth_user`. Inserción, actualización
  de datos y expiración, y eliminación de sesiones según el gate.
- Alta de perfil con `usuario_id`, `rut` y `telefono`, y actualización de
  `rut` y `telefono`. Inserción de las cinco columnas de negocio de
  vacaciones. Se tolera `USAGE` en las secuencias de alta que enumera el gate.
- Escrituras administrativas, contraseña y esquema quedan fuera del
  contrato. La autorización por propietario sigue a cargo de las vistas Django.

### Compatibilidad de autenticación

Al validar un hash antiguo o con parámetros inferiores a los vigentes, Django
puede intentar guardar una versión actualizada. La integración reproduce que
PostgreSQL deniega esa escritura, mantiene intacto el hash y no establece
sesión. Tras un restablecimiento administrativo ficticio, el usuario puede
iniciar sesión y se actualiza `last_login`. El resultado acredita el control
de permisos. La incompatibilidad de las cuentas afectadas sigue vigente.

Antes del corte, inventariar algoritmos y parámetros de forma agregada sin
exportar hashes. Coordinar el tratamiento administrativo de las cuentas
afectadas y un canal autorizado de gestión y recuperación. Las altas de
cuentas, los cambios de contraseña y la gestión de grupos o permisos de
Django Admin quedan fuera del servicio runtime. Mantener la prohibición de
`UPDATE` sobre `auth_user.password` para `ev4_runtime`.

## Arranque y rollback

`bash start.sh` ejecuta el gate antes de Gunicorn. Si el gate falla, conservar
el servicio anterior y revisar las ACL, TLS y el historial de migraciones.
Ante un rollback, comprobar la compatibilidad del commit anterior con el
esquema actual y restaurar su configuración mediante el procedimiento
autorizado. Si hay incompatibilidad, coordinar la reversión o restauración
con el DBA. Evitar migraciones inversas automáticas y credenciales
administrativas en el proceso web. Mantener CD y Auto-Deploy desactivados.

## Validación aislada y pendientes

El proceso padre prepara PostgreSQL temporal, conserva las credenciales
administrativas y coordina la fixture. Antes de enviar credenciales verifica
el certificado exacto del servidor desechable en localhost. Los subprocesos
runtime cargan Django con una lista permitida de variables, la URL de
`ev4_runtime` y sin `.env`. Comprueban la identidad efectiva y ejercitan
los flujos HTTP. Esta prueba acredita el aislamiento del entorno construido.
El aislamiento de seguridad entre procesos del mismo usuario del sistema
operativo queda fuera de su alcance.

La integración ejercita ambos comandos CLI, `bash start.sh` con un doble de
Gunicorn y la reconciliación bajo `ev4_app` sin `SUPERUSER`, con y sin
autoridad sobre el rol. La prueba `verify-full` usa un certificado temporal.
La excepción privada de Render, la separación efectiva de secretos en Render,
las ACL productivas, el tratamiento de hashes y la ejecución del workflow
remoto quedan pendientes de verificación o autorización.
