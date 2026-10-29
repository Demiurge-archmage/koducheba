from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("learning", "0005_teacherinvitation"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="is_teacher_coordinator",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="module",
            name="groups",
            field=models.ManyToManyField(blank=True, related_name="modules", to="learning.studygroup"),
        ),
        migrations.AddField(
            model_name="task",
            name="groups",
            field=models.ManyToManyField(blank=True, related_name="tasks", to="learning.studygroup"),
        ),
    ]
