"""Rate limiting по IP для чувствительных POST-эндпоинтов.

Счётчик живёт в кэше Django (Redis в контейнерной сборке, локальная память
в разработке). При превышении лимита JSON-эндпоинты отвечают 429, обычные
формы — сообщением и перенаправлением обратно на страницу.
"""

import functools

from django.contrib import messages
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import redirect


def client_ip(request):
    """IP клиента с учётом reverse proxy; берём первый адрес из X-Forwarded-For."""
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "unknown")


def rate_limit(
    key_prefix, limit, window_seconds, message="Слишком много попыток. Подождите несколько минут и попробуйте снова."
):
    """Ограничивает число POST-запросов с одного IP: limit раз за window_seconds."""

    def decorator(view):
        @functools.wraps(view)
        def wrapper(request, *args, **kwargs):
            if request.method != "POST":
                return view(request, *args, **kwargs)
            cache_key = f"rl:{key_prefix}:{client_ip(request)}"
            count = cache.get(cache_key, 0)
            if count >= limit:
                wants_json = (
                    "application/json" in request.headers.get("Accept", "")
                    or request.content_type == "application/json"
                )
                if wants_json:
                    return JsonResponse({"error": message}, status=429)
                messages.error(request, message)
                return redirect(request.path)
            cache.set(cache_key, count + 1, window_seconds)
            return view(request, *args, **kwargs)

        return wrapper

    return decorator
