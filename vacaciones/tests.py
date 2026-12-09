import re
from datetime import UTC, date, datetime, timedelta, timezone
from unittest.mock import patch
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from .models import SolicitudVacaciones


class VacacionesAPITest(TestCase):
    @classmethod
    def setUpTestData(cls):
        usuarios = get_user_model().objects
        cls.a = usuarios.create_user(username="empleado_a_ficticio")
        cls.b = usuarios.create_user(username="empleado_b_ficticio")
        cls.sin_solicitudes = usuarios.create_user(username="sin_solicitudes")
        cls.staff = usuarios.create_user(username="staff_ficticio", is_staff=True)
        cls.superusuario = usuarios.create_user(
            username="admin_ficticio", is_staff=True, is_superuser=True
        )
        cls.a1 = cls.crear(cls.a, 11)
        cls.b1 = cls.crear(cls.b, 21)
        cls.staff1 = cls.crear(cls.staff, 24)
        cls.super1 = cls.crear(cls.superusuario, 26)

    @staticmethod
    def crear(empleado, dia):
        return SolicitudVacaciones.objects.create(
            empleado=empleado, fecha_inicio=date(2027, 1, dia),
            fecha_termino=date(2027, 1, dia), motivo="motivo-ficticio-reservado",
        )

    def setUp(self):
        self.url = reverse("vacaciones_api:listado")

    def comprobar_json(self, respuesta, status):
        self.assertEqual(respuesta.status_code, status)
        self.assertEqual(respuesta["Content-Type"], "application/json")
        self.assertEqual(respuesta["Cache-Control"], "private, no-store")
        return respuesta.json()

    def comprobar_error(self, respuesta, status, codigo, mensaje, *, valor_reflejado=None):
        datos = self.comprobar_json(respuesta, status)
        self.assertEqual(set(datos), {"error"})
        error = datos["error"]
        self.assertEqual(set(error), {"codigo", "mensaje"})
        self.assertEqual(error["codigo"], codigo)
        self.assertEqual(error["mensaje"], mensaje)
        textos = (
            "Traceback", "motivo-ficticio-reservado",
            self.a.username, self.b.username, self.staff.username, self.superusuario.username,
        )
        for texto in textos:
            self.assertNotIn(texto, error["mensaje"])
            self.assertNotContains(respuesta, texto, status_code=status)
        if valor_reflejado is not None:
            self.assertNotIn(valor_reflejado, error["mensaje"])
            self.assertNotContains(respuesta, valor_reflejado, status_code=status)

    def consultas_de_solicitudes(self, captura):
        # Excluir las consultas de autenticacion por sesion y usuario.
        tabla = SolicitudVacaciones._meta.db_table
        patron = rf"\b{re.escape(tabla)}\b"
        return [consulta["sql"] for consulta in captura if re.search(patron, consulta["sql"], re.I)]

    def test_aislamiento_bidireccional_y_cuentas_privilegiadas(self):
        for usuario, propia in (
            (self.a, self.a1), (self.b, self.b1),
            (self.staff, self.staff1), (self.superusuario, self.super1),
        ):
            with self.subTest(usuario=usuario.username):
                self.client.force_login(usuario)
                respuesta = self.client.get(self.url)
                datos = self.comprobar_json(respuesta, 200)
                self.assertEqual(datos["resultados"], [{
                    "fecha_inicio": propia.fecha_inicio.isoformat(),
                    "fecha_termino": propia.fecha_termino.isoformat(),
                    "fecha_solicitud": propia.fecha_solicitud.isoformat().replace("+00:00", "Z"),
                }])
                self.assertEqual(datos["paginacion"], {"pagina": 1, "tamano": 20, "hay_mas": False})
                self.assertNotContains(respuesta, usuario.username)
                self.assertNotContains(respuesta, propia.motivo)
                self.client.logout()

    def test_formato_fecha_y_utc(self):
        instante = datetime(2026, 12, 7, 11, 30, tzinfo=timezone(timedelta(hours=-3)))
        SolicitudVacaciones.objects.filter(pk=self.a1.pk).update(fecha_solicitud=instante)
        self.client.force_login(self.a)
        esperado = {
            "fecha_inicio": "2027-01-11",
            "fecha_termino": "2027-01-11",
            "fecha_solicitud": "2026-12-07T14:30:00Z",
        }
        with self.subTest(origen="base de datos"):
            fila, = self.comprobar_json(self.client.get(self.url), 200)["resultados"]
            self.assertEqual(fila, esperado)

        # Entregar el offset original a la vista sin pasar por la normalizacion de la base.
        with self.subTest(origen="fila con offset"), patch.object(
            SolicitudVacaciones.objects, "filter"
        ) as filtrar:
            proyeccion = filtrar.return_value.order_by.return_value.values.return_value
            proyeccion.__getitem__.return_value = [{
                "fecha_inicio": self.a1.fecha_inicio,
                "fecha_termino": self.a1.fecha_termino,
                "fecha_solicitud": instante,
            }]
            fila, = self.comprobar_json(self.client.get(self.url), 200)["resultados"]
            self.assertEqual(fila, esperado)

    def test_anonimo_y_cookie_invalida(self):
        for cookie in (None, "sesion-invalida"):
            with self.subTest(cookie=cookie):
                if cookie:
                    self.client.cookies[settings.SESSION_COOKIE_NAME] = cookie
                self.comprobar_error(
                    self.client.get(self.url), 403, "autenticacion_requerida", "Debes iniciar sesi\u00f3n."
                )

    def test_sesion_expirada(self):
        self.client.force_login(self.a)
        sesion = self.client.session
        sesion.set_expiry(-1)
        sesion.save()
        self.comprobar_error(
            self.client.get(self.url), 403, "autenticacion_requerida", "Debes iniciar sesi\u00f3n."
        )

    def test_usuario_sin_solicitudes_y_pagina_vacia(self):
        for usuario, parametros in ((self.sin_solicitudes, {}), (self.a, {"pagina": 2})):
            with self.subTest(parametros=parametros):
                self.client.force_login(usuario)
                datos = self.comprobar_json(self.client.get(self.url, parametros), 200)
                self.assertEqual(datos["resultados"], [])
                self.assertFalse(datos["paginacion"]["hay_mas"])
                self.client.logout()

    def test_paginacion_propia_y_orden_con_empates(self):
        a2 = self.crear(self.a, 12)
        a3 = self.crear(self.a, 13)
        instante = datetime(2026, 12, 7, tzinfo=UTC)
        SolicitudVacaciones.objects.filter(pk__in=[self.a1.pk, a3.pk]).update(
            fecha_solicitud=instante
        )
        SolicitudVacaciones.objects.filter(pk=a2.pk).update(
            fecha_solicitud=instante + timedelta(days=1)
        )
        self.client.force_login(self.a)
        for pagina, dia, hay_mas in ((1, 12, True), (2, 13, True), (3, 11, False)):
            with self.subTest(pagina=pagina):
                with CaptureQueriesContext(connection) as captura:
                    respuesta = self.client.get(self.url, {"pagina": pagina, "tamano": 1})
                consulta, = self.consultas_de_solicitudes(captura)
                self.assertNotRegex(consulta.upper(), r"\bCOUNT\s*\(")
                self.assertRegex(consulta.upper(), r"\bLIMIT\s+2\b")
                datos = self.comprobar_json(respuesta, 200)
                self.assertEqual(
                    [fila["fecha_inicio"] for fila in datos["resultados"]], [f"2027-01-{dia}"]
                )
                self.assertEqual(
                    datos["paginacion"], {"pagina": pagina, "tamano": 1, "hay_mas": hay_mas}
                )

    def test_limites_validos_y_pagina_100_sin_continuacion(self):
        SolicitudVacaciones.objects.bulk_create([
            SolicitudVacaciones(
                empleado=self.a, fecha_inicio=date(2027, 2, 1), fecha_termino=date(2027, 2, 1),
                motivo="ficticio",
            )
            for _ in range(100)
        ])
        self.client.force_login(self.a)
        with CaptureQueriesContext(connection) as captura:
            respuesta = self.client.get(self.url, {"pagina": 1, "tamano": 50})
        consulta, = self.consultas_de_solicitudes(captura)
        self.assertNotRegex(consulta.upper(), r"\bCOUNT\s*\(")
        self.assertRegex(consulta.upper(), r"\bLIMIT\s+51\b")
        primera = self.comprobar_json(respuesta, 200)
        self.assertEqual(len(primera["resultados"]), 50)
        self.assertTrue(primera["paginacion"]["hay_mas"])
        ultima = self.comprobar_json(self.client.get(self.url, {"pagina": 100, "tamano": 1}), 200)
        self.assertEqual(len(ultima["resultados"]), 1)
        self.assertFalse(ultima["paginacion"]["hay_mas"])

    def test_rechaza_parametros_invalidos_y_selectores_de_propietario(self):
        self.client.force_login(self.a)
        marca = "entrada-ficticia-no-reflejada"
        casos = [
            [("pagina", valor)]
            for valor in ("", "-1", "0", "1.5", "101", "9" * 100, "\u0661", "+1", " 1")
        ] + [
            [("tamano", "51")], [("tamano", "0")], [("pagina", "1"), ("pagina", "1")],
            [("tamano", "1"), ("tamano", "2")], [("desconocido", marca)],
            [("pagina", marca)], [("pagina", "1"), ("pagina", marca)],
            [("empleado", self.b.pk)], [("empleado_id", self.b.pk)],
            [("id", self.b1.pk)], [("estado", "pendiente")],
        ]
        for parametros in casos:
            with self.subTest(parametros=parametros):
                with CaptureQueriesContext(connection) as captura:
                    respuesta = self.client.get(f"{self.url}?{urlencode(parametros)}")
                self.assertEqual(self.consultas_de_solicitudes(captura), [])
                self.comprobar_error(
                    respuesta, 400, "parametros_invalidos",
                    "Los par\u00e1metros de consulta no son v\u00e1lidos.",
                    valor_reflejado=marca,
                )
        self.assertEqual(self.client.get(f"{self.url}{self.b1.pk}/").status_code, 404)

    def test_head_conserva_estado_y_cabeceras_sin_cuerpo(self):
        for autenticado, parametros, status in (
            (False, {}, 403), (True, {}, 200), (True, {"pagina": 0}, 400),
        ):
            with self.subTest(autenticado=autenticado, parametros=parametros):
                if autenticado:
                    self.client.force_login(self.a)
                get = self.client.get(self.url, parametros)
                head = self.client.head(self.url, parametros)
                self.assertEqual(get.status_code, status)
                self.assertEqual(head.status_code, status)
                self.assertEqual(head.content, b"")
                for cabecera in ("Content-Type", "Cache-Control"):
                    self.assertEqual(head[cabecera], get[cabecera])
                self.assertEqual(head["Content-Length"], str(len(get.content)))

    def test_metodos_no_permitidos(self):
        self.client.force_login(self.a)
        for metodo in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"):
            with self.subTest(metodo=metodo):
                respuesta = self.client.generic(metodo, self.url)
                self.comprobar_error(
                    respuesta, 405, "metodo_no_permitido", "El m\u00e9todo solicitado no est\u00e1 permitido."
                )
                self.assertEqual(respuesta["Allow"], "GET, HEAD")

    def test_post_sin_token_es_rechazado_por_csrf(self):
        cliente = Client(enforce_csrf_checks=True)
        cliente.force_login(self.a)
        self.assertEqual(cliente.post(self.url).status_code, 403)

    def test_post_con_token_valido_llega_a_la_restriccion_de_metodos(self):
        cliente = Client(enforce_csrf_checks=True)
        cliente.force_login(self.a)
        formulario = cliente.get(reverse("solicitar_vacaciones"))
        self.assertEqual(formulario.status_code, 200)
        token = str(formulario.context["csrf_token"])

        respuesta = cliente.post(self.url, {"csrfmiddlewaretoken": token})

        self.comprobar_error(
            respuesta, 405, "metodo_no_permitido", "El m\u00e9todo solicitado no est\u00e1 permitido."
        )
        self.assertEqual(respuesta["Allow"], "GET, HEAD")

    def test_formulario_html_crea_solicitud_visible_en_listado_y_api(self):
        self.client.force_login(self.a)
        formulario = reverse("solicitar_vacaciones")
        listado = reverse("mis_solicitudes")
        self.assertEqual(self.client.get(formulario).status_code, 200)
        respuesta = self.client.post(formulario, {
            "fecha_inicio": "2027-02-12",
            "fecha_termino": "2027-02-15",
            "motivo": "solicitud-ficticia-html",
        })
        self.assertRedirects(respuesta, listado)
        html = self.client.get(listado)
        self.assertContains(html, "solicitud-ficticia-html")
        self.assertNotIn(self.b1, html.context["solicitudes"])
        api = self.client.get(self.url)
        datos = self.comprobar_json(api, 200)
        self.assertEqual(datos["resultados"][0]["fecha_inicio"], "2027-02-12")
        self.assertNotContains(api, "solicitud-ficticia-html")

    def test_filtro_anio_clasifica_por_fecha_inicio_e_incluye_limites(self):
        anterior = SolicitudVacaciones.objects.create(
            empleado=self.a, fecha_inicio=date(2026, 12, 31),
            fecha_termino=date(2027, 1, 2), motivo="ficticio",
        )
        fin = SolicitudVacaciones.objects.create(
            empleado=self.a, fecha_inicio=date(2027, 12, 31),
            fecha_termino=date(2028, 1, 2), motivo="ficticio",
        )
        inicio = self.crear(self.a, 1)
        siguiente = SolicitudVacaciones.objects.create(
            empleado=self.a, fecha_inicio=date(2028, 1, 1),
            fecha_termino=date(2028, 1, 1), motivo="ficticio",
        )
        self.client.force_login(self.a)
        for parametros, esperadas in (
            ({}, [siguiente, inicio, fin, anterior, self.a1]),
            ({"anio": "2026"}, [anterior]),
            ({"anio": "2027"}, [inicio, fin, self.a1]),
            ({"anio": "2028"}, [siguiente]),
            ({"anio": "2029"}, []),
        ):
            with self.subTest(parametros=parametros):
                respuesta = self.comprobar_json(self.client.get(self.url, parametros), 200)
                self.assertEqual(set(respuesta), {"resultados", "paginacion"})
                self.assertEqual(respuesta["resultados"], [{
                    "fecha_inicio": solicitud.fecha_inicio.isoformat(),
                    "fecha_termino": solicitud.fecha_termino.isoformat(),
                    "fecha_solicitud": solicitud.fecha_solicitud.isoformat().replace("+00:00", "Z"),
                } for solicitud in esperadas])
                self.assertEqual(respuesta["paginacion"], {"pagina": 1, "tamano": 20, "hay_mas": False})

    def test_filtro_anio_admite_los_extremos_del_calendario(self):
        self.client.force_login(self.a)
        for anio, limite in (("0001", date(1, 1, 1)), ("9999", date(9999, 12, 31))):
            with self.subTest(anio=anio):
                SolicitudVacaciones.objects.create(
                    empleado=self.a, fecha_inicio=limite, fecha_termino=limite, motivo="ficticio"
                )
                datos = self.comprobar_json(self.client.get(self.url, {"anio": anio}), 200)
                self.assertEqual([r["fecha_inicio"] for r in datos["resultados"]], [limite.isoformat()])

    def test_filtro_anio_pagina_resultados_propios_ordenados_sin_count(self):
        empate = self.crear(self.a, 12)
        instante = datetime(2026, 12, 7, tzinfo=UTC)
        SolicitudVacaciones.objects.filter(pk__in=[self.a1.pk, empate.pk]).update(
            fecha_solicitud=instante
        )
        SolicitudVacaciones.objects.create(
            empleado=self.a, fecha_inicio=date(2028, 1, 1),
            fecha_termino=date(2028, 1, 1), motivo="ficticio",
        )
        self.client.force_login(self.a)
        for pagina, fechas, hay_mas in (
            (1, ["2027-01-12"], True), (2, ["2027-01-11"], False), (3, [], False),
        ):
            with self.subTest(pagina=pagina):
                with CaptureQueriesContext(connection) as captura:
                    respuesta = self.client.get(self.url, {"anio": "2027", "pagina": pagina, "tamano": 1})
                consulta, = self.consultas_de_solicitudes(captura)
                self.assertNotRegex(consulta.upper(), r"\bCOUNT\s*\(")
                self.assertRegex(consulta.upper(), r"\bLIMIT\s+2\b")
                datos = self.comprobar_json(respuesta, 200)
                self.assertEqual([r["fecha_inicio"] for r in datos["resultados"]], fechas)
                self.assertEqual(
                    datos["paginacion"], {"pagina": pagina, "tamano": 1, "hay_mas": hay_mas}
                )

    def test_filtro_anio_conserva_aislamiento_incluso_para_roles_privilegiados(self):
        for usuario, propia in (
            (self.a, self.a1), (self.b, self.b1),
            (self.staff, self.staff1), (self.superusuario, self.super1),
        ):
            with self.subTest(usuario=usuario.username):
                self.client.force_login(usuario)
                datos = self.comprobar_json(self.client.get(self.url, {"anio": "2027"}), 200)
                self.assertEqual([r["fecha_inicio"] for r in datos["resultados"]],
                                 [propia.fecha_inicio.isoformat()])
                self.client.logout()

    def test_filtro_anio_exige_sesion_valida(self):
        for cookie in (None, "sesion-invalida"):
            with self.subTest(cookie=cookie):
                if cookie:
                    self.client.cookies[settings.SESSION_COOKIE_NAME] = cookie
                respuesta = self.client.get(self.url, {"anio": "2027"})
                self.comprobar_error(
                    respuesta, 403, "autenticacion_requerida", "Debes iniciar sesi\u00f3n."
                )

    def test_filtro_anio_rechaza_entradas_invalidas_sin_consultar_solicitudes(self):
        self.client.force_login(self.a)
        marca = "valor-ficticio-no-reflejado"
        casos = [
            [("anio", valor)]
            for valor in ("", "0000", "027", "02027", marca, "2027.0", "-027", "+027",
                          " 027", "2027 ", "\u0662\u0660\u0662\u0667", "9" * 100)
        ] + [
            [("anio", "2027"), (nombre, valor)]
            for nombre, valor in (
                ("anio", "2027"), ("anio", "2028"), ("empleado", self.b.pk),
                ("empleado_id", self.b.pk), ("id", self.b1.pk), ("desconocido", marca),
            )
        ]
        for parametros in casos:
            with self.subTest(parametros=parametros):
                with CaptureQueriesContext(connection) as captura:
                    respuesta = self.client.get(f"{self.url}?{urlencode(parametros)}")
                self.assertEqual(self.consultas_de_solicitudes(captura), [])
                self.comprobar_error(
                    respuesta, 400, "parametros_invalidos",
                    "Los par\u00e1metros de consulta no son v\u00e1lidos.",
                    valor_reflejado=marca,
                )

    def test_head_con_filtro_anio_conserva_cabeceras_y_cuerpo_vacio(self):
        self.client.force_login(self.a)
        for anio, status in (("2027", 200), ("0000", 400)):
            with self.subTest(anio=anio):
                get = self.client.get(self.url, {"anio": anio})
                head = self.client.head(self.url, {"anio": anio})
                self.comprobar_json(get, status)
                self.assertEqual(head.status_code, status)
                self.assertEqual(head.content, b"")
                self.assertEqual(head["Content-Length"], str(len(get.content)))
                for cabecera in ("Content-Type", "Cache-Control"):
                    self.assertEqual(head[cabecera], get[cabecera])
