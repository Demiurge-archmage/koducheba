"""Проверка решений: клиент внешнего исполнителя кода (runner).

Пользовательский код никогда не исполняется в процессе Django — представление
создаёт отправку (Submission), а Celery-задача ``learning.tasks`` обращается
к runner через этот клиент.
"""

import json
import urllib.error
import urllib.request

from django.conf import settings


class RunnerError(Exception):
    pass


def execute_in_runner(payload):
    if not settings.RUNNER_TOKEN:
        raise RunnerError("Не настроен RUNNER_TOKEN для исполнителя кода.")
    request = urllib.request.Request(
        settings.RUNNER_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {settings.RUNNER_TOKEN}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=210) as response:
            result = json.loads(response.read(2 * 1024 * 1024).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read(1000).decode("utf-8", "replace")
        raise RunnerError(f"Исполнитель отклонил запрос ({exc.code}): {detail}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RunnerError("Исполнитель кода временно недоступен.") from exc
    if not isinstance(result, dict) or not isinstance(result.get("results"), list):
        raise RunnerError("Исполнитель вернул некорректный результат.")
    return result["results"]
