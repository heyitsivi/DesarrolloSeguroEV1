from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import Client, TestCase
from django.urls import reverse

from .models import Liquidacion


class ConsultaLiquidacionesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        usuarios = get_user_model().objects
        cls.empleado_a = usuarios.create_user(username="empleado_a_ficticio")
        cls.empleado_b = usuarios.create_user(username="empleado_b_ficticio")
        cls.sin_liquidaciones = usuarios.create_user(username="sin_liquidaciones")
        cls.anterior = Liquidacion.objects.create(
            empleado=cls.empleado_a, periodo=date(2026, 1, 1), monto_liquido=Decimal("123401.25")
        )
        cls.reciente = Liquidacion.objects.create(
            empleado=cls.empleado_a, periodo=date(2026, 3, 1), monto_liquido=Decimal("123403.25")
        )
        cls.ajena = Liquidacion.objects.create(
            empleado=cls.empleado_b, periodo=date(2026, 3, 1), monto_liquido=Decimal("987604.75")
        )

    def setUp(self):
        self.url = reverse("liquidaciones:listado")

    def test_a_ve_solo_sus_liquidaciones_en_orden_descendente(self):
        self.client.force_login(self.empleado_a)
        respuesta = self.client.get(self.url)

        self.assertQuerySetEqual(respuesta.context["liquidaciones"], [self.reciente, self.anterior])
        self.assertContains(respuesta, "Cerrar sesi\u00f3n")
        self.assertContains(respuesta, "Per\u00edodo")
        self.assertContains(respuesta, "Monto l\u00edquido")
        self.assertContains(respuesta, "$123403.25")
        self.assertContains(respuesta, "$123401.25")
        self.assertNotContains(respuesta, "$987604.75")
        contenido = respuesta.content.decode()
        self.assertLess(contenido.index("03/2026"), contenido.index("01/2026"))

    def test_b_ve_solo_su_liquidacion(self):
        self.client.force_login(self.empleado_b)
        respuesta = self.client.get(self.url)

        self.assertQuerySetEqual(respuesta.context["liquidaciones"], [self.ajena])
        self.assertContains(respuesta, "$987604.75")
        self.assertNotContains(respuesta, "$123403.25")
        self.assertNotContains(respuesta, "$123401.25")

    def test_usuario_anonimo_es_redirigido_al_login(self):
        self.assertRedirects(self.client.get(self.url), f"{reverse('login')}?next={self.url}")

    def test_usuario_sin_liquidaciones(self):
        self.client.force_login(self.sin_liquidaciones)
        respuesta = self.client.get(self.url)

        self.assertContains(respuesta, "Todav\u00eda no tienes liquidaciones registradas.")
        self.assertContains(respuesta, f'href="{reverse("perfil")}"')
        self.assertQuerySetEqual(respuesta.context["liquidaciones"], [])

    def test_identificadores_del_cliente_no_cambian_el_propietario(self):
        self.client.force_login(self.empleado_a)
        respuesta = self.client.get(
            self.url,
            {"empleado": self.empleado_b.pk, "empleado_id": self.empleado_b.pk, "id": self.ajena.pk},
        )

        self.assertQuerySetEqual(respuesta.context["liquidaciones"], [self.reciente, self.anterior])
        self.assertNotContains(respuesta, "$987604.75")
        self.assertEqual(self.client.get(f"{self.url}{self.ajena.pk}/").status_code, 404)

    def test_head_autenticado_devuelve_cuerpo_vacio_y_cache_privada(self):
        self.client.force_login(self.empleado_a)
        respuesta = self.client.head(self.url)

        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.content, b"")
        self.assert_cache_privada(respuesta)

    def test_metodos_no_permitidos(self):
        self.client.force_login(self.empleado_a)
        for metodo in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"):
            with self.subTest(metodo=metodo):
                respuesta = self.client.generic(metodo, self.url)
                self.assertEqual(respuesta.status_code, 405)
                self.assertEqual(respuesta["Allow"], "GET, HEAD")

    def test_post_autenticado_sin_token_es_rechazado_por_csrf(self):
        cliente = Client(enforce_csrf_checks=True)
        cliente.force_login(self.empleado_a)

        respuesta = cliente.post(self.url)

        self.assertEqual(respuesta.status_code, 403)

    def test_respuesta_privada_no_se_almacena_en_cache(self):
        self.client.force_login(self.empleado_a)
        respuesta = self.client.get(self.url)

        self.assert_cache_privada(respuesta)
        self.assertIn("Content-Security-Policy", respuesta)
        politica = respuesta["Content-Security-Policy"]
        directivas = {directiva.strip() for directiva in politica.split(";")}
        self.assertIn("frame-ancestors 'none'", directivas)
        self.assertIn("object-src 'none'", directivas)

    def assert_cache_privada(self, respuesta):
        directivas = {valor.strip() for valor in respuesta["Cache-Control"].split(",")}
        self.assertTrue({"private", "no-store", "no-cache"}.issubset(directivas))

    def test_perfil_enlaza_el_listado(self):
        self.client.force_login(self.empleado_a)
        respuesta = self.client.get(reverse("perfil"))
        self.assertContains(respuesta, f'href="{self.url}"')
        self.assertContains(respuesta, "M\u00f3dulos del portal")

    def test_restricciones_rechazan_registros_invalidos(self):
        casos = [
            (date(2026, 1, 1), Decimal("100.00")),
            (date(2026, 4, 1), Decimal("-0.01")),
            (date(2026, 4, 2), Decimal("100.00")),
        ]
        for periodo, monto in casos:
            with self.subTest(periodo=periodo, monto=monto):
                liquidacion = Liquidacion(
                    empleado=self.empleado_a, periodo=periodo, monto_liquido=monto
                )
                with self.assertRaises(ValidationError):
                    liquidacion.full_clean()
                with self.assertRaises(IntegrityError), transaction.atomic():
                    liquidacion.save()

    def test_monto_cero_es_valido(self):
        liquidacion = Liquidacion(
            empleado=self.empleado_a, periodo=date(2026, 4, 1), monto_liquido=Decimal("0")
        )
        liquidacion.full_clean()
        liquidacion.save()
        liquidacion.refresh_from_db()
        self.assertEqual(liquidacion.monto_liquido, Decimal("0.00"))
        self.assertEqual(str(liquidacion), "Liquidaci\u00f3n 2026-04")
