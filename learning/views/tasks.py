"""Задачи и модули: редактор, проверка и сохранение кода, тестовые бланки,
CRUD модулей и задач, импорт/экспорт JSON."""

import json
import re

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from ..models import (
    AssignmentDeadline,
    Module,
    QuizQuestion,
    QuizSubmission,
    StudyGroup,
    Submission,
    Task,
    TaskComment,
    TestCase,
    UserProgress,
)
from ..permissions import owned_module_or_404, owned_task_or_404, teacher_required
from ..selectors import visible_tasks_for_user
from ..services.content import (
    add_task_context,
    parse_quiz_questions,
    parse_task_tests,
    save_quiz_questions,
    save_task_tests,
    task_form_context,
)
from ..services.imports import (
    create_tasks_from_payload,
    read_upload,
    task_export_payload,
    task_json_filename,
    validate_task_payload,
)
from ..tasks import execute_submission, get_test_definitions

# Квоты на объёмы контента одного преподавателя: защита от случайного
# (или намеренного) заполнения базы; при необходимости меняются здесь.
MAX_MODULES_PER_TEACHER = 50
MAX_TASKS_PER_MODULE = 100


# Редактор задачи
@login_required
def task_editor(request, task_id):
    task = get_object_or_404(visible_tasks_for_user(request.user), pk=task_id)

    progress = UserProgress.objects.filter(
        user=request.user,
        task=task,
    ).first()

    quiz_questions = list(task.quiz_questions.all())
    quiz_submission = QuizSubmission.objects.filter(user=request.user, task=task).first()
    if quiz_questions and not request.user.is_teacher and not request.user.is_superuser:
        # Тестовый бланк открывается только после успешного решения задачи.
        solved = bool(progress and progress.completed)
    else:
        solved = True

    teacher_comment = None
    nearest_deadline = None
    if not (request.user.is_teacher or request.user.is_teacher_coordinator or request.user.is_superuser):
        teacher_comment = TaskComment.objects.filter(task=task, student=request.user).first()
        group_ids = StudyGroup.objects.filter(students=request.user).values_list("pk", flat=True)
        nearest_deadline = (
            AssignmentDeadline.objects.filter(Q(task=task, group_id__in=group_ids) | Q(module=task.module, group_id__in=group_ids))
            .order_by("deadline")
            .first()
        )

    return render(
        request,
        "task_editor.html",
        {
            "task": task,
            "saved_code": (
                progress.code_solution if progress else ""
            ),
            "quiz_questions": quiz_questions,
            "quiz_submission": quiz_submission,
            "quiz_unlocked": solved,
            "teacher_comment": teacher_comment,
            "deadline": nearest_deadline,
            # Правильные ответы видимы только тем, кто сам составляет бланк (преподаватель),
            # чтобы ученик не мог подсмотреть их в исходном HTML страницы.
            "quiz_answer_key": {
                question.pk: question.correct_option for question in quiz_questions
            } if (request.user.is_teacher or request.user.is_teacher_coordinator or request.user.is_superuser) else {},
        },
    )


# Ответы на тестовый бланк (теоретические вопросы после решения задачи).
@login_required
@require_POST
def submit_quiz(request, task_id):
    task = get_object_or_404(visible_tasks_for_user(request.user), pk=task_id)
    questions = list(task.quiz_questions.all())
    if not questions:
        return JsonResponse({"error": "Для этой задачи нет тестового бланка."}, status=404)
    if not (request.user.is_teacher or request.user.is_superuser):
        progress = UserProgress.objects.filter(user=request.user, task=task, completed=True).exists()
        if not progress:
            return JsonResponse({"error": "Тестовый бланк откроется после успешного решения задачи."}, status=403)

    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Некорректный JSON"}, status=400)

    raw_answers = data.get("answers")
    if not isinstance(raw_answers, dict):
        return JsonResponse({"error": "Поле answers должно быть объектом «id вопроса — номер варианта»."}, status=400)

    question_map = {question.pk: question for question in questions}
    answers = {}
    for key, value in raw_answers.items():
        try:
            question_id = int(key)
            option_index = int(value)
        except (TypeError, ValueError):
            return JsonResponse({"error": "Некорректный формат ответа."}, status=400)
        question = question_map.get(question_id)
        if question is None:
            return JsonResponse({"error": "В бланке отсутствует вопрос с таким идентификатором."}, status=400)
        if not 0 <= option_index < len(question.options):
            return JsonResponse({"error": "Номер варианта выходит за пределы списка вариантов."}, status=400)
        answers[question_id] = option_index

    score = sum(q.points for q in questions if answers.get(q.pk) == q.correct_option)
    max_score = sum(q.points for q in questions)
    passed = bool(questions) and score == max_score
    QuizSubmission.objects.update_or_create(
        user=request.user,
        task=task,
        defaults={
            "answers": {str(q_id): idx for q_id, idx in answers.items()},
            "score": score,
            "max_score": max_score,
            "passed": passed,
        },
    )
    return JsonResponse({
        "score": score,
        "max_score": max_score,
        "passed": passed,
        "total_questions": len(questions),
        "answered": len(answers),
    })


# Проверка кода: пользовательский код никогда не исполняется в процессе Django.
@login_required
@require_POST
def check_code(request):
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Некорректный JSON"}, status=400)

    task_id = data.get("task_id")
    code = data.get("code")
    language = data.get("language", "python")
    if task_id is None or not isinstance(code, str):
        return JsonResponse({"error": "Не указаны задача или код"}, status=400)
    if len(code) > settings.MAX_SUBMISSION_CODE_LENGTH:
        return JsonResponse({"error": "Код слишком длинный (максимум 50 000 символов)."}, status=413)
    if language not in ("python", "javascript", "csharp", "java", "cpp", "rust"):
        return JsonResponse({"error": "Выбран неподдерживаемый язык."}, status=400)

    task = get_object_or_404(visible_tasks_for_user(request.user), pk=task_id)
    allowed_languages = task.allowed_languages or ["python"]
    if language not in allowed_languages:
        return JsonResponse({"error": "Этот язык не разрешён для задачи."}, status=400)
    if task.execution_mode == Task.EXECUTION_FUNCTION and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", task.function_name or ""):
        return JsonResponse({"error": "Преподаватель не настроил корректное имя проверяемой функции."}, status=400)
    if Submission.objects.filter(user=request.user, status__in=[Submission.STATUS_QUEUED, Submission.STATUS_RUNNING]).count() >= 3:
        return JsonResponse({"error": "У вас уже выполняются проверки. Дождитесь завершения текущих отправок."}, status=429)
    if not get_test_definitions(task):
        return JsonResponse({
            "error": "Для этой задачи не настроены тесты. Попросите преподавателя добавить их.",
            "tests_configured": False,
        }, status=400)

    submission = Submission.objects.create(
        user=request.user,
        task=task,
        language=language,
        code=code,
        status=Submission.STATUS_QUEUED,
    )
    try:
        execute_submission.delay(submission.pk)
    except Exception:
        submission.status = Submission.STATUS_FAILED
        submission.error_message = "Очередь проверки временно недоступна. Попробуйте позже."
        submission.finished_at = timezone.now()
        submission.save(update_fields=["status", "error_message", "finished_at"])
        return JsonResponse({"error": submission.error_message}, status=503)
    return JsonResponse({"submission_id": submission.pk, "status": submission.status}, status=202)


@login_required
@never_cache
def submission_status(request, submission_id):
    submission = get_object_or_404(
        Submission.objects.select_related("task", "user"),
        pk=submission_id,
        user=request.user,
        task__in=visible_tasks_for_user(request.user),
    )
    payload = {"submission_id": submission.pk, "status": submission.status}
    if submission.status == Submission.STATUS_COMPLETED:
        payload.update({
            "all_passed": submission.score == submission.max_score and submission.max_score > 0,
            "results": submission.results,
            "score": submission.score,
            "max_score": submission.max_score,
            "tests_configured": submission.max_score > 0,
        })
        progress = UserProgress.objects.filter(user=request.user, task=submission.task).first()
        payload["new_completion"] = bool(progress and progress.completed and progress.completed_at and progress.completed_at >= submission.created_at)
    elif submission.status == Submission.STATUS_FAILED:
        payload["error"] = submission.error_message or "Не удалось проверить решение."
    response = JsonResponse(payload)
    response["Cache-Control"] = "no-store"
    return response


# Сохранение кода
@login_required
@require_POST
def save_code(request):
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Некорректный JSON"}, status=400)

    task_id = data.get("task_id")
    code = data.get("code")
    if task_id is None or not isinstance(code, str):
        return JsonResponse({"error": "Не указаны задача или код"}, status=400)
    if len(code) > settings.MAX_SUBMISSION_CODE_LENGTH:
        return JsonResponse({"error": "Код слишком длинный (максимум 50 000 символов)."}, status=413)

    task = get_object_or_404(visible_tasks_for_user(request.user), pk=task_id)
    UserProgress.objects.update_or_create(user=request.user, task=task, defaults={"code_solution": code})
    return JsonResponse({"success": True})


# Сброс сохранённого кода: ученик очищает редактор и начинает задачу заново.
@login_required
@require_POST
def reset_code(request):
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Некорректный JSON"}, status=400)
    task_id = data.get("task_id")
    if task_id is None:
        return JsonResponse({"error": "Не указана задача"}, status=400)
    task = get_object_or_404(visible_tasks_for_user(request.user), pk=task_id)
    UserProgress.objects.filter(user=request.user, task=task).update(code_solution="")
    return JsonResponse({"success": True})


# Создание модуля
@login_required
def create_module(request):
    denied = teacher_required(request)
    if denied:
        return denied

    if request.method != "POST":
        return render(request, "create_module.html")

    title = request.POST.get("title", "").strip()
    description = request.POST.get("description", "")

    if not title or len(title) > 200:
        messages.error(request, "Введите название модуля длиной от 1 до 200 символов.")
        return redirect("create_module")

    if Module.objects.filter(created_by=request.user).count() >= MAX_MODULES_PER_TEACHER:
        messages.error(request, f"Достигнут лимит: не больше {MAX_MODULES_PER_TEACHER} модулей у одного преподавателя.")
        return redirect("create_module")

    Module.objects.create(
        title=title,
        description=description.strip(),
        created_by=request.user,
        order=(Module.objects.order_by("-order").values_list("order", flat=True).first() or 0) + 1,
    )

    messages.success(request, f'Модуль "{title}" создан!')
    return redirect("dashboard")


# Добавление задачи
@login_required
def add_task(request, module_id):
    denied = teacher_required(request)
    if denied:
        return denied
    module = owned_module_or_404(request, module_id)
    if request.method != "POST":
        return render(request, "add_task.html", add_task_context(module))
    if module.tasks.count() >= MAX_TASKS_PER_MODULE:
        messages.error(request, f"В модуле не может быть больше {MAX_TASKS_PER_MODULE} задач.")
        return redirect("view_module", module_id=module.pk)

    title = request.POST.get("title", "").strip()
    description = request.POST.get("description", "").strip()
    examples = request.POST.get("examples", "")
    execution_mode = request.POST.get("execution_mode", Task.EXECUTION_PROGRAM)
    function_name = request.POST.get("function_name", "").strip()
    return_type = request.POST.get("return_type", "any")
    feedback_mode = request.POST.get("feedback_mode", Task.FEEDBACK_DETAILED)
    allowed_languages = [lang for lang in request.POST.getlist("allowed_languages") if lang in ("python", "javascript", "csharp", "java", "cpp", "rust")]
    expected_output = request.POST.get("expected_output", "")

    try:
        if not title or len(title) > 200 or not description:
            raise ValueError("Укажите название (до 200 символов) и условие задачи.")
        if execution_mode not in (Task.EXECUTION_PROGRAM, Task.EXECUTION_FUNCTION):
            raise ValueError("Выбран неизвестный режим проверки.")
        if not allowed_languages:
            raise ValueError("Выберите хотя бы один язык программирования.")
        if execution_mode == Task.EXECUTION_FUNCTION and (not bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", function_name)) or len(function_name) > 100):
            raise ValueError("Для режима функции укажите корректное имя функции, например sum_numbers.")
        if return_type not in ("any", "number", "string", "boolean", "array", "object", "null"):
            raise ValueError("Выбран неизвестный тип результата функции.")
        if feedback_mode not in (Task.FEEDBACK_DETAILED, Task.FEEDBACK_SUMMARY):
            raise ValueError("Выбран неизвестный режим обратной связи.")
        tests = parse_task_tests(request, execution_mode, expected_output)
        quiz_questions = parse_quiz_questions(request)
        params_raw = request.POST.get("function_parameters", "[]").strip() or "[]"
        function_parameters = json.loads(params_raw)
        if not isinstance(function_parameters, list) or not all(isinstance(item, str) for item in function_parameters):
            raise ValueError("Параметры функции должны быть JSON-списком строк.")
    except (ValueError, json.JSONDecodeError) as exc:
        messages.error(request, str(exc))
        context = add_task_context(module, allowed_languages=allowed_languages)
        context["form_values"] = request.POST
        context["quiz_json"] = request.POST.get("quiz_json", "")
        return render(request, "add_task.html", context)

    task = Task.objects.create(
        title=title, description=description, examples=examples, module=module,
        order=module.tasks.count(), allowed_languages=allowed_languages,
        execution_mode=execution_mode, function_name=function_name,
        function_parameters=function_parameters, return_type=return_type,
        feedback_mode=feedback_mode,
    )
    save_task_tests(task, tests, execution_mode)
    save_quiz_questions(task, quiz_questions)
    messages.success(request, "Задача добавлена!")
    return redirect("view_module", module_id=module.id)


@login_required
@require_POST
def upload_json(request):
    denied = teacher_required(request)
    if denied:
        return denied

    try:
        data = read_upload(request)
        if not isinstance(data, dict):
            raise ValueError("Корень JSON должен быть объектом")

        task_data_list = data.get("tasks", [])
        if not isinstance(task_data_list, list):
            raise ValueError("Поле tasks должно быть списком")
        if len(task_data_list) > 100:
            raise ValueError("В модуле не может быть больше 100 задач")

        with transaction.atomic():
            module_title = data.get("title", "Новый модуль")
            module_description = data.get("description", "")
            if not isinstance(module_title, str) or not module_title.strip() or len(module_title.strip()) > 200:
                raise ValueError("Название модуля должно содержать от 1 до 200 символов")
            if not isinstance(module_description, str):
                raise ValueError("Описание модуля должно быть текстом")

            module = Module.objects.create(
                title=module_title.strip(),
                description=module_description,
                created_by=request.user,
                order=(Module.objects.order_by("-order").values_list("order", flat=True).first() or 0) + 1,
            )

            validated_tasks = [validate_task_payload(task_data, index=index) for index, task_data in enumerate(task_data_list)]
            tasks = create_tasks_from_payload(validated_tasks, module)

        messages.success(
            request,
            f'Модуль "{module.title}" загружен '
            f'с {len(tasks)} задачами!',
        )

    except (
        json.JSONDecodeError,
        UnicodeDecodeError,
        ValueError,
        TypeError,
    ) as exc:
        messages.error(request, f"Ошибка загрузки файла: {exc}")
    except Exception:
        messages.error(request, "Не удалось загрузить модуль")

    return redirect("dashboard")


@login_required
@never_cache
def download_task_json(request, task_id):
    """Выдаёт JSON с полным описанием задачи — его можно загрузить обратно или в другой модуль."""
    denied = teacher_required(request)
    if denied:
        return denied
    task = owned_task_or_404(request, task_id)
    body = json.dumps(task_export_payload(task), ensure_ascii=False, indent=2)
    response = HttpResponse(body, content_type="application/json; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{task_json_filename(task)}"'
    return response


# Загрузка одной задачи в модуль из JSON
@login_required
@require_POST
def upload_task_json(request, module_id):
    denied = teacher_required(request)
    if denied:
        return denied
    module = owned_module_or_404(request, module_id)

    try:
        if module.tasks.count() >= MAX_TASKS_PER_MODULE:
            raise ValueError(f"В модуле не может быть больше {MAX_TASKS_PER_MODULE} задач")
        data = read_upload(request)
        if not isinstance(data, dict):
            raise ValueError("Корень JSON должен быть объектом с описанием задачи")
        if "tasks" in data:
            raise ValueError("Этот файл описывает целый модуль. Для импорта модуля используйте загрузку на странице «Учебные модули».")
        # Файл, выгруженный из другой задачи, может лежать в обёртке {"task": {...}}.
        task_data = data["task"] if "task" in data else data

        with transaction.atomic():
            validated = validate_task_payload(task_data)
            validated["order"] = module.tasks.count()  # Порядок задаём сами, чтобы задача встала последней.
            create_tasks_from_payload([validated], module)

        # Ответы бланка не возвращаем в сообщение — они выводятся на странице редактирования задачи.
        messages.success(request, f'Задача «{validated["title"]}» добавлена в модуль.')
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError, TypeError) as exc:
        messages.error(request, f"Ошибка загрузки файла задачи: {exc}")
    except Exception:
        messages.error(request, "Не удалось загрузить задачу")

    return redirect("view_module", module_id=module.id)


# Редактирование модуля
@login_required
@require_POST
def delete_module(request, module_id):
    denied = teacher_required(request)
    if denied:
        return denied
    module = owned_module_or_404(request, module_id)
    title = module.title
    module.delete()  # Связанные задачи и прогресс удаляются каскадно.
    messages.success(request, f'Модуль «{title}» и его задачи удалены.')
    return redirect("dashboard")


@login_required
def edit_module(request, module_id):
    denied = teacher_required(request)
    if denied:
        return denied
    module = owned_module_or_404(request, module_id)
    if request.method == "POST":
        title = request.POST.get("title", "").strip()
        description = request.POST.get("description", "").strip()
        if not title or len(title) > 200:
            messages.error(request, "Название обязательно и должно быть не длиннее 200 символов.")
        else:
            module.title = title
            module.description = description
            module.save(update_fields=["title", "description"])
            messages.success(request, "Модуль обновлён.")
            return redirect("view_module", module_id=module.id)
    return render(request, "edit_module.html", {"module": module})


@login_required
def edit_task(request, task_id):
    denied = teacher_required(request)
    if denied:
        return denied
    task = owned_task_or_404(request, task_id)
    if request.method == "POST":
        title = request.POST.get("title", "").strip()
        description = request.POST.get("description", "").strip()
        examples = request.POST.get("examples", "").strip()
        execution_mode = request.POST.get("execution_mode", task.execution_mode)
        function_name = request.POST.get("function_name", "").strip()
        return_type = request.POST.get("return_type", task.return_type)
        feedback_mode = request.POST.get("feedback_mode", task.feedback_mode)
        allowed_languages = [lang for lang in request.POST.getlist("allowed_languages") if lang in ("python", "javascript", "csharp", "java", "cpp", "rust")]
        expected_output = request.POST.get("expected_output", "")
        try:
            if not title or len(title) > 200 or not description:
                raise ValueError("Укажите название (до 200 символов) и условие задачи.")
            if execution_mode not in (Task.EXECUTION_PROGRAM, Task.EXECUTION_FUNCTION):
                raise ValueError("Выбран неизвестный режим проверки.")
            if execution_mode == Task.EXECUTION_FUNCTION and (not bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", function_name)) or len(function_name) > 100):
                raise ValueError("Укажите корректное имя функции.")
            if not allowed_languages:
                raise ValueError("Выберите хотя бы один язык программирования.")
            if return_type not in ("any", "number", "string", "boolean", "array", "object", "null"):
                raise ValueError("Выбран неизвестный тип результата функции.")
            if feedback_mode not in (Task.FEEDBACK_DETAILED, Task.FEEDBACK_SUMMARY):
                raise ValueError("Выбран неизвестный режим обратной связи.")
            tests = parse_task_tests(request, execution_mode, expected_output)
            quiz_questions = parse_quiz_questions(request)
            params_raw = request.POST.get("function_parameters", "[]").strip() or "[]"
            function_parameters = json.loads(params_raw)
            if not isinstance(function_parameters, list) or not all(isinstance(item, str) for item in function_parameters):
                raise ValueError("Параметры функции должны быть JSON-списком строк.")
        except (ValueError, json.JSONDecodeError) as exc:
            messages.error(request, str(exc))
            context = task_form_context(task)
            context["form_values"] = request.POST
            return render(request, "edit_task.html", context)

        task.title = title
        task.description = description
        task.examples = examples
        task.allowed_languages = allowed_languages
        task.execution_mode = execution_mode
        task.function_name = function_name
        task.function_parameters = function_parameters
        task.return_type = return_type
        task.feedback_mode = feedback_mode
        task.save()
        save_task_tests(task, tests, execution_mode)
        save_quiz_questions(task, quiz_questions)
        messages.success(request, "Задача обновлена. Статус выполнения сброшен для всех учеников.")
        return redirect("view_module", module_id=task.module_id)
    context = task_form_context(task)
    context["expected_output"] = str(task.test_cases[0].get("expected", "")) if task.test_cases and isinstance(task.test_cases[0], dict) else ""
    return render(request, "edit_task.html", context)


@login_required
@require_POST
def delete_task(request, task_id):
    denied = teacher_required(request)
    if denied:
        return denied
    task = owned_task_or_404(request, task_id)
    module_id = task.module_id
    title = task.title
    task.delete()  # Прогресс по задаче удаляется каскадно.
    messages.success(request, f'Задача «{title}» удалена.')
    return redirect("view_module", module_id=module_id)


# Дублирование материалов: копия создаётся у того же преподавателя, назначения и прогресс не копируются.
@login_required
@require_POST
def duplicate_task(request, task_id):
    denied = teacher_required(request)
    if denied:
        return denied
    task = owned_task_or_404(request, task_id)
    with transaction.atomic():
        cases = list(task.cases.all())
        questions = list(task.quiz_questions.all())
        task.pk = None
        task.title = f"{task.title} (копия)"
        task.order = task.module.tasks.count()
        task.save()
        TestCase.objects.bulk_create([
            TestCase(task=task, input_data=case.input_data, expected_value=case.expected_value,
                     visibility=case.visibility, points=case.points, order=case.order)
            for case in cases
        ])
        QuizQuestion.objects.bulk_create([
            QuizQuestion(task=task, text=q.text, options=q.options, correct_option=q.correct_option,
                         points=q.points, order=q.order)
            for q in questions
        ])
    messages.success(request, f'Задача «{task.title}» создана как копия.')
    return redirect("view_module", module_id=task.module_id)


@login_required
@require_POST
def duplicate_module(request, module_id):
    denied = teacher_required(request)
    if denied:
        return denied
    module = owned_module_or_404(request, module_id)
    with transaction.atomic():
        tasks = list(module.tasks.prefetch_related("cases", "quiz_questions"))
        module.pk = None
        module.title = f"{module.title} (копия)"
        module.order = (Module.objects.order_by("-order").values_list("order", flat=True).first() or 0) + 1
        module.save()
        for task in tasks:
            cases = list(task.cases.all())
            questions = list(task.quiz_questions.all())
            task.pk = None
            task.module = module
            task.save()
            TestCase.objects.bulk_create([
                TestCase(task=task, input_data=case.input_data, expected_value=case.expected_value,
                         visibility=case.visibility, points=case.points, order=case.order)
                for case in cases
            ])
            QuizQuestion.objects.bulk_create([
                QuizQuestion(task=task, text=q.text, options=q.options, correct_option=q.correct_option,
                             points=q.points, order=q.order)
                for q in questions
            ])
    messages.success(request, f'Модуль «{module.title}» скопирован вместе с задачами.')
    return redirect("view_module", module_id=module.id)


# Порядок задач в модуле: принимает JSON-список идентификаторов в новом порядке.
@login_required
@require_POST
def reorder_tasks(request, module_id):
    denied = teacher_required(request)
    if denied:
        return JsonResponse({"error": "Недостаточно прав."}, status=403)
    module = owned_module_or_404(request, module_id)
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Некорректный JSON"}, status=400)
    ordered_ids = data.get("task_ids")
    if not isinstance(ordered_ids, list):
        return JsonResponse({"error": "Ожидается список task_ids."}, status=400)
    owned_ids = set(module.tasks.values_list("pk", flat=True))
    if set(ordered_ids) != owned_ids or len(ordered_ids) != len(owned_ids):
        return JsonResponse({"error": "Список задач не совпадает с задачами модуля."}, status=400)
    with transaction.atomic():
        for index, task_id in enumerate(ordered_ids):
            Task.objects.filter(pk=task_id, module=module).update(order=index)
    return JsonResponse({"success": True})
