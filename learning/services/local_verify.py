"""Сверка на сервере результатов, выполненных локально на ПК клиента.

Правила сравнения повторяют ``runner/runner_service.py`` (``check_passed``), а
маскирование карточек результатов — ``learning/tasks.py``: детали по скрытым тестам
и ответы ученику в ответе API не раскрываются.
"""

from ..models import TestCase

MAX_STORED_OUTPUT_CHARS = 65_536


def strict_equal(actual, expected):
    if isinstance(actual, bool) or isinstance(expected, bool):
        return type(actual) is type(expected) and actual == expected
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        return actual == expected
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(strict_equal(a, b) for a, b in zip(actual, expected, strict=True))
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(strict_equal(actual[key], expected[key]) for key in actual)
    return type(actual) is type(expected) and actual == expected


def matches_return_type(value, expected_type):
    checks = {
        "any": lambda: True,
        "number": lambda: isinstance(value, (int, float)) and not isinstance(value, bool),
        "string": lambda: isinstance(value, str),
        "boolean": lambda: isinstance(value, bool),
        "array": lambda: isinstance(value, list),
        "object": lambda: isinstance(value, dict),
        "null": lambda: value is None,
    }
    if expected_type in checks:
        return checks[expected_type]()
    return False


def compare_output(execution_mode, return_type, expected_value, raw_item):
    """Сравнивает только фактический вывод, игнорируя любые поля ``passed`` от клиента."""
    if not isinstance(raw_item, dict) or raw_item.get("runtime_error") is True:
        return False
    actual = raw_item.get("output")
    if execution_mode == "program":
        return isinstance(actual, str) and actual.strip() == str(expected_value).strip()
    return matches_return_type(actual, return_type or "any") and strict_equal(actual, expected_value)


def sanitize_results(raw_items, expected_count):
    if not isinstance(raw_items, list) or len(raw_items) != expected_count:
        return None
    cleaned = []
    for item in raw_items:
        if not isinstance(item, dict):
            item = {}
        output = item.get("output")
        if isinstance(output, str) and len(output) > MAX_STORED_OUTPUT_CHARS:
            output = output[:MAX_STORED_OUTPUT_CHARS]
        cleaned.append({"output": output, "runtime_error": item.get("runtime_error") is True})
    return cleaned


def build_student_results(task, tests, raw_items):
    """Возвращает ``(results, score, max_score, all_passed)`` по сверкнутым на сервере ответам."""
    score = 0
    max_score = sum(case["points"] for case in tests)
    all_passed = bool(tests)
    student_results = []
    for index, (case, raw) in enumerate(zip(tests, raw_items, strict=True), start=1):
        passed = compare_output(task.execution_mode, task.return_type, case["expected_value"], raw)
        if passed:
            score += case["points"]
        else:
            all_passed = False
        item = {"test_number": index, "passed": passed, "visibility": case["visibility"]}
        if task.feedback_mode == task.FEEDBACK_DETAILED and case["visibility"] == TestCase.VISIBILITY_PUBLIC:
            item["expected"] = case["expected_value"]
            item["output"] = raw.get("output")
        student_results.append(item)
    return student_results, score, max_score, all_passed
