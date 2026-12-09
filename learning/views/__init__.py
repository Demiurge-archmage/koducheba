"""Представления приложения.

Точки входа сохранены для совместимости: ``learning.urls`` и строковые ссылки
``learning.views.*`` в ``learning_project/urls.py`` продолжают работать.
"""

from .auth import (
    _hash_secret as _hash_secret,
)
from .auth import (
    login_view,
    logout_view,
    profile_settings,
    register,
    verify_email,
    verify_email_code,
    verify_login,
)
from .coordinator import coordinator_panel
from .core import error_400, error_403, error_404, error_500, index, set_theme
from .dashboard import dashboard, notifications, notifications_unread_count, view_module
from .groups import (
    add_student_to_group,
    delete_study_group,
    group_progress,
    remove_student_from_group,
    respond_to_group_invitation,
    save_task_comment,
    search_students_for_group,
    study_group_detail,
    study_groups,
)
from .tasks import (
    add_task,
    check_code,
    create_module,
    delete_module,
    delete_task,
    download_task_json,
    duplicate_module,
    duplicate_task,
    edit_module,
    edit_task,
    reorder_tasks,
    reset_code,
    save_code,
    submission_status,
    submit_quiz,
    task_editor,
    upload_json,
    upload_task_json,
)

__all__ = [
    "index",
    "error_400",
    "error_403",
    "error_404",
    "error_500",
    "set_theme",
    "register",
    "verify_email",
    "verify_email_code",
    "verify_login",
    "login_view",
    "profile_settings",
    "logout_view",
    "coordinator_panel",
    "dashboard",
    "view_module",
    "notifications",
    "notifications_unread_count",
    "task_editor",
    "submit_quiz",
    "check_code",
    "submission_status",
    "save_code",
    "reset_code",
    "create_module",
    "add_task",
    "upload_json",
    "upload_task_json",
    "download_task_json",
    "edit_module",
    "delete_module",
    "duplicate_module",
    "reorder_tasks",
    "edit_task",
    "delete_task",
    "duplicate_task",
    "study_groups",
    "study_group_detail",
    "group_progress",
    "save_task_comment",
    "search_students_for_group",
    "add_student_to_group",
    "remove_student_from_group",
    "delete_study_group",
    "respond_to_group_invitation",
]
