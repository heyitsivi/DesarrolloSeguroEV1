import re
from datetime import UTC, date

from django.http import JsonResponse

from .models import SolicitudVacaciones


PAGINA_MAXIMA = 100
TAMANO_MAXIMO = 50


def _entero(query, nombre, predeterminado, maximo):
    valores = query.getlist(nombre)
    if not valores:
        return predeterminado
    valor = valores[0]
    if len(valores) != 1 or len(valor) > len(str(maximo)) or not re.fullmatch(r"[0-9]+", valor):
        raise ValueError
    numero = int(valor)
    if not 1 <= numero <= maximo:
        raise ValueError
    return numero


def _anio(query):
    valores = query.getlist("anio")
    if not valores:
        return None
    valor = valores[0]
    if len(valores) != 1 or len(valor) != 4 or not re.fullmatch(r"[0-9]{4}", valor):
        raise ValueError
    if valor == "0000":
        raise ValueError
    return int(valor)


def _respuesta(request, datos, *, status=200):
    respuesta = JsonResponse(datos, status=status, headers={"Cache-Control": "private, no-store"})
    if request.method == "HEAD":
        respuesta["Content-Length"] = str(len(respuesta.content))
        respuesta.content = b""
    return respuesta


def _error(request, status, codigo, mensaje):
    return _respuesta(request, {"error": {"codigo": codigo, "mensaje": mensaje}}, status=status)


def listado(request):
    if request.method not in ("GET", "HEAD"):
        respuesta = _error(request, 405, "metodo_no_permitido", "El método solicitado no está permitido.")
        respuesta["Allow"] = "GET, HEAD"
        return respuesta

    if not request.user.is_authenticated:
        return _error(request, 403, "autenticacion_requerida", "Debes iniciar sesión.")

    try:
        if set(request.GET) - {"pagina", "tamano", "anio"}:
            raise ValueError
        pagina = _entero(request.GET, "pagina", 1, PAGINA_MAXIMA)
        tamano = _entero(request.GET, "tamano", 20, TAMANO_MAXIMO)
        anio = _anio(request.GET)
    except ValueError:
        return _error(request, 400, "parametros_invalidos", "Los parámetros de consulta no son válidos.")

    solicitudes = SolicitudVacaciones.objects.filter(empleado=request.user)
    if anio is not None:
        solicitudes = solicitudes.filter(fecha_inicio__range=(date(anio, 1, 1), date(anio, 12, 31)))

    inicio = (pagina - 1) * tamano
    filas = list(
        solicitudes.order_by("-fecha_solicitud", "-pk")
        .values("fecha_inicio", "fecha_termino", "fecha_solicitud")[inicio:inicio + tamano + 1]
    )
    resultados = [
        {
            "fecha_inicio": fila["fecha_inicio"].isoformat(),
            "fecha_termino": fila["fecha_termino"].isoformat(),
            "fecha_solicitud": fila["fecha_solicitud"].astimezone(UTC).isoformat().replace("+00:00", "Z"),
        }
        for fila in filas[:tamano]
    ]
    return _respuesta(request, {
        "resultados": resultados,
        "paginacion": {
            "pagina": pagina,
            "tamano": tamano,
            "hay_mas": pagina < PAGINA_MAXIMA and len(filas) > tamano,
        },
    })
