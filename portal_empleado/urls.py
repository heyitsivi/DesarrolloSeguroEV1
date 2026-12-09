
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path
from django.views.generic import RedirectView


urlpatterns = [
    # Redirigir la página principal al login
    path(
        '',
        RedirectView.as_view(
            pattern_name='login',
            permanent=False
        ),
        name='inicio'
    ),

    # Panel de administración
    path('admin/', admin.site.urls),

    # Inicio de sesión
    path(
        'login/',
        auth_views.LoginView.as_view(
            template_name='empleados/login.html'
        ),
        name='login'
    ),

    # Rutas del módulo de vacaciones
    path('vacaciones/', include('vacaciones.urls')),
    path('api/v1/', include('vacaciones.api_urls')),
    path('liquidaciones/', include('liquidaciones.urls')),

    # Cierre de sesión
    path(
        'logout/',
        auth_views.LogoutView.as_view(),
        name='logout'
    ),

    # Rutas del módulo de empleados
    path('', include('empleados.urls')),
]


# Servir archivos estáticos durante el desarrollo
if settings.DEBUG:
    urlpatterns += static(
        settings.STATIC_URL,
        document_root=settings.BASE_DIR / 'empleados' / 'static'
    )
