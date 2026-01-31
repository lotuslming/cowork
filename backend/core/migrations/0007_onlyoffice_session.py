from __future__ import annotations

import uuid

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0006_llm_setting"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="OnlyOfficeSession",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("base_version", models.PositiveIntegerField()),
                ("status", models.CharField(choices=[("open", "Open"), ("saved", "Saved"), ("expired", "Expired")], db_index=True, default="open", max_length=20)),
                ("saved_version", models.PositiveIntegerField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("expires_at", models.DateTimeField(blank=True, db_index=True, null=True)),
                ("attachment", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="onlyoffice_sessions", to="core.attachment")),
                ("board", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="onlyoffice_sessions", to="core.board")),
                ("opened_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ],
        ),
    ]

