"""
URL configuration for learning_project project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("learning.urls")),
]

# Кастомные страницы ошибок.
handler400 = "learning.views.error_400"
handler403 = "learning.views.error_403"
handler404 = "learning.views.error_404"
handler500 = "learning.views.error_500"

# Панель отладки запросов: только при DEBUG=1 и явном DEBUG_TOOLBAR=1.
from django.conf import settings  # noqa: E402

if settings.DEBUG and "debug_toolbar" in settings.INSTALLED_APPS:
    urlpatterns.insert(0, path("__debug__/", include("debug_toolbar.urls")))
