from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("learning", "0007_group_invitations_and_notifications")]

    operations = [migrations.DeleteModel(name="TeacherInvitation")]
