from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def remove_development_accounts(apps, schema_editor):
    # The project owner explicitly approved resetting all existing accounts during development.
    User = apps.get_model(*settings.AUTH_USER_MODEL.split("."))
    User.objects.all().delete()


def ensure_email_verified_column(apps, schema_editor):
    """Add the column only if it is missing from a partially migrated database."""
    User = apps.get_model(*settings.AUTH_USER_MODEL.split("."))
    table = schema_editor.quote_name(User._meta.db_table)
    column = schema_editor.quote_name("email_verified")
    # The deployment uses PostgreSQL. IF NOT EXISTS makes this safe if a previous
    # failed migration attempt already committed the column.
    with schema_editor.connection.cursor() as cursor:
        if schema_editor.connection.vendor == "sqlite":
            # SQLite has no "ADD COLUMN IF NOT EXISTS"; check the schema instead.
            existing = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})")}
            if column.strip('"') in existing:
                return
            cursor.execute(
                f"ALTER TABLE {table} ADD COLUMN {column} "
                "boolean NOT NULL DEFAULT 0"
            )
            return
        cursor.execute(
            f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} "
            "boolean DEFAULT FALSE NOT NULL"
        )


class Migration(migrations.Migration):
    # The account deletion must be committed before PostgreSQL alters learning_user.
    atomic = False

    dependencies = [
        ("learning", "0008_remove_teacherinvitation"),
    ]

    operations = [
        migrations.RunPython(remove_development_accounts, migrations.RunPython.noop),
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunPython(ensure_email_verified_column, migrations.RunPython.noop),
            ],
            state_operations=[
                migrations.AddField(
                    model_name="user",
                    name="email_verified",
                    field=models.BooleanField(default=False),
                ),
            ],
        ),
        migrations.CreateModel(
            name="AuthEmailToken",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("token_hash", models.CharField(max_length=64, unique=True)),
                ("purpose", models.CharField(choices=[("verify_email", "Подтверждение почты"), ("login", "Подтверждение входа")], max_length=20)),
                ("expires_at", models.DateTimeField()),
                ("consumed_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="auth_email_tokens", to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.AddIndex(
            model_name="authemailtoken",
            index=models.Index(fields=["user", "purpose", "expires_at"], name="auth_token_user_purpose_idx"),
        ),
        migrations.CreateModel(
            name="TrustedDevice",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("token_hash", models.CharField(max_length=64, unique=True)),
                ("label", models.CharField(blank=True, default="", max_length=200)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("last_used_at", models.DateTimeField(auto_now=True)),
                ("expires_at", models.DateTimeField()),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="trusted_devices", to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.AddIndex(
            model_name="trusteddevice",
            index=models.Index(fields=["user", "expires_at"], name="trusted_device_user_exp_idx"),
        ),
    ]
