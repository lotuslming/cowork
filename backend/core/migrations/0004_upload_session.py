from __future__ import annotations

import uuid

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0003_attachment_versioning"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="UploadSession",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("owner_type", models.CharField(choices=[("card", "Card"), ("chat", "Chat")], db_index=True, max_length=10)),
                ("owner_id", models.BigIntegerField(db_index=True)),
                ("filename", models.CharField(max_length=255)),
                ("mime", models.CharField(blank=True, default="", max_length=200)),
                ("total_size", models.BigIntegerField(default=0)),
                ("chunk_size", models.IntegerField(default=0)),
                ("total_chunks", models.IntegerField(default=0)),
                ("received", models.JSONField(blank=True, default=list)),
                ("status", models.CharField(choices=[("init", "Init"), ("complete", "Complete"), ("aborted", "Aborted")], db_index=True, default="init", max_length=20)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("expires_at", models.DateTimeField(blank=True, null=True)),
                ("board", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="upload_sessions", to="core.board")),
                ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ],
        ),
    ]

