from __future__ import annotations

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0005_notifications"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="LLMSetting",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("scope", models.CharField(choices=[("user", "User"), ("board", "Board")], db_index=True, default="user", max_length=10)),
                ("base_url", models.CharField(blank=True, default="", max_length=500)),
                ("api_key", models.CharField(blank=True, default="", max_length=500)),
                ("model", models.CharField(blank=True, default="gpt-4o-mini", max_length=200)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("board", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name="llm_settings", to="core.board")),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="llm_settings", to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.AddIndex(
            model_name="llmsetting",
            index=models.Index(fields=["user", "scope"], name="core_llmset_user_id_9e63a4_idx"),
        ),
        migrations.AddIndex(
            model_name="llmsetting",
            index=models.Index(fields=["board", "scope"], name="core_llmset_board_i_5d5ab8_idx"),
        ),
    ]

