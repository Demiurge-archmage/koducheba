"""Контракт запроса и ответа между Django (learning/tasks.py) и runner.

Единая точка валидации входа HTTP-сервиса. Django формирует payload в
``learning.tasks.execute_submission`` по этой же схеме.

Запрос (POST /execute, JSON):

    {
        "code": str,                 # исходник решения, <= MAX_CODE символов
        "language": str,             # одно из SUPPORTED_LANGUAGES
        "execution_mode": str,       # "program" (stdin/stdout) или "function"
        "function_name": str,        # только для режима function
        "return_type": str,          # подсказка типа результата (см. learning/constants.py)
        "tests": [                   # от 1 до MAX_TESTS элементов
            {"input_data": AnyJson,   # строка stdin (program) или список args (function)
             "expected_value": AnyJson}
        ]
    }

Ответ (200, JSON):

    {"results": [
        {"passed": bool,             # выставляет runner_service при сравнении с expected
         "output": AnyJson,         # stdout (program, строка) или возвращённое значение (function)
         "expected": AnyJson,       # эхо expected_value теста
         "runtime_error": bool}     # только при сбое выполнения/компиляции
    ]}
"""

import re

SUPPORTED_LANGUAGES = ("python", "javascript", "csharp", "java", "cpp", "rust")
EXECUTION_MODES = ("program", "function")
RETURN_TYPES = ("any", "number", "string", "boolean", "array", "object", "null")

MAX_CODE = 50_000
MIN_TESTS = 1
MAX_TESTS = 50
FUNCTION_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def validate_request(data):
    """Проверяет payload запроса и возвращает его; бросает ValueError с кратким текстом."""
    if not isinstance(data, dict):
        raise ValueError("request must be an object")
    code, language, tests = data.get("code"), data.get("language"), data.get("tests")
    if not isinstance(code, str) or len(code) > MAX_CODE:
        raise ValueError("invalid code")
    if language not in SUPPORTED_LANGUAGES:
        raise ValueError("invalid language or tests")
    if not isinstance(tests, list) or not MIN_TESTS <= len(tests) <= MAX_TESTS:
        raise ValueError("invalid language or tests")
    if not all(isinstance(test, dict) and "expected_value" in test for test in tests):
        raise ValueError("invalid tests")
    mode = data.get("execution_mode")
    if mode not in EXECUTION_MODES:
        raise ValueError("invalid execution mode")
    if mode == "function":
        name = data.get("function_name")
        if not isinstance(name, str) or not FUNCTION_NAME_RE.fullmatch(name):
            raise ValueError("invalid function name")
    return data
