"""Проверка и сохранение содержимого задач: тесты, тестовые бланки, контексты форм.

Используется формами создания/редактирования задачи; импорт JSON проходит ту же
валидацию бланков через ``validate_quiz_questions``.
"""

import json

from ..models import QuizQuestion, Task, TestCase


def parse_task_tests(request, execution_mode, expected_output):
    """Validate teacher-authored tests; keep old expected-output forms working."""
    raw = request.POST.get("test_cases_json", "").strip()
    if not raw:
        if execution_mode == Task.EXECUTION_FUNCTION:
            raise ValueError("Для режима функции укажите тесты в JSON.")
        if not expected_output.strip():
            raise ValueError("Укажите ожидаемый вывод или JSON тестов.")
        return [{"input_data": "", "expected_value": expected_output.strip(), "visibility": TestCase.VISIBILITY_PUBLIC, "points": 1}]
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON тестов содержит ошибку: {exc.msg} (позиция {exc.pos}).") from exc
    if not isinstance(parsed, list) or not 1 <= len(parsed) <= 50:
        raise ValueError("Тесты должны быть JSON-списком от 1 до 50 элементов.")
    tests = []
    for index, case in enumerate(parsed, start=1):
        if not isinstance(case, dict) or "expected" not in case:
            raise ValueError(f"Тест №{index}: ожидается объект с полем expected.")
        visibility = case.get("visibility", "public")
        if visibility not in (TestCase.VISIBILITY_PUBLIC, TestCase.VISIBILITY_HIDDEN):
            raise ValueError(f"Тест №{index}: visibility должен быть public или hidden.")
        points = case.get("points", 1)
        if not isinstance(points, int) or isinstance(points, bool) or not 1 <= points <= 100:
            raise ValueError(f"Тест №{index}: points должен быть целым числом от 1 до 100.")
        if execution_mode == Task.EXECUTION_FUNCTION:
            input_data = case.get("args", [])
            if not isinstance(input_data, list):
                raise ValueError(f"Тест №{index}: args должен быть JSON-списком аргументов функции.")
        else:
            input_data = case.get("input", "")
            if not isinstance(input_data, str):
                raise ValueError(f"Тест №{index}: input должен быть строкой для stdin.")
        tests.append({"input_data": input_data, "expected_value": case["expected"], "visibility": visibility, "points": points})
    return tests


def save_task_tests(task, tests, execution_mode):
    task.cases.all().delete()
    TestCase.objects.bulk_create([
        TestCase(task=task, input_data=item["input_data"], expected_value=item["expected_value"], visibility=item["visibility"], points=item["points"], order=index)
        for index, item in enumerate(tests)
    ])
    # Keep a compatible JSON representation for existing exports and integrations.
    legacy = []
    for item in tests:
        key = "args" if execution_mode == Task.EXECUTION_FUNCTION else "input"
        legacy.append({key: item["input_data"], "expected": item["expected_value"], "visibility": item["visibility"], "points": item["points"]})
    task.test_cases = legacy
    task.save(update_fields=["test_cases"])
    task.user_progress.update(completed=False, completed_at=None)


def validate_quiz_questions(parsed, *, label="Тестовый бланк", allow_empty=False):
    """Проверяет список вопросов бланка; используется формой задачи и импортом JSON.

    allow_empty=True нужен для импорта из файла: пустой список означает «бланка нет».
    """
    if not isinstance(parsed, list) or (not parsed and not allow_empty) or len(parsed) > 20:
        limit = "от 0 до 20" if allow_empty else "от 1 до 20"
        raise ValueError(f"{label} должен быть JSON-списком {limit} вопросов.")
    questions = []
    for index, item in enumerate(parsed, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"{label}, вопрос №{index}: ожидается объект с полями text, options и correct_option.")
        text = item.get("text")
        options = item.get("options")
        correct_option = item.get("correct_option")
        points = item.get("points", 1)
        if not isinstance(text, str) or not text.strip() or len(text.strip()) > 500:
            raise ValueError(f"{label}, вопрос №{index}: поле text должно быть непустой строкой до 500 символов.")
        if not isinstance(options, list) or not 2 <= len(options) <= 10 or not all(isinstance(opt, str) and opt.strip() for opt in options):
            raise ValueError(f"{label}, вопрос №{index}: options должен быть списком из 2–10 непустых строк-вариантов.")
        if not isinstance(correct_option, int) or isinstance(correct_option, bool) or not 0 <= correct_option < len(options):
            raise ValueError(f"{label}, вопрос №{index}: correct_option — целое число от 0 до {len(options) - 1} (номер правильного варианта).")
        if not isinstance(points, int) or isinstance(points, bool) or not 1 <= points <= 100:
            raise ValueError(f"{label}, вопрос №{index}: points должен быть целым числом от 1 до 100.")
        questions.append({"text": text.strip(), "options": [opt.strip() for opt in options], "correct_option": correct_option, "points": points})
    return questions


def parse_quiz_questions(request):
    """Разбирает JSON тестового бланка, который преподаватель даёт после решения задачи."""
    raw = request.POST.get("quiz_json", "").strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON тестового бланка содержит ошибку: {exc.msg} (позиция {exc.pos}).") from exc
    return validate_quiz_questions(parsed)


def save_quiz_questions(task, questions):
    task.quiz_questions.all().delete()
    QuizQuestion.objects.bulk_create([
        QuizQuestion(
            task=task,
            text=item["text"],
            options=item["options"],
            correct_option=item["correct_option"],
            points=item["points"],
            order=index,
        )
        for index, item in enumerate(questions)
    ])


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


def task_form_context(task, module=None):
    cases = list(task.cases.all()) if task and task.pk else []
    serialized = []
    for case in cases:
        item = {"expected": case.expected_value, "visibility": case.visibility, "points": case.points}
        item["args" if task.execution_mode == Task.EXECUTION_FUNCTION else "input"] = case.input_data
        serialized.append(item)
    if not serialized and task and task.test_cases:
        serialized = task.test_cases
    return {
        "task": task,
        "module": module or (task.module if task and task.pk else None),
        "form_values": {
            "title": task.title if task else "",
            "description": task.description if task else "",
            "examples": task.examples if task else "",
            "execution_mode": task.execution_mode if task else Task.EXECUTION_PROGRAM,
            "function_name": task.function_name if task else "",
            "function_parameters": json.dumps(task.function_parameters if task and task.function_parameters else [], ensure_ascii=False),
            "return_type": task.return_type if task else "any",
            "feedback_mode": task.feedback_mode if task else Task.FEEDBACK_DETAILED,
            "expected_output": cases[0].expected_value if cases and cases[0].expected_value is not None else "",
            "test_cases_json": json.dumps(serialized, ensure_ascii=False, indent=2) if serialized else "",
            "quiz_json": quiz_form_json(task),
        },
        "test_cases_json": json.dumps(serialized, ensure_ascii=False, indent=2) if serialized else "",
        "quiz_json": quiz_form_json(task),
        "expected_output": cases[0].expected_value if cases and cases[0].expected_value is not None else "",
        "allowed_languages": task.allowed_languages if task and task.allowed_languages else ["python", "javascript", "csharp", "java", "cpp", "rust"],
        "function_parameters_json": json.dumps(task.function_parameters if task and task.function_parameters else [], ensure_ascii=False),
    }


def add_task_context(module, *, allowed_languages=None):
    """Контекст пустой формы новой задачи: все переменные шаблона заданы явно,
    чтобы Django не падал с VariableDoesNotExist при GET-запросе."""
    defaults = {
        "title": "",
        "description": "",
        "examples": "",
        "execution_mode": Task.EXECUTION_PROGRAM,
        "function_name": "",
        "function_parameters": "[]",
        "return_type": "any",
        "feedback_mode": Task.FEEDBACK_DETAILED,
        "expected_output": "",
        "test_cases_json": "",
        "quiz_json": "",
    }
    return {
        "module": module,
        "task": None,
        "allowed_languages": allowed_languages or ["python", "javascript", "csharp", "java", "cpp", "rust"],
        "form_values": defaults,
        "test_cases_json": "",
        "quiz_json": "",
        "expected_output": "",
        "function_parameters_json": "[]",
    }
