"""Импорт и экспорт учебных материалов в JSON (модуль целиком или одна задача)."""

import json
import re

from ..models import Task, TestCase
from .content import save_quiz_questions, save_task_tests, validate_quiz_questions

MAX_UPLOAD_BYTES = 2 * 1024 * 1024


def read_json_upload(uploaded_file):
    """Безопасно разбирает загруженный .json файл: расширение, размер, кодировка, синтаксис."""
    if not uploaded_file or not getattr(uploaded_file, "name", ""):
        raise ValueError("Файл не выбран")
    if not uploaded_file.name.lower().endswith(".json"):
        raise ValueError("Пожалуйста, загрузите файл в формате JSON")
    if uploaded_file.size > MAX_UPLOAD_BYTES:
        raise ValueError("Размер файла не должен превышать 2 МБ")
    raw = uploaded_file.read()
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError("Файл должен быть сохранён в кодировке UTF-8") from exc
    if not raw.strip():
        raise ValueError("Файл пуст")
    return json.loads(raw)


def read_upload(request):
    """Безопасно читает загруженный .json файл (модуль или задача) из формы."""
    return read_json_upload(request.FILES.get("module_file") or request.FILES.get("task_file"))


def validate_task_payload(task_data, *, index=None):
    """Проверяет описание задачи из JSON; возвращает словарь с безопасными значениями."""
    where = f"Задача №{index}: " if index is not None else ""
    if not isinstance(task_data, dict):
        raise ValueError(f"{where}описание задачи должно быть JSON-объектом")

    task_title = task_data.get("title", "Новая задача")
    task_description = task_data.get("description", "")
    task_examples = task_data.get("examples", "")
    test_cases = task_data.get("test_cases", [])
    task_order = task_data.get("order", index if index is not None else 0)

    if not isinstance(task_title, str) or not task_title.strip() or len(task_title.strip()) > 200:
        raise ValueError(f"{where}название задачи должно содержать от 1 до 200 символов")
    if not isinstance(task_description, str) or not isinstance(task_examples, str):
        raise ValueError(f"{where}описание и примеры задачи должны быть текстом")
    if not isinstance(test_cases, list) or not all(
        isinstance(case, dict)
        and "expected" in case
        and isinstance(case["expected"], (str, int, float, bool, list, dict, type(None)))
        for case in test_cases
    ):
        raise ValueError(f"{where}test_cases должен быть списком тестов с JSON-полем expected")
    if not isinstance(task_order, int) or isinstance(task_order, bool):
        raise ValueError(f"{where}порядок задачи должен быть целым числом")

    execution_mode = task_data.get("execution_mode", Task.EXECUTION_PROGRAM)
    allowed_languages = task_data.get("allowed_languages", ["python", "javascript", "csharp", "java", "cpp", "rust"])
    function_name = task_data.get("function_name", "")
    function_parameters = task_data.get("function_parameters", [])
    return_type = task_data.get("return_type", "any")
    feedback_mode = task_data.get("feedback_mode", Task.FEEDBACK_DETAILED)
    quiz_questions = task_data.get("quiz_questions", [])
    if execution_mode not in (Task.EXECUTION_PROGRAM, Task.EXECUTION_FUNCTION):
        raise ValueError(f"{where}execution_mode должен быть program или function")
    if not isinstance(allowed_languages, list) or not allowed_languages or any(lang not in ("python", "javascript", "csharp", "java", "cpp", "rust") for lang in allowed_languages):
        raise ValueError(f"{where}allowed_languages должен содержать один или несколько поддерживаемых языков: python, javascript, csharp, java, cpp, rust")
    if execution_mode == Task.EXECUTION_FUNCTION and (not isinstance(function_name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", function_name)):
        raise ValueError(f"{where}для режима function требуется корректный function_name")
    if not isinstance(function_parameters, list) or not all(isinstance(item, str) for item in function_parameters):
        raise ValueError(f"{where}function_parameters должен быть списком строк")
    if return_type not in ("any", "number", "string", "boolean", "array", "object", "null"):
        raise ValueError(f"{where}недопустимый return_type")
    if feedback_mode not in (Task.FEEDBACK_DETAILED, Task.FEEDBACK_SUMMARY):
        raise ValueError(f"{where}недопустимый feedback_mode")
    # Бланк необязателен: пустой список означает «бланка нет», всё остальное проходит ту же валидацию, что и форма.
    validated_quiz = validate_quiz_questions(quiz_questions, label=f"{where}тестовый бланк", allow_empty=True)

    return {
        "title": task_title.strip(),
        "description": task_description,
        "examples": task_examples,
        "test_cases": test_cases,
        "order": task_order,
        "execution_mode": execution_mode,
        "allowed_languages": allowed_languages,
        "function_name": function_name,
        "function_parameters": function_parameters,
        "return_type": return_type,
        "feedback_mode": feedback_mode,
        "quiz_questions": validated_quiz,
    }


def create_tasks_from_payload(validated_tasks, module):
    """Создаёт задачи (тесты и тестовые бланки) из уже проверенного списка задач."""
    tasks = [
        Task(
            title=item["title"], description=item["description"],
            examples=item["examples"], test_cases=item["test_cases"], module=module,
            order=item["order"], allowed_languages=item["allowed_languages"],
            execution_mode=item["execution_mode"], function_name=item["function_name"],
            function_parameters=item["function_parameters"], return_type=item["return_type"],
            feedback_mode=item["feedback_mode"],
        )
        for item in validated_tasks
    ]
    Task.objects.bulk_create(tasks)
    for task, item in zip(tasks, validated_tasks):
        converted = []
        for case in item["test_cases"]:
            if task.execution_mode == Task.EXECUTION_FUNCTION:
                input_data = case.get("args", [])
                if not isinstance(input_data, list):
                    raise ValueError(f"Для функциональных тестов args должен быть списком (задача «{task.title}»)")
            else:
                input_data = case.get("input", "")
                if not isinstance(input_data, str):
                    raise ValueError(f"Для программных тестов input должен быть строкой (задача «{task.title}»)")
            visibility = case.get("visibility", TestCase.VISIBILITY_PUBLIC)
            points = case.get("points", 1)
            if visibility not in (TestCase.VISIBILITY_PUBLIC, TestCase.VISIBILITY_HIDDEN) or not isinstance(points, int) or isinstance(points, bool) or not 1 <= points <= 100:
                raise ValueError(f"Проверьте visibility и points в тестах задачи «{task.title}»")
            converted.append({"input_data": input_data, "expected_value": case["expected"], "visibility": visibility, "points": points})
        if converted:
            save_task_tests(task, converted, task.execution_mode)
        if item["quiz_questions"]:
            save_quiz_questions(task, item["quiz_questions"])
    return tasks


def task_export_payload(task):
    """Собирает полное описание задачи в формате, который можно снова импортировать."""
    cases = list(task.cases.all())
    test_cases = []
    for case in cases:
        item = {"expected": case.expected_value, "visibility": case.visibility, "points": case.points}
        key = "args" if task.execution_mode == Task.EXECUTION_FUNCTION else "input"
        item[key] = case.input_data
        test_cases.append(item)
    if not test_cases and task.test_cases:
        # Старые задачи без TestCase-строк: выгружаем то, что лежит в legacy-поле.
        test_cases = [case for case in task.test_cases if isinstance(case, dict)]

    payload = {
        "title": task.title,
        "description": task.description,
        "examples": task.examples,
        "execution_mode": task.execution_mode,
        "allowed_languages": task.allowed_languages or ["python"],
        "return_type": task.return_type,
        "feedback_mode": task.feedback_mode,
        "order": task.order,
        "test_cases": test_cases,
    }
    if task.execution_mode == Task.EXECUTION_FUNCTION:
        payload["function_name"] = task.function_name
        payload["function_parameters"] = task.function_parameters or []
    questions = list(task.quiz_questions.all())
    if questions:
        payload["quiz_questions"] = [
            {"text": q.text, "options": q.options, "correct_option": q.correct_option, "points": q.points}
            for q in questions
        ]
    return payload


def task_json_filename(task):
    """Короткое имя файла для выгрузки: латиница/кириллица, цифры и дефисы."""
    slug = re.sub(r"[^A-Za-z0-9а-яА-ЯёЁ_-]+", "-", task.title).strip("-").lower()[:60]
    return f"task-{slug or task.pk}.json"
