# Generated initial migration for ac_manager

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="ACUnit",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("slug", models.SlugField(max_length=64, unique=True)),
                ("name", models.CharField(max_length=120)),
                ("room", models.CharField(blank=True, default="", max_length=120)),
                (
                    "model_name",
                    models.CharField(blank=True, default="Mitsubishi CN105", max_length=120),
                ),
                ("host", models.CharField(default="127.0.0.1", max_length=255)),
                ("port", models.PositiveIntegerField(default=8081)),
                (
                    "serial_port",
                    models.CharField(default="/dev/serial0", max_length=120),
                ),
                ("led_gpio", models.PositiveIntegerField(default=17)),
                ("button_gpio", models.PositiveIntegerField(default=27)),
                ("enabled", models.BooleanField(default=True)),
                ("power", models.CharField(default="OFF", max_length=8)),
                ("mode", models.CharField(default="COOL", max_length=16)),
                ("target_temp", models.FloatField(default=22.0)),
                ("room_temp", models.FloatField(default=24.0)),
                ("fan_speed", models.CharField(default="AUTO", max_length=16)),
                ("vane", models.CharField(default="AUTO", max_length=16)),
                ("wide_vane", models.CharField(default="|", max_length=16)),
                ("operating", models.BooleanField(default=False)),
                ("is_online", models.BooleanField(default=False)),
                ("mock_mode", models.BooleanField(default=False)),
                ("led_state", models.BooleanField(default=False)),
                ("button_press_count", models.PositiveIntegerField(default=0)),
                ("agent_version", models.CharField(blank=True, default="", max_length=32)),
                ("last_synced_at", models.DateTimeField(blank=True, null=True)),
                ("last_error", models.TextField(blank=True, default="")),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "ordering": ["room", "name"],
            },
        ),
        migrations.CreateModel(
            name="ACSchedule",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("name", models.CharField(max_length=120)),
                (
                    "time_of_day",
                    models.CharField(help_text="24-hour HH:MM", max_length=5),
                ),
                (
                    "days_csv",
                    models.CharField(
                        default="mon,tue,wed,thu,fri,sat,sun",
                        help_text="Comma-separated days of week",
                        max_length=64,
                    ),
                ),
                ("enabled", models.BooleanField(default=True)),
                ("power", models.CharField(default="ON", max_length=8)),
                ("mode", models.CharField(blank=True, default="", max_length=16)),
                ("target_temp", models.FloatField(blank=True, null=True)),
                ("fan_speed", models.CharField(blank=True, default="", max_length=16)),
                ("vane", models.CharField(blank=True, default="", max_length=16)),
                ("last_triggered_at", models.DateTimeField(blank=True, null=True)),
                (
                    "unit",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="schedules",
                        to="ac_manager.acunit",
                    ),
                ),
            ],
            options={
                "ordering": ["time_of_day", "name"],
            },
        ),
        migrations.CreateModel(
            name="CommandLog",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("source", models.CharField(default="webui", max_length=64)),
                ("summary", models.CharField(max_length=255)),
                ("success", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "unit",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="logs",
                        to="ac_manager.acunit",
                    ),
                ),
            ],
            options={
                "ordering": ["-created_at"],
            },
        ),
    ]
