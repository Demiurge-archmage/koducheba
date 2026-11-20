"""Справочники и лимиты контента задач.

Единое место для правил, которые раньше дублировались в представлениях,
сервисах и (отдельной копией) в runner.
"""

import re

# Порядок элементов — порядок галочек в формах и подсказок в сообщениях.
SUPPORTED_LANGUAGES = ("python", "javascript", "csharp", "java", "cpp", "rust")
DEFAULT_ALLOWED_LANGUAGES = list(SUPPORTED_LANGUAGES)

RETURN_TYPES = ("any", "number", "string", "boolean", "array", "object", "null")
EXECUTION_PROGRAM = "program"
EXECUTION_FUNCTION = "function"
EXECUTION_MODES = (EXECUTION_PROGRAM, EXECUTION_FUNCTION)
FEEDBACK_DETAILED = "detailed"
FEEDBACK_SUMMARY = "summary"
FEEDBACK_MODES = (FEEDBACK_DETAILED, FEEDBACK_SUMMARY)

FUNCTION_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
MAX_FUNCTION_NAME_LENGTH = 100
MAX_TASK_TITLE_LENGTH = 200
MAX_TESTS_PER_TASK = 50
MAX_QUIZ_QUESTIONS = 20
MIN_QUIZ_OPTIONS = 2
MAX_QUIZ_OPTIONS = 10
MAX_QUIZ_TEXT_LENGTH = 500
MIN_TEST_POINTS = 1
MAX_TEST_POINTS = 100

# Подписи для элементов выбора в формах; источник для шаблонов и справочников.
LANGUAGE_LABELS = {
    "python": "Python",
    "javascript": "JavaScript",
    "csharp": "C#",
    "java": "Java",
    "cpp": "C++",
    "rust": "Rust",
}
LANGUAGE_CHOICES = tuple(LANGUAGE_LABELS.items())

RETURN_TYPE_CHOICES = (
    ("any", "Любой JSON-тип"),
    ("number", "Число"),
    ("string", "Строка"),
    ("boolean", "Логическое значение"),
    ("array", "Массив"),
    ("object", "Объект"),
    ("null", "null"),
)

EXECUTION_MODE_CHOICES = (
    (EXECUTION_PROGRAM, "Программа — сравнивать вывод"),
    (EXECUTION_FUNCTION, "Функция — сравнивать возвращаемое значение"),
)

FEEDBACK_MODE_CHOICES = (
    (FEEDBACK_DETAILED, "Подробная для открытых тестов"),
    (FEEDBACK_SUMMARY, "Только статус прохождения тестов"),
)
