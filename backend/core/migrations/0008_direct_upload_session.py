from __future__ import annotations

import uuid

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0007_onlyoffice_session"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="DirectUploadSession",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("object_key", models.CharField(max_length=500)),
                ("expected_size", models.BigIntegerField(default=0)),
                ("status", models.CharField(choices=[("pending", "Pending"), ("complete", "Complete"), ("aborted", "Aborted"), ("expired", "Expired")], db_index=True, default="pending", max_length=20)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("expires_at", models.DateTimeField(blank=True, db_index=True, null=True)),
                ("attachment", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="direct_upload_session", to="core.attachment")),
                ("board", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="direct_upload_sessions", to="core.board")),
                ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ],
        ),
    ]

