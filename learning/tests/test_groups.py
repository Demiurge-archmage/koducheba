from django.test import TestCase
from django.urls import reverse

from learning.models import GroupInvitation, Module, SiteNotification, StudyGroup, User


class GroupInvitationWorkflowTests(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(
            username="teacher_inv", password="safe-password-123", full_name="Teacher One", is_teacher=True
        )
        self.teacher_two = User.objects.create_user(
            username="teacher_two", password="safe-password-123", full_name="Teacher Two", is_teacher=True
        )
        self.student = User.objects.create_user(
            username="student_inv", password="safe-password-123", full_name="Student One"
        )
        self.group = StudyGroup.objects.create(name="Group A", teacher=self.teacher)
        self.group_two = StudyGroup.objects.create(name="Group B", teacher=self.teacher_two)

    def test_inviting_student_does_not_add_membership_until_accepted(self):
        self.client.force_login(self.teacher)
        response = self.client.post(reverse("add_student_to_group", args=[self.group.pk]), {"user_id": self.student.pk})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(self.group.students.filter(pk=self.student.pk).exists())
        invitation = GroupInvitation.objects.get(group=self.group, student=self.student)
        self.assertEqual(invitation.status, GroupInvitation.STATUS_PENDING)
        self.assertTrue(
            SiteNotification.objects.filter(
                recipient=self.student, invitation=invitation, notification_type=SiteNotification.TYPE_GROUP_INVITATION
            ).exists()
        )

    def test_student_can_accept_invitations_to_multiple_teachers_groups(self):
        for group, teacher in ((self.group, self.teacher), (self.group_two, self.teacher_two)):
            invitation = GroupInvitation.objects.create(group=group, student=self.student, invited_by=teacher)
            SiteNotification.objects.create(
                recipient=self.student,
                actor=teacher,
                group=group,
                invitation=invitation,
                notification_type=SiteNotification.TYPE_GROUP_INVITATION,
                message="Invitation",
            )
            self.client.force_login(self.student)
            response = self.client.post(
                reverse("respond_to_group_invitation", args=[invitation.pk]), {"response": "accept"}
            )
            self.assertEqual(response.status_code, 302)
            self.assertTrue(group.students.filter(pk=self.student.pk).exists())
            self.assertEqual(invitation.__class__.objects.get(pk=invitation.pk).status, GroupInvitation.STATUS_ACCEPTED)
        self.assertEqual(self.student.student_groups.count(), 2)
        self.assertTrue(
            SiteNotification.objects.filter(
                recipient=self.teacher, notification_type=SiteNotification.TYPE_GROUP_INVITATION_RESPONSE
            ).exists()
        )
        self.assertTrue(
            SiteNotification.objects.filter(
                recipient=self.teacher_two, notification_type=SiteNotification.TYPE_GROUP_INVITATION_RESPONSE
            ).exists()
        )

    def test_rejection_does_not_add_student_and_notifies_teacher(self):
        invitation = GroupInvitation.objects.create(group=self.group, student=self.student, invited_by=self.teacher)
        self.client.force_login(self.student)
        response = self.client.post(
            reverse("respond_to_group_invitation", args=[invitation.pk]), {"response": "reject"}
        )
        self.assertEqual(response.status_code, 302)
        invitation.refresh_from_db()
        self.assertEqual(invitation.status, GroupInvitation.STATUS_REJECTED)
        self.assertFalse(self.group.students.filter(pk=self.student.pk).exists())
        self.assertTrue(
            SiteNotification.objects.filter(
                recipient=self.teacher,
                invitation=invitation,
                notification_type=SiteNotification.TYPE_GROUP_INVITATION_RESPONSE,
            ).exists()
        )

    def test_other_student_cannot_respond_to_invitation(self):
        other = User.objects.create_user(username="other_student", password="safe-password-123", full_name="Other")
        invitation = GroupInvitation.objects.create(group=self.group, student=self.student, invited_by=self.teacher)
        self.client.force_login(other)
        response = self.client.post(
            reverse("respond_to_group_invitation", args=[invitation.pk]), {"response": "accept"}
        )
        self.assertEqual(response.status_code, 404)
        self.assertFalse(self.group.students.filter(pk=other.pk).exists())

    def test_student_dashboard_shows_separate_group_sections(self):
        self.group.students.add(self.student)
        self.group_two.students.add(self.student)
        module_a = Module.objects.create(title="Module A", created_by=self.teacher)
        module_b = Module.objects.create(title="Module B", created_by=self.teacher_two)
        module_a.groups.add(self.group)
        module_b.groups.add(self.group_two)
        self.client.force_login(self.student)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Group A")
        self.assertContains(response, "Group B")
        self.assertContains(response, "Module A")
        self.assertContains(response, "Module B")

    def test_notification_inbox_is_private_and_mark_all_read_works(self):
        notification = SiteNotification.objects.create(
            recipient=self.student,
            actor=self.teacher,
            group=self.group,
            notification_type=SiteNotification.TYPE_GROUP_INVITATION_RESPONSE,
            message="Test notification",
        )
        self.client.force_login(self.student)
        response = self.client.get(reverse("notifications"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Test notification")
        notification.refresh_from_db()
        self.assertTrue(notification.is_read)
        self.assertContains(response, "Новое")

        self.client.force_login(self.teacher_two)
        response = self.client.get(reverse("notifications"))
        self.assertNotContains(response, "Test notification")

        self.client.force_login(self.student)
        self.client.post(reverse("notifications"), {"action": "mark_all_read"})
        notification.refresh_from_db()
        self.assertTrue(notification.is_read)


class StudentSearchTests(TestCase):
    """Поиск учеников для приглашения в группу: ранжирование и исключения на уровне БД."""

    def setUp(self):
        self.teacher = User.objects.create_user(
            username="search_teacher", password="safe-password-123", full_name="Search Teacher", is_teacher=True
        )
        self.group = StudyGroup.objects.create(name="Search Group", teacher=self.teacher)
        self.ivan = User.objects.create_user(username="ivan@example.com", password="x", full_name="иван петров")
        self.ivanova = User.objects.create_user(username="ivanova@example.com", password="x", full_name="мария иванова")
        self.petr = User.objects.create_user(username="petr@example.com", password="x", full_name="пётр сидоров")
        self.other_teacher = User.objects.create_user(
            username="search_other_t", password="x", full_name="Other Teacher", is_teacher=True
        )

    def search(self, query):
        from learning.services.students import search_students_for_group

        return search_students_for_group(self.group, query)

    def test_exact_match_ranks_first_and_members_are_excluded(self):
        self.group.students.add(self.ivanova)
        results = self.search("ivan@example.com")
        self.assertEqual([user.pk for user in results], [self.ivan.pk])

    def test_prefix_match_on_full_name(self):
        results = self.search("Иван")
        self.assertEqual(results[0].pk, self.ivan.pk)
        self.assertIn(self.ivanova.pk, [user.pk for user in results])

    def test_query_by_numeric_id(self):
        results = self.search(str(self.petr.pk))
        self.assertEqual([user.pk for user in results], [self.petr.pk])

    def test_pending_invitees_and_teachers_are_excluded(self):
        from learning.models import GroupInvitation

        GroupInvitation.objects.create(group=self.group, student=self.petr, invited_by=self.teacher)
        results = self.search("petr")
        self.assertNotIn(self.petr.pk, [user.pk for user in results])
        results = self.search("teacher")
        self.assertEqual(list(results), [])

    def test_multi_word_query_matches_all_parts(self):
        results = self.search("Иванов Мария")
        self.assertEqual([user.pk for user in results], [self.ivanova.pk])
