from django.db import migrations, models
import django.db.models.deletion
from django.conf import settings


def migrate_legacy_tests(apps, schema_editor):
    Task = apps.get_model("learning", "Task")
    TestCase = apps.get_model("learning", "TestCase")
    db = schema_editor.connection.alias
    for task in Task.objects.using(db).all().iterator():
        legacy = task.test_cases or []
        for index, case in enumerate(legacy):
            if not isinstance(case, dict) or "expected" not in case:
                continue
            raw_input = case.get("input", "")
            # Old tasks checked stdout and used a string input; retain it verbatim.
            TestCase.objects.using(db).create(
                task_id=task.pk,
                input_data=raw_input if task.execution_mode == "program" else [],
                expected_value=case.get("expected", ""),
                visibility="public",
                points=1,
                order=index,
            )
        if not task.allowed_languages:
            task.allowed_languages = ["python", "javascript"]
            task.save(update_fields=["allowed_languages"])


class Migration(migrations.Migration):
    dependencies = [("learning", "0003_studygroup")]

    operations = [
        migrations.AddField(
            model_name="task", name="allowed_languages",
            field=models.JSONField(default=list),
        ),
        migrations.AddField(
            model_name="task", name="execution_mode",
            field=models.CharField(choices=[("program", "Программа: проверяется вывод"), ("function", "Функция: проверяется возвращаемое значение")], default="program", max_length=12),
        ),
        migrations.AddField(
            model_name="task", name="function_name",
            field=models.CharField(blank=True, default="", max_length=100),
        ),
        migrations.AddField(
            model_name="task", name="function_parameters",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="task", name="return_type",
            field=models.CharField(default="any", max_length=20),
        ),
        migrations.AddField(
            model_name="task", name="feedback_mode",
            field=models.CharField(choices=[("detailed", "Подробная обратная связь для открытых тестов"), ("summary", "Только статус прохождения тестов")], default="detailed", max_length=12),
        ),
        migrations.CreateModel(
            name="TestCase",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("input_data", models.JSONField(blank=True, default=list)),
                ("expected_value", models.JSONField(default=str)),
                ("visibility", models.CharField(choices=[("public", "Открытый"), ("hidden", "Скрытый")], default="public", max_length=10)),
                ("points", models.PositiveSmallIntegerField(default=1)),
                ("order", models.PositiveIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("task", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="cases", to="learning.task")),
            ],
            options={"ordering": ["order", "id"]},
        ),
        migrations.CreateModel(
            name="Submission",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("language", models.CharField(default="python", max_length=12)),
                ("code", models.TextField()),
                ("status", models.CharField(choices=[("queued", "В очереди"), ("running", "Выполняется"), ("completed", "Завершено"), ("failed", "Ошибка")], default="queued", max_length=12)),
                ("results", models.JSONField(blank=True, default=list)),
                ("score", models.PositiveIntegerField(default=0)),
                ("max_score", models.PositiveIntegerField(default=0)),
                ("error_message", models.CharField(blank=True, default="", max_length=300)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("started_at", models.DateTimeField(blank=True, null=True)),
                ("finished_at", models.DateTimeField(blank=True, null=True)),
                ("task", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="submissions", to="learning.task")),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="submissions", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["-created_at"]},
        ),
        migrations.RunPython(migrate_legacy_tests, migrations.RunPython.noop),
    ]
