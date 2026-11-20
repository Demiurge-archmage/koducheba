"""Проверка и сохранение содержимого задач: тесты, тестовые бланки, контексты форм.

Валидаторы здесь общие для HTML-форм (через ``learning.forms.TaskForm``) и
импорта JSON (``learning.services.imports``): оба пути следуют одним правилам.
"""

import json

from ..constants import (
    DEFAULT_ALLOWED_LANGUAGES,
    EXECUTION_FUNCTION,
    EXECUTION_MODE_CHOICES,
    EXECUTION_MODES,
    FEEDBACK_DETAILED,
    FEEDBACK_MODE_CHOICES,
    FEEDBACK_MODES,
    FUNCTION_NAME_RE,
    LANGUAGE_CHOICES,
    MAX_FUNCTION_NAME_LENGTH,
    MAX_QUIZ_OPTIONS,
    MAX_QUIZ_QUESTIONS,
    MAX_QUIZ_TEXT_LENGTH,
    MAX_TEST_POINTS,
    MAX_TESTS_PER_TASK,
    MIN_QUIZ_OPTIONS,
    MIN_TEST_POINTS,
    RETURN_TYPE_CHOICES,
    RETURN_TYPES,
    SUPPORTED_LANGUAGES,
)
from ..models import QuizQuestion, TestCase


def validate_execution_mode(value):
    if value not in EXECUTION_MODES:
        raise ValueError("Выбран неизвестный режим проверки.")
    return value


def validate_feedback_mode(value):
    if value not in FEEDBACK_MODES:
        raise ValueError("Выбран неизвестный режим обратной связи.")
    return value


def validate_return_type(value):
    if value not in RETURN_TYPES:
        raise ValueError("Выбран неизвестный тип результата функции.")
    return value


def validate_function_name(name):
    """Корректное имя проверяемой функции (только для режима function)."""
    if not isinstance(name, str) or not FUNCTION_NAME_RE.fullmatch(name or "") or len(name) > MAX_FUNCTION_NAME_LENGTH:
        raise ValueError("Для режима функции укажите корректное имя функции, например sum_numbers.")
    return name


def parse_function_parameters(raw):
    """Параметры функции: JSON-список строк (принимает текст или готовый список)."""
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw.strip() or "[]")
        except json.JSONDecodeError as exc:
            raise ValueError("Параметры функции должны быть JSON-списком строк.") from exc
    else:
        parsed = raw
    if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
        raise ValueError("Параметры функции должны быть JSON-списком строк.")
    return parsed


def clean_allowed_languages(values):
    """Оставляет из переданных значений поддерживаемые языки (для форм)."""
    return [lang for lang in values if lang in SUPPORTED_LANGUAGES]


def validate_allowed_languages(values):
    """Строгая проверка списка языков (для импорта JSON)."""
    if not isinstance(values, list) or not values or any(lang not in SUPPORTED_LANGUAGES for lang in values):
        raise ValueError(
            "allowed_languages должен содержать один или несколько поддерживаемых языков: "
            + ", ".join(SUPPORTED_LANGUAGES)
        )
    return list(values)


def validate_test_cases(parsed, execution_mode, *, label="Тесты", allow_empty=False):
    """Проверяет JSON-список тестов; возвращает нормализованные словари тестов.

    label — префикс сообщений (например «Задача №3: test_cases» для импорта).
    """
    if not isinstance(parsed, list) or (not parsed and not allow_empty) or len(parsed) > MAX_TESTS_PER_TASK:
        limit = f"от 0 до {MAX_TESTS_PER_TASK}" if allow_empty else f"от 1 до {MAX_TESTS_PER_TASK}"
        raise ValueError(f"{label} должны быть JSON-списком {limit} элементов.")
    tests = []
    for index, case in enumerate(parsed, start=1):
        prefix = f"{label}, тест №{index}" if label else f"Тест №{index}"
        if not isinstance(case, dict) or "expected" not in case:
            raise ValueError(f"{prefix}: ожидается объект с полем expected.")
        if not isinstance(case["expected"], (str, int, float, bool, list, dict)) and case["expected"] is not None:
            raise ValueError(
                f"{prefix}: expected должно быть JSON-значением (строка, число, список, объект, true/false или null)."
            )
        visibility = case.get("visibility", TestCase.VISIBILITY_PUBLIC)
        if visibility not in (TestCase.VISIBILITY_PUBLIC, TestCase.VISIBILITY_HIDDEN):
            raise ValueError(f"{prefix}: visibility должен быть public или hidden.")
        points = case.get("points", MIN_TEST_POINTS)
        if not isinstance(points, int) or isinstance(points, bool) or not MIN_TEST_POINTS <= points <= MAX_TEST_POINTS:
            raise ValueError(f"{prefix}: points должен быть целым числом от {MIN_TEST_POINTS} до {MAX_TEST_POINTS}.")
        if execution_mode == EXECUTION_FUNCTION:
            input_data = case.get("args", [])
            if not isinstance(input_data, list):
                raise ValueError(f"{prefix}: args должен быть JSON-списком аргументов функции.")
        else:
            input_data = case.get("input", "")
            if not isinstance(input_data, str):
                raise ValueError(f"{prefix}: input должен быть строкой для stdin.")
        tests.append(
            {"input_data": input_data, "expected_value": case["expected"], "visibility": visibility, "points": points}
        )
    return tests


def parse_task_tests(raw, execution_mode, expected_output):
    """Validate teacher-authored tests; keep old expected-output forms working."""
    raw = (raw or "").strip()
    if not raw:
        if execution_mode == EXECUTION_FUNCTION:
            raise ValueError("Для режима функции укажите тесты в JSON.")
        if not (expected_output or "").strip():
            raise ValueError("Укажите ожидаемый вывод или JSON тестов.")
        return [
            {
                "input_data": "",
                "expected_value": expected_output.strip(),
                "visibility": TestCase.VISIBILITY_PUBLIC,
                "points": 1,
            }
        ]
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON тестов содержит ошибку: {exc.msg} (позиция {exc.pos}).") from exc
    return validate_test_cases(parsed, execution_mode)


def save_task_tests(task, tests, execution_mode):
    task.cases.all().delete()
    TestCase.objects.bulk_create(
        [
            TestCase(
                task=task,
                input_data=item["input_data"],
                expected_value=item["expected_value"],
                visibility=item["visibility"],
                points=item["points"],
                order=index,
            )
            for index, item in enumerate(tests)
        ]
    )
    # Keep a compatible JSON representation for existing exports and integrations.
    legacy = []
    for item in tests:
        key = "args" if execution_mode == EXECUTION_FUNCTION else "input"
        legacy.append(
            {
                key: item["input_data"],
                "expected": item["expected_value"],
                "visibility": item["visibility"],
                "points": item["points"],
            }
        )
    task.test_cases = legacy
    task.save(update_fields=["test_cases"])
    task.user_progress.update(completed=False, completed_at=None)


def validate_quiz_questions(parsed, *, label="Тестовый бланк", allow_empty=False):
    """Проверяет список вопросов бланка; используется формой задачи и импортом JSON.

    allow_empty=True нужен для импорта из файла: пустой список означает «бланка нет».
    """
    if not isinstance(parsed, list) or (not parsed and not allow_empty) or len(parsed) > MAX_QUIZ_QUESTIONS:
        limit = f"от 0 до {MAX_QUIZ_QUESTIONS}" if allow_empty else f"от 1 до {MAX_QUIZ_QUESTIONS}"
        raise ValueError(f"{label} должен быть JSON-списком {limit} вопросов.")
    questions = []
    for index, item in enumerate(parsed, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"{label}, вопрос №{index}: ожидается объект с полями text, options и correct_option.")
        text = item.get("text")
        options = item.get("options")
        correct_option = item.get("correct_option")
        points = item.get("points", MIN_TEST_POINTS)
        if not isinstance(text, str) or not text.strip() or len(text.strip()) > MAX_QUIZ_TEXT_LENGTH:
            raise ValueError(
                f"{label}, вопрос №{index}: поле text должно быть непустой строкой до {MAX_QUIZ_TEXT_LENGTH} символов."
            )
        if (
            not isinstance(options, list)
            or not MIN_QUIZ_OPTIONS <= len(options) <= MAX_QUIZ_OPTIONS
            or not all(isinstance(opt, str) and opt.strip() for opt in options)
        ):
            raise ValueError(
                f"{label}, вопрос №{index}: options должен быть списком из {MIN_QUIZ_OPTIONS}–{MAX_QUIZ_OPTIONS} непустых строк-вариантов."
            )
        if (
            not isinstance(correct_option, int)
            or isinstance(correct_option, bool)
            or not 0 <= correct_option < len(options)
        ):
            raise ValueError(
                f"{label}, вопрос №{index}: correct_option — целое число от 0 до {len(options) - 1} (номер правильного варианта)."
            )
        if not isinstance(points, int) or isinstance(points, bool) or not MIN_TEST_POINTS <= points <= MAX_TEST_POINTS:
            raise ValueError(
                f"{label}, вопрос №{index}: points должен быть целым числом от {MIN_TEST_POINTS} до {MAX_TEST_POINTS}."
            )
        questions.append(
            {
                "text": text.strip(),
                "options": [opt.strip() for opt in options],
                "correct_option": correct_option,
                "points": points,
            }
        )
    return questions


def parse_quiz_questions(raw):
    """Разбирает JSON тестового бланка, который преподаватель даёт после решения задачи."""
    raw = (raw or "").strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON тестового бланка содержит ошибку: {exc.msg} (позиция {exc.pos}).") from exc
    return validate_quiz_questions(parsed)


def save_quiz_questions(task, questions):
    task.quiz_questions.all().delete()
    QuizQuestion.objects.bulk_create(
        [
            QuizQuestion(
                task=task,
                text=item["text"],
                options=item["options"],
                correct_option=item["correct_option"],
                points=item["points"],
                order=index,
            )
            for index, item in enumerate(questions)
        ]
    )


def quiz_form_json(task):
    """Сериализует бланк задачи обратно в редактируемый JSON (без индексов в correct_option-подсказках)."""
    questions = list(task.quiz_questions.all()) if task and task.pk else []
    if not questions:
        return ""
    return json.dumps(
        [
            {"text": q.text, "options": q.options, "correct_option": q.correct_option, "points": q.points}
            for q in questions
        ],
        ensure_ascii=False,
        indent=2,
    )


def task_form_context(task=None, module=None, *, allowed_languages=None):
    """Контекст формы создания или редактирования задачи.

    Один контекст для обоих случаев: task=None — новая задача в module.
    Частички _task_help.html и _task_form_fields.html используют его целиком,
    поэтому все переменные шаблона заданы явно — Django не падает с
    VariableDoesNotExist при GET-запросе.
    """
    existing = task is not None and task.pk
    cases = list(task.cases.all()) if existing else []
    serialized = []
    for case in cases:
        item = {"expected": case.expected_value, "visibility": case.visibility, "points": case.points}
        item["args" if task.execution_mode == EXECUTION_FUNCTION else "input"] = case.input_data
        serialized.append(item)
    if not serialized and existing and task.test_cases:
        serialized = task.test_cases
    test_cases_json = json.dumps(serialized, ensure_ascii=False, indent=2) if serialized else ""
    expected_output = cases[0].expected_value if cases and cases[0].expected_value is not None else ""
    return {
        "task": task if existing else None,
        "module": module or (task.module if existing else None),
        "form_values": {
            "title": task.title if existing else "",
            "description": task.description if existing else "",
            "examples": task.examples if existing else "",
            "execution_mode": task.execution_mode if existing else "program",
            "function_name": task.function_name if existing else "",
            "function_parameters": json.dumps(
                task.function_parameters if existing and task.function_parameters else [], ensure_ascii=False
            ),
            "return_type": task.return_type if existing else "any",
            "feedback_mode": task.feedback_mode if existing else FEEDBACK_DETAILED,
            "expected_output": expected_output,
            "test_cases_json": test_cases_json,
            "quiz_json": quiz_form_json(task),
        },
        "test_cases_json": test_cases_json,
        "quiz_json": quiz_form_json(task),
        "expected_output": expected_output,
        "allowed_languages": allowed_languages
        or (list(task.allowed_languages) if existing and task.allowed_languages else None)
        or DEFAULT_ALLOWED_LANGUAGES,
        "function_parameters_json": json.dumps(
            task.function_parameters if existing and task.function_parameters else [], ensure_ascii=False
        ),
        "language_choices": LANGUAGE_CHOICES,
        "execution_mode_choices": EXECUTION_MODE_CHOICES,
        "return_type_choices": RETURN_TYPE_CHOICES,
        "feedback_mode_choices": FEEDBACK_MODE_CHOICES,
    }


def add_task_context(module, *, allowed_languages=None):
    """Обратно совместимый алиас: контекст пустой формы новой задачи."""
    return task_form_context(module=module, allowed_languages=allowed_languages)
