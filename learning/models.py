from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    THEME_LIGHT = "light"
    THEME_DARK = "dark"
    THEME_CHOICES = [
        (THEME_LIGHT, "Светлое"),
        (THEME_DARK, "Тёмное"),
    ]

    full_name = models.CharField(max_length=100)
    is_teacher = models.BooleanField(default=False)
    email_verified = models.BooleanField(default=False)
    is_teacher_coordinator = models.BooleanField(default=False)
    theme_mode = models.CharField(
        max_length=5,
        choices=THEME_CHOICES,
        blank=True,
        default="",
        help_text="Оформление интерфейса. Пустое значение — светлая тема по умолчанию.",
    )
    # Информационные письма (назначения, комментарии, дедлайны). Коды входа
    # и подтверждения аккаунта отправляются независимо от этой настройки.
    email_notifications = models.BooleanField(default=True)
    # Момент принятия согласия на обработку персональных данных при регистрации.
    personal_data_consent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.username


class Module(models.Model):
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_modules",
    )
    order = models.IntegerField(default=0)
    groups = models.ManyToManyField("StudyGroup", blank=True, related_name="modules")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["order"]

    def __str__(self):
        return self.title


class Task(models.Model):
    EXECUTION_PROGRAM = "program"
    EXECUTION_FUNCTION = "function"
    EXECUTION_MODES = [
        (EXECUTION_PROGRAM, "Программа: проверяется вывод"),
        (EXECUTION_FUNCTION, "Функция: проверяется возвращаемое значение"),
    ]
    FEEDBACK_DETAILED = "detailed"
    FEEDBACK_SUMMARY = "summary"
    FEEDBACK_MODES = [
        (FEEDBACK_DETAILED, "Подробная обратная связь для открытых тестов"),
        (FEEDBACK_SUMMARY, "Только статус прохождения тестов"),
    ]

    title = models.CharField(max_length=200)
    description = models.TextField()
    examples = models.TextField(blank=True, default="")
    # Legacy JSON is retained for import/export compatibility and rollback safety.
    test_cases = models.JSONField(default=list)
    allowed_languages = models.JSONField(default=list)
    execution_mode = models.CharField(max_length=12, choices=EXECUTION_MODES, default=EXECUTION_PROGRAM)
    function_name = models.CharField(max_length=100, blank=True, default="")
    function_parameters = models.JSONField(default=list, blank=True)
    return_type = models.CharField(max_length=20, default="any")
    feedback_mode = models.CharField(max_length=12, choices=FEEDBACK_MODES, default=FEEDBACK_DETAILED)
    module = models.ForeignKey(
        Module,
        on_delete=models.CASCADE,
        related_name="tasks",
    )
    order = models.IntegerField(default=0)
    # Explicit task assignment overrides the parent module's group assignment.
    groups = models.ManyToManyField("StudyGroup", blank=True, related_name="tasks")

    class Meta:
        ordering = ["order"]

    def __str__(self):
        return self.title


class TestCase(models.Model):
    VISIBILITY_PUBLIC = "public"
    VISIBILITY_HIDDEN = "hidden"
    VISIBILITY_CHOICES = [
        (VISIBILITY_PUBLIC, "Открытый"),
        (VISIBILITY_HIDDEN, "Скрытый"),
    ]

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="cases")
    input_data = models.JSONField(default=list, blank=True)
    expected_value = models.JSONField(default=str)
    visibility = models.CharField(max_length=10, choices=VISIBILITY_CHOICES, default=VISIBILITY_PUBLIC)
    points = models.PositiveSmallIntegerField(default=1)
    order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        return f"{self.task.title} — тест {self.order + 1}"


class Submission(models.Model):
    STATUS_QUEUED = "queued"
    STATUS_RUNNING = "running"
    STATUS_COMPLETED = "completed"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_QUEUED, "В очереди"),
        (STATUS_RUNNING, "Выполняется"),
        (STATUS_COMPLETED, "Завершено"),
        (STATUS_FAILED, "Ошибка"),
    ]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="submissions")
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="submissions")
    language = models.CharField(max_length=12, default="python")
    code = models.TextField()
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_QUEUED)
    results = models.JSONField(default=list, blank=True)
    score = models.PositiveIntegerField(default=0)
    max_score = models.PositiveIntegerField(default=0)
    error_message = models.CharField(max_length=300, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            # Частые фильтры: лимит одновременных проверок ученика (user+status),
            # агрегации попыток по задаче в дашборде группы (task+user).
            models.Index(fields=["user", "status"], name="submission_user_status_idx"),
            models.Index(fields=["task", "user"], name="submission_task_user_idx"),
        ]

    def __str__(self):
        return f"{self.user.username} — {self.task.title} ({self.status})"


class QuizQuestion(models.Model):
    """Теоретический вопрос из тестового бланка, который ученик проходит после решения задачи."""

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="quiz_questions")
    text = models.CharField(max_length=500)
    options = models.JSONField(default=list)  # список строк-вариантов ответа
    correct_option = models.PositiveSmallIntegerField(default=0)  # индекс правильного варианта
    points = models.PositiveSmallIntegerField(default=1)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        return f"{self.task.title} — вопрос {self.order + 1}"


class QuizSubmission(models.Model):
    """Ответы ученика на тестовый бланк и заработанные баллы."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="quiz_submissions")
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="quiz_submissions")
    answers = models.JSONField(default=dict, blank=True)  # {"<question_id>": <option_index>}
    score = models.PositiveIntegerField(default=0)
    max_score = models.PositiveIntegerField(default=0)
    passed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "task"],
                name="unique_user_task_quiz_submission",
            )
        ]

    def __str__(self):
        return f"{self.user.username} — бланк {self.task.title} ({self.score}/{self.max_score})"


class UserProgress(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="progress",
    )
    task = models.ForeignKey(
        Task,
        on_delete=models.CASCADE,
        related_name="user_progress",
    )
    completed = models.BooleanField(default=False)
    code_solution = models.TextField(blank=True, default="")
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "task"],
                name="unique_user_task_progress",
            )
        ]

    def __str__(self):
        return f"{self.user.username} — {self.task.title}"


class StudyGroup(models.Model):
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True, default="")
    teacher = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="teaching_groups",
    )
    students = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="student_groups",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self):
        return f"{self.name} ({self.teacher.username})"


class GroupInvitation(models.Model):
    STATUS_PENDING = "pending"
    STATUS_ACCEPTED = "accepted"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Ожидает ответа"),
        (STATUS_ACCEPTED, "Принято"),
        (STATUS_REJECTED, "Отклонено"),
    ]

    group = models.ForeignKey(StudyGroup, on_delete=models.CASCADE, related_name="invitations")
    student = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="group_invitations")
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="sent_group_invitations"
    )
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    responded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["student", "status"], name="learning_gr_student_95bb5a_idx")]
        constraints = [
            models.UniqueConstraint(
                fields=["group", "student"],
                condition=models.Q(status="pending"),
                name="unique_pending_group_invitation",
            )
        ]

    def __str__(self):
        return f"Приглашение {self.student.username} в группу «{self.group.name}»"


class SiteNotification(models.Model):
    TYPE_GROUP_INVITATION = "group_invitation"
    TYPE_GROUP_INVITATION_RESPONSE = "group_invitation_response"
    TYPE_ASSIGNMENT = "assignment"
    TYPE_COMMENT = "comment"
    TYPE_CHOICES = [
        (TYPE_GROUP_INVITATION, "Приглашение в группу"),
        (TYPE_GROUP_INVITATION_RESPONSE, "Ответ на приглашение"),
        (TYPE_ASSIGNMENT, "Новое учебное назначение"),
        (TYPE_COMMENT, "Комментарий преподавателя"),
    ]

    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="site_notifications")
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="caused_site_notifications",
    )
    group = models.ForeignKey(StudyGroup, on_delete=models.CASCADE, null=True, blank=True, related_name="notifications")
    invitation = models.ForeignKey(
        GroupInvitation, on_delete=models.CASCADE, null=True, blank=True, related_name="notifications"
    )
    task = models.ForeignKey(Task, on_delete=models.CASCADE, null=True, blank=True, related_name="notifications")
    notification_type = models.CharField(max_length=32, choices=TYPE_CHOICES)
    message = models.CharField(max_length=300)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["recipient", "is_read", "created_at"], name="learn_notif_rec_read_idx")]

    def __str__(self):
        return self.message


class AuthEmailToken(models.Model):
    PURPOSE_VERIFY_EMAIL = "verify_email"
    PURPOSE_LOGIN = "login"
    PURPOSE_CHOICES = [
        (PURPOSE_VERIFY_EMAIL, "Подтверждение почты"),
        (PURPOSE_LOGIN, "Подтверждение входа"),
    ]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="auth_email_tokens")
    token_hash = models.CharField(max_length=64, unique=True)
    purpose = models.CharField(max_length=20, choices=PURPOSE_CHOICES)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["user", "purpose", "expires_at"], name="auth_token_user_purpose_idx")]


class TrustedDevice(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="trusted_devices")
    token_hash = models.CharField(max_length=64, unique=True)
    label = models.CharField(max_length=200, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(auto_now=True)
    expires_at = models.DateTimeField()

    class Meta:
        indexes = [models.Index(fields=["user", "expires_at"], name="trusted_device_user_exp_idx")]


class ApiToken(models.Model):
    """Токен доступа настольного клиента (заголовок Authorization: Bearer)."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="api_tokens")
    token_hash = models.CharField(max_length=64, unique=True)
    prefix = models.CharField(max_length=12)
    name = models.CharField(max_length=200, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["user", "created_at"], name="api_token_user_idx")]


class AssignmentDeadline(models.Model):
    """Дедлайн назначения модуля или отдельной задачи учебной группе.

    Ровно одно из полей module/task заполнено. Хранится отдельно от M2M
    связей назначений, чтобы не перестраивать существующие таблицы.
    """

    group = models.ForeignKey(StudyGroup, on_delete=models.CASCADE, related_name="assignment_deadlines")
    module = models.ForeignKey(
        Module, on_delete=models.CASCADE, null=True, blank=True, related_name="assignment_deadlines"
    )
    task = models.ForeignKey(Task, on_delete=models.CASCADE, null=True, blank=True, related_name="assignment_deadlines")
    deadline = models.DateTimeField()
    reminder_sent = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["deadline", "reminder_sent"], name="deadline_due_idx")]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(module__isnull=False, task__isnull=True)
                    | models.Q(module__isnull=True, task__isnull=False)
                ),
                name="deadline_exactly_one_target",
                violation_error_message="Дедлайн должен относиться либо к модулю, либо к задаче.",
            ),
        ]

    def __str__(self):
        target = self.module or self.task
        return f"{self.group.name} — {target} — до {self.deadline:%d.%m.%Y %H:%M}"


class TaskComment(models.Model):
    """Комментарий преподавателя по задаче конкретного ученика.

    Ученик видит его на странице задачи; при создании или изменении
    ученику уходит письмо и появляется уведомление на сайте.
    """

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="teacher_comments")
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="received_task_comments"
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="authored_task_comments"
    )
    text = models.TextField(max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["task", "student"],
                name="unique_task_student_comment",
            )
        ]
        ordering = ["-updated_at"]

    def __str__(self):
        return f"{self.task.title} — {self.student.username}"
