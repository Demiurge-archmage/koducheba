"""Формы приложения.

TaskForm — общая форма создания и редактирования задачи: единые проверки
языков, режимов выполнения, имени и параметров функции, типа результата,
JSON-тестов и тестового бланка. Импорт JSON проходит те же правила через
валидаторы ``learning.services.content``.
"""

from .constants import (
    EXECUTION_FUNCTION,
    MAX_TASK_TITLE_LENGTH,
)
from .services import content


class TaskForm:
    """Разбирает и проверяет POST-данные формы задачи.

    После ``is_valid()`` == True очищенные значения доступны в ``cleaned``
    (title, description, examples, execution_mode, function_name,
    function_parameters, return_type, feedback_mode, allowed_languages,
    tests, quiz_questions). При ошибках список сообщений — в ``errors``.
    """

    def __init__(self, post_data):
        self.data = post_data
        self.errors = []
        self.cleaned = {}

    def is_valid(self):
        data = self.data
        title = data.get("title", "").strip()
        description = data.get("description", "").strip()
        examples = data.get("examples", "")
        execution_mode = data.get("execution_mode", "")
        function_name = data.get("function_name", "").strip()
        return_type = data.get("return_type", "any")
        feedback_mode = data.get("feedback_mode", "")

        if not title or len(title) > MAX_TASK_TITLE_LENGTH or not description:
            self.errors.append("Укажите название (до 200 символов) и условие задачи.")
        self._check("execution_mode", lambda: content.validate_execution_mode(execution_mode), execution_mode)
        allowed_languages = content.clean_allowed_languages(data.getlist("allowed_languages"))
        if not allowed_languages:
            self.errors.append("Выберите хотя бы один язык программирования.")
        if execution_mode == EXECUTION_FUNCTION:
            self._check("function_name", lambda: content.validate_function_name(function_name), function_name)
        else:
            self.cleaned["function_name"] = function_name
        self._check("return_type", lambda: content.validate_return_type(return_type), return_type)
        self._check("feedback_mode", lambda: content.validate_feedback_mode(feedback_mode), feedback_mode)
        self._check(
            "tests",
            lambda: content.parse_task_tests(
                data.get("test_cases_json", ""),
                self.cleaned.get("execution_mode", execution_mode),
                data.get("expected_output", ""),
            ),
            None,
        )
        self._check("quiz_questions", lambda: content.parse_quiz_questions(data.get("quiz_json", "")), None)
        self._check(
            "function_parameters",
            lambda: content.parse_function_parameters(data.get("function_parameters", "[]")),
            None,
        )

        self.cleaned.setdefault("title", title)
        self.cleaned.setdefault("description", description)
        self.cleaned.setdefault("examples", examples)
        self.cleaned.setdefault("allowed_languages", allowed_languages)
        return not self.errors

    def _check(self, field, validator, fallback):
        try:
            self.cleaned[field] = validator()
        except ValueError as exc:
            self.errors.append(str(exc))
            if fallback is not None:
                self.cleaned[field] = fallback

    def apply_to(self, task):
        """Записывает очищенные поля в существующую задачу (без сохранения)."""
        for field in (
            "title",
            "description",
            "examples",
            "execution_mode",
            "function_name",
            "function_parameters",
            "return_type",
            "feedback_mode",
            "allowed_languages",
        ):
            setattr(task, field, self.cleaned[field])
        return task
