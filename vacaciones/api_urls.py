from django.urls import path

from . import api


app_name = "vacaciones_api"

urlpatterns = [
    path("vacaciones/", api.listado, name="listado"),
]
