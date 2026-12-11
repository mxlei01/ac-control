"""Remove `ACUnit.button_gpio` and `ACUnit.button_press_count`: the design no longer has a physical switch."""

from django.db import migrations


class Migration(migrations.Migration):
    """Drop the physical switch's GPIO pin and its press counter from `ACUnit`."""

    dependencies = [
        ("ac_manager", "0002_acunit_cn105_connected"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="acunit",
            name="button_gpio",
        ),
        migrations.RemoveField(
            model_name="acunit",
            name="button_press_count",
        ),
    ]
