"""Базовый класс языкового адаптера и общие помощники песочницы.

Адаптер описывает полный жизненный цикл языка в песочнице:
build (записать исходник, при необходимости скомпилировать) и
run_program/run_function (выполнить один тест). Контракт запроса и ответа
между Django и runner зафиксирован в ``runner/contract.py``.

Шаблоны проверяющих обвязок лежат в ``languages/templates/`` — это ресурсы,
а не большие строки в коде.
"""

import base64
import json
import os
import re
import subprocess
from pathlib import Path

MAX_OUTPUT = 16_000
TEST_TIMEOUT = 2.0
COMPILE_TIMEOUT = 12.0

TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"

IDENTIFIER_RE = r"[A-Za-z_][A-Za-z0-9_]*"


def load_template(name):
    """Читает ресурс-шаблон проверяющей обвязки (соседняя папка templates/)."""
    return (TEMPLATE_DIR / name).read_text(encoding="utf-8")


def env_for(extra=None):
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "PYTHONIOENCODING": "utf-8",
        "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
        "DOTNET_NOLOGO": "1",
        "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
        "DOTNET_CLI_HOME": "/tmp/dotnet-home",
        "HOME": "/tmp/home",
        "LANG": "C.UTF-8",
    }
    if extra:
        env.update(extra)
    return env


def run_process(command, input_data="", cwd=None, env=None, timeout=TEST_TIMEOUT):
    proc = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=cwd,
        env=env_for(env),
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(
            input=input_data if isinstance(input_data, str) else json.dumps(input_data, ensure_ascii=False),
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        try:
            import signal

            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        stdout, stderr = proc.communicate()
        return False, "Превышено время выполнения теста (2 секунды).", True
    output = (stdout or "")[:MAX_OUTPUT]
    if proc.returncode != 0:
        error = (stderr or f"Процесс завершился с кодом {proc.returncode}")[:MAX_OUTPUT]
        return False, output or error, False
    return True, output, False


def b64_payload(value):
    return base64.b64encode(json.dumps(value, ensure_ascii=False).encode("utf-8")).decode("ascii")


def require_function_name(payload, lang_label, pattern=IDENTIFIER_RE):
    """Проверяет имя вызываемой функции; бросает RuntimeError с понятным текстом."""
    name = payload.get("function_name", "")
    if not re.fullmatch(pattern, name):
        raise RuntimeError(f"Имя функции должно быть допустимым идентификатором {lang_label}.")
    return name


def compile_or_raise(command, root, lang_label):
    """Компилирует исходник; неудача превращается в RuntimeError с выводом компилятора."""
    ok, output, timed_out = run_process(command, cwd=root, timeout=COMPILE_TIMEOUT)
    if ok:
        return
    if timed_out:
        raise RuntimeError(f"Компиляция {lang_label} превысила лимит времени.")
    raise RuntimeError(("Ошибка компиляции " + lang_label + ":\n" + output)[:MAX_OUTPUT])


def run_case(command, *, input_data="", cwd, env=None, json_output=False):
    """Выполняет один тест и нормализует результат в словарь контракта ответа."""
    ok, output, timed_out = run_process(command, input_data=input_data, cwd=cwd, env=env, timeout=TEST_TIMEOUT)
    if timed_out:
        return {"output": output, "runtime_error": True, "timed_out": True}
    if not ok:
        return {"output": output, "runtime_error": True}
    if not json_output:
        return {"output": output.strip(), "runtime_error": False}
    try:
        return {"output": json.loads(output), "runtime_error": False}
    except json.JSONDecodeError:
        return {"output": "Функция вернула значение, которое не удалось сериализовать в JSON.", "runtime_error": True}


class LanguageAdapter:
    """Интерфейс языкового адаптера песочницы."""

    name = ""

    def build(self, payload, root):
        """Записывает исходник в root (и компилирует, если язык компилируемый).

        Возвращает дескриптор сборки — непрозрачный dict, который передаётся
        в run_program/run_function.
        """
        raise NotImplementedError

    def run_program(self, compiled, input_data, test_dir):
        """Выполняет тест режима «программа» (stdin/stdout)."""
        raise NotImplementedError

    def run_function(self, compiled, payload, args, test_dir):
        """Выполняет тест режима «функция» (вызов с args, JSON-результат)."""
        raise NotImplementedError


def function_args(input_data, execution_mode):
    """Нормализует входные данные теста в список аргументов функции."""
    return input_data if isinstance(input_data, list) else [input_data]
