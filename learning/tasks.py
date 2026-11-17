from datetime import timedelta

from celery import shared_task
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import Submission, TestCase, UserProgress
from .services import execute_in_runner, RunnerError

# Сабмишен, который дольше этого времени находится в очереди или выполняется,
# считается зависшим: runner не дождётся его завершения никогда. Лимит больше
# суммарного таймаута проверки (компиляция + тесты), чтобы не прерывать живые.
STALE_SUBMISSION_MINUTES = 10


def get_test_definitions(task):
    cases = list(task.cases.all())
    if cases:
        return [
            {
                "id": case.pk,
                "input_data": case.input_data,
                "expected_value": case.expected_value,
                "visibility": case.visibility,
                "points": case.points,
            }
            for case in cases
        ]
    # Compatibility fallback for old DBs that have not been migrated manually.
    return [
        {
            "id": index,
            "input_data": case.get("input", ""),
            "expected_value": case.get("expected", ""),
            "visibility": TestCase.VISIBILITY_PUBLIC,
            "points": 1,
        }
        for index, case in enumerate(task.test_cases or [])
        if isinstance(case, dict) and "expected" in case
    ]


@shared_task(bind=True, name="learning.tasks.execute_submission", max_retries=1, default_retry_delay=3)
def execute_submission(self, submission_id):
    submission = Submission.objects.select_related("task", "user").get(pk=submission_id)
    if submission.status in (Submission.STATUS_COMPLETED, Submission.STATUS_FAILED):
        return submission.status

    submission.status = Submission.STATUS_RUNNING
    submission.started_at = timezone.now()
    submission.error_message = ""
    submission.save(update_fields=["status", "started_at", "error_message"])

    task = submission.task
    tests = get_test_definitions(task)
    if not tests:
        submission.status = Submission.STATUS_FAILED
        submission.error_message = "Для задачи не настроены тесты. Попросите преподавателя добавить их."
        submission.finished_at = timezone.now()
        submission.save(update_fields=["status", "error_message", "finished_at"])
        return submission.status

    payload = {
        "code": submission.code,
        "language": submission.language,
        "execution_mode": task.execution_mode,
        "function_name": task.function_name,
        "return_type": task.return_type,
        "tests": [
            {"input_data": case["input_data"], "expected_value": case["expected_value"]}
            for case in tests
        ],
    }
    try:
        raw_results = execute_in_runner(payload)
        if len(raw_results) != len(tests):
            raise RunnerError("Исполнитель вернул неверное количество результатов.")
    except RunnerError as exc:
        submission.status = Submission.STATUS_FAILED
        submission.error_message = str(exc)[:300]
        submission.finished_at = timezone.now()
        submission.save(update_fields=["status", "error_message", "finished_at"])
        return submission.status
    except Exception:
        submission.status = Submission.STATUS_FAILED
        submission.error_message = "Не удалось обработать решение. Попробуйте ещё раз."
        submission.finished_at = timezone.now()
        submission.save(update_fields=["status", "error_message", "finished_at"])
        raise

    score = 0
    max_score = sum(case["points"] for case in tests)
    all_passed = bool(tests)
    student_results = []
    for index, (case, raw) in enumerate(zip(tests, raw_results), start=1):
        passed = bool(raw.get("passed"))
        if passed:
            score += case["points"]
        else:
            all_passed = False
        item = {"test_number": index, "passed": passed, "visibility": case["visibility"]}
        if task.feedback_mode == task.FEEDBACK_DETAILED and case["visibility"] == TestCase.VISIBILITY_PUBLIC:
            item["expected"] = raw.get("expected", case["expected_value"])
            item["output"] = raw.get("output", "")
        student_results.append(item)

    with transaction.atomic():
        submission.status = Submission.STATUS_COMPLETED
        submission.results = student_results
        submission.score = score
        submission.max_score = max_score
        submission.finished_at = timezone.now()
        submission.save(update_fields=["status", "results", "score", "max_score", "finished_at"])

        progress, _ = UserProgress.objects.get_or_create(user=submission.user, task=task)
        was_completed = progress.completed
        progress.code_solution = submission.code
        progress.completed = all_passed
        if all_passed and not was_completed:
            progress.completed_at = timezone.now()
        elif not all_passed:
            progress.completed_at = None
        progress.save(update_fields=["code_solution", "completed", "completed_at"])
    return submission.status


@shared_task(name="learning.tasks.fail_stale_submissions")
def fail_stale_submissions():
    """Сбрасывает в «failed» проверки, зависшие в очереди или выполнении.

    Запускается beat каждые 5 минут (см. CELERY_BEAT_SCHEDULE): если worker
    или runner упали после постановки в очередь, сабмишен иначе висел бы
    вечно, а ученик не понимал бы, что произошло.
    """
    threshold = timezone.now() - timedelta(minutes=STALE_SUBMISSION_MINUTES)
    stale = Submission.objects.filter(
        status__in=[Submission.STATUS_QUEUED, Submission.STATUS_RUNNING],
    ).filter(Q(started_at__lt=threshold) | Q(started_at__isnull=True, created_at__lt=threshold))
    updated = 0
    for submission in stale.iterator():
        submission.status = Submission.STATUS_FAILED
        submission.error_message = "Проверка не завершилась вовремя. Отправьте решение ещё раз."
        submission.finished_at = timezone.now()
        submission.save(update_fields=["status", "error_message", "finished_at"])
        updated += 1
    return updated
