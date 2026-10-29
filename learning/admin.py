from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import User, Module, Task, UserProgress, StudyGroup, TestCase, Submission, QuizQuestion, QuizSubmission


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    list_display = (
        "username",
        "full_name",
        "email",
        "is_teacher",
        "is_teacher_coordinator",
        "is_staff",
    )

    fieldsets = UserAdmin.fieldsets + (
        (
            "Обучение",
            {
                "fields": ("full_name", "is_teacher", "is_teacher_coordinator", "created_at"),
            },
        ),
        (
            "Оформление",
            {
                "fields": ("theme_mode",),
                "description": "Тема интерфейса по умолчанию для этого пользователя.",
            },
        ),
    )

    readonly_fields = ("created_at",)

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        if request.user.is_superuser:
            return fieldsets
        # Staff accounts that are not superusers cannot appoint coordinators.
        adjusted = []
        for title, options in fieldsets:
            options = dict(options)
            options["fields"] = tuple(
                field for field in options.get("fields", ())
                if field != "is_teacher_coordinator"
            )
            adjusted.append((title, options))
        return adjusted

    add_fieldsets = UserAdmin.add_fieldsets + (
        (
            "Дополнительная информация",
            {
                "fields": ("full_name", "is_teacher", "is_teacher_coordinator"),
            },
        ),
    )


@admin.register(Module)
class ModuleAdmin(admin.ModelAdmin):
    list_display = ("title", "created_by", "order", "created_at")
    search_fields = ("title",)
    ordering = ("order",)
    filter_horizontal = ("groups",)


@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    list_display = ("title", "module", "order")
    list_filter = ("module",)
    search_fields = ("title", "description")
    ordering = ("module", "order")
    filter_horizontal = ("groups",)


@admin.register(UserProgress)
class UserProgressAdmin(admin.ModelAdmin):
    list_display = ("user", "task", "completed", "completed_at")
    list_filter = ("completed",)
    search_fields = ("user__username", "task__title")


@admin.register(StudyGroup)
class StudyGroupAdmin(admin.ModelAdmin):
    list_display = ("name", "teacher", "created_at")
    list_filter = ("teacher",)
    search_fields = ("name", "teacher__username", "teacher__full_name")
    filter_horizontal = ("students",)


class TestCaseInline(admin.TabularInline):
    model = TestCase
    extra = 0


class QuizQuestionInline(admin.TabularInline):
    model = QuizQuestion
    extra = 0
    fields = ("order", "text", "options", "correct_option", "points")


@admin.register(QuizQuestion)
class QuizQuestionAdmin(admin.ModelAdmin):
    list_display = ("task", "order", "text", "correct_option", "points")
    list_filter = ("task__module", "task")
    search_fields = ("text", "task__title")
    ordering = ("task", "order")


@admin.register(QuizSubmission)
class QuizSubmissionAdmin(admin.ModelAdmin):
    list_display = ("user", "task", "score", "max_score", "passed", "created_at")
    list_filter = ("passed", "created_at")
    search_fields = ("user__username", "task__title")
    readonly_fields = ("answers", "score", "max_score", "passed", "created_at")


@admin.register(Submission)
class SubmissionAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "task", "language", "status", "score", "max_score", "created_at")
    list_filter = ("status", "language", "created_at")
    search_fields = ("user__username", "task__title")
    readonly_fields = ("created_at", "started_at", "finished_at", "results")


# Extend the existing task admin with the new structured tests.
TaskAdmin.inlines = [TestCaseInline, QuizQuestionInline]
TaskAdmin.list_display = ("title", "module", "execution_mode", "order")


