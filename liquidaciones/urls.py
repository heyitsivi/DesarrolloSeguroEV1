from django.urls import path

from . import views

app_name = "liquidaciones"

urlpatterns = [
    path("", views.listado, name="listado"),
]
