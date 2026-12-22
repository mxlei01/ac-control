"""Add `ACUnit.target_temp_step`, the setpoint step the indoor unit can hold."""

from django.db import migrations, models


class Migration(migrations.Migration):
    """Store the setpoint step the agent reports, with a database default for versions that do not know it."""

    dependencies = [
        ("ac_manager", "0003_remove_acunit_button_fields"),
    ]

    operations = [
        migrations.AddField(
            model_name="acunit",
            name="target_temp_step",
            field=models.FloatField(db_default=0.5, default=0.5),
        ),
    ]
