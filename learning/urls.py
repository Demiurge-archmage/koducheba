from django.urls import path

from . import views


urlpatterns = [
    path("", views.index, name="index"),
    path("register", views.register, name="register"),
    path("verify-email/<str:token>", views.verify_email, name="verify_email"),
    path("verify-email-code", views.verify_email_code, name="verify_email_code"),
    path("profile", views.profile_settings, name="profile_settings"),
    path("verify-login", views.verify_login, name="verify_login"),
    path("coordinator", views.coordinator_panel, name="coordinator_panel"),
    path("login", views.login_view, name="login"),
    path("logout", views.logout_view, name="logout"),
    path("set-theme", views.set_theme, name="set_theme"),
    path("notifications", views.notifications, name="notifications"),
    path("group-invitations/<int:invitation_id>/respond", views.respond_to_group_invitation, name="respond_to_group_invitation"),

    path("dashboard", views.dashboard, name="dashboard"),
    path(
        "module/<int:module_id>",
        views.view_module,
        name="view_module",
    ),
    path(
        "task/<int:task_id>",
        views.task_editor,
        name="task_editor",
    ),

    path("check_code", views.check_code, name="check_code"),
    path("submissions/<int:submission_id>", views.submission_status, name="submission_status"),
    path("save_code", views.save_code, name="save_code"),
    path("reset_code", views.reset_code, name="reset_code"),
    path("task/<int:task_id>/quiz", views.submit_quiz, name="submit_quiz"),

    path(
        "create_module",
        views.create_module,
        name="create_module",
    ),
    path(
        "add_task/<int:module_id>",
        views.add_task,
        name="add_task",
    ),
    path("upload_json", views.upload_json, name="upload_json"),
    path("module/<int:module_id>/upload_task_json", views.upload_task_json, name="upload_task_json"),
    path("task/<int:task_id>/download_json", views.download_task_json, name="download_task_json"),
    path("groups", views.study_groups, name="study_groups"),
    path("groups/<int:group_id>", views.study_group_detail, name="study_group_detail"),
    path("groups/<int:group_id>/progress", views.group_progress, name="group_progress"),
    path("groups/<int:group_id>/tasks/<int:task_id>/students/<int:student_id>/comment", views.save_task_comment, name="save_task_comment"),
    path("groups/<int:group_id>/students/search", views.search_students_for_group, name="search_students_for_group"),
    path("groups/<int:group_id>/students/add", views.add_student_to_group, name="add_student_to_group"),
    path("groups/<int:group_id>/students/<int:user_id>/remove", views.remove_student_from_group, name="remove_student_from_group"),
    path("groups/<int:group_id>/delete", views.delete_study_group, name="delete_study_group"),
    path("module/<int:module_id>/edit", views.edit_module, name="edit_module"),
    path("module/<int:module_id>/delete", views.delete_module, name="delete_module"),
    path("module/<int:module_id>/duplicate", views.duplicate_module, name="duplicate_module"),
    path("module/<int:module_id>/reorder_tasks", views.reorder_tasks, name="reorder_tasks"),
    path("task/<int:task_id>/duplicate", views.duplicate_task, name="duplicate_task"),
    path("task/<int:task_id>/edit", views.edit_task, name="edit_task"),
    path("task/<int:task_id>/delete", views.delete_task, name="delete_task"),
]
