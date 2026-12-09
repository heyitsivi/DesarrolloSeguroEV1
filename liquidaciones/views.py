from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .models import Liquidacion


@never_cache
@login_required
@require_safe
def listado(request):
    liquidaciones = Liquidacion.objects.filter(empleado=request.user)
    return render(
        request,
        "liquidaciones/listado.html",
        {"liquidaciones": liquidaciones},
    )
