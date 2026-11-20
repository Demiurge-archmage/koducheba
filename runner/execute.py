"""Compile/run a student submission inside one restricted, networkless container.

Оркестратор песочницы: разбирает payload (контракт — runner/contract.py),
строит решение через языковой адаптер (runner/languages/) и выполняет тесты.
Вся языко-специфичная логика живёт в адаптерах; добавление языка не требует
менять этот файл.
"""

import base64
import json
import os
import tempfile
import time

# execute.py выполняется двумя способами: скриптом в контейнере-песочнице
# (/app в sys.path) и модулем пакета runner в тестах — отсюда двойной импорт.
if __package__:
    from .languages import SUPPORTED, get_adapter
    from .languages.base import MAX_OUTPUT, function_args
    from .languages.base import run_process as run_process
else:
    from languages import SUPPORTED, get_adapter
    from languages.base import MAX_OUTPUT, function_args
    from languages.base import run_process as run_process


def compile_submission(payload, root):
    """Строит решение адаптером языка; неудача — RuntimeError с выводом компилятора."""
    return get_adapter(payload["language"]).build(payload, root)


def execute_test(payload, compiled, test, test_index):
    """Выполняет один тест собранного решения; ошибки не прерывают остальные тесты."""
    adapter = get_adapter(payload["language"])
    mode = payload["execution_mode"]
    input_data = test.get("input_data", "" if mode == "program" else [])
    with tempfile.TemporaryDirectory(prefix=f"test-{test_index}-", dir="/tmp") as test_dir:
        if mode == "program":
            return adapter.run_program(compiled, input_data, test_dir)
        return adapter.run_function(compiled, payload, function_args(input_data, mode), test_dir)


def main():
    payload = json.loads(base64.b64decode(os.environ["PAYLOAD_B64"]).decode("utf-8"))
    tests = payload.get("tests") or []
    started = time.monotonic()
    try:
        if payload.get("language") not in SUPPORTED:
            raise RuntimeError("Выбран неподдерживаемый язык.")
        if not tests:
            raise RuntimeError("Для задачи не настроены тесты.")
        with tempfile.TemporaryDirectory(prefix="submission-", dir="/tmp") as build_dir:
            compiled = compile_submission(payload, build_dir)
            results = []
            for index, test in enumerate(tests, start=1):
                try:
                    result = execute_test(payload, compiled, test, index)
                except BaseException as exc:
                    result = {"output": f"Ошибка выполнения: {str(exc)[:1000]}", "runtime_error": True}
                result["expected"] = test.get("expected_value")
                results.append(result)
        print(
            json.dumps(
                {"results": results, "duration_ms": round((time.monotonic() - started) * 1000)},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
    except BaseException as exc:
        message = str(exc)[:MAX_OUTPUT]
        print(
            json.dumps(
                {
                    "results": [
                        {"output": message, "runtime_error": True, "expected": test.get("expected_value")}
                        for test in tests
                    ],
                    "duration_ms": round((time.monotonic() - started) * 1000),
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )


if __name__ == "__main__":
    main()
