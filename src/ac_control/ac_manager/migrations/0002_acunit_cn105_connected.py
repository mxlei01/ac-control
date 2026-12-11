"""Add `ACUnit.cn105_connected` (the agent's CN105 link state) and `ACUnit.running_version`."""

from django.db import migrations, models


class Migration(migrations.Migration):
    """Store the CN105 link state apart from HTTP reachability, and the agent's running code version."""

    dependencies = [
        ("ac_manager", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="acunit",
            name="cn105_connected",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="acunit",
            name="running_version",
            field=models.CharField(blank=True, default="", max_length=32),
        ),
    ]
