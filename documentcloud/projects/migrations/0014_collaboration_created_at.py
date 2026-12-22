# Django
from django.db import migrations
from django.utils import timezone

# DocumentCloud
import documentcloud.core.fields

FIELD_KWARGS = {
    "editable": False,
    "help_text": "Timestamp of when the collaboration was created",
    "null": True,
    "verbose_name": "created at",
}


class Migration(migrations.Migration):

    dependencies = [
        ("projects", "0013_alter_project_options"),
    ]

    operations = [
        # Adding the column with its default would stamp every existing row with
        # the time of the migration, counting them towards users' rate limits
        migrations.AddField(
            model_name="collaboration",
            name="created_at",
            field=documentcloud.core.fields.AutoCreatedField(
                default=None, **FIELD_KWARGS
            ),
        ),
        migrations.AlterField(
            model_name="collaboration",
            name="created_at",
            field=documentcloud.core.fields.AutoCreatedField(
                default=timezone.now, **FIELD_KWARGS
            ),
        ),
    ]
