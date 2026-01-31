from __future__ import annotations

from datetime import timedelta

from celery import shared_task
from django.utils import timezone

from pathlib import Path

from django.conf import settings
from django.core.files.storage import default_storage

from .models import (
    Attachment,
    AttachmentAudit,
    AttachmentVersion,
    Card,
    DirectUploadSession,
    Notification,
    OnlyOfficeSession,
    UploadSession,
)


@shared_task
def ping():
    return {"ok": True}


@shared_task
def notify_due_cards():
    """
    Create in-app notifications for cards that are due soon.
    Minimal MVP:
    - due window: next 30 minutes
    - recipients: card assignees
    - de-dupe: avoid creating same (user, card, type) within last 2 hours
    """
    now = timezone.now()
    window_end = now + timedelta(minutes=30)
    dedupe_since = now - timedelta(hours=2)

    qs = (
        Card.objects.filter(due_at__isnull=False, due_at__gte=now, due_at__lte=window_end)
        .exclude(status=Card.Status.DONE)
        .select_related("column__board")
        .prefetch_related("assignees")
    )

    created = 0
    for card in qs:
        board = card.column.board
        assignee_ids = list(card.assignees.values_list("user_id", flat=True))
        if not assignee_ids:
            continue

        for uid in assignee_ids:
            exists = Notification.objects.filter(
                user_id=uid,
                card=card,
                type=Notification.Type.DUE_SOON,
                created_at__gte=dedupe_since,
            ).exists()
            if exists:
                continue
            Notification.objects.create(
                user_id=uid,
                board=board,
                card=card,
                type=Notification.Type.DUE_SOON,
                title="Card due soon",
                body=card.title,
                meta={"due_at": card.due_at.isoformat()},
            )
            created += 1
    return {"created": created}


@shared_task
def cleanup_files():
    """
    Housekeeping:
    - Delete expired temp upload chunks under MEDIA_ROOT/uploads/tmp
    - Mark expired OnlyOffice sessions
    - Delete old attachment versions beyond retention
    """
    now = timezone.now()

    # Expire sessions
    OnlyOfficeSession.objects.filter(expires_at__isnull=False, expires_at__lte=now, status=OnlyOfficeSession.Status.OPEN).update(
        status=OnlyOfficeSession.Status.EXPIRED
    )

    # Expire direct upload sessions and delete dangling objects/attachments.
    expired_direct = DirectUploadSession.objects.filter(
        expires_at__isnull=False, expires_at__lte=now, status=DirectUploadSession.Status.PENDING
    ).select_related("attachment")

    deleted_direct = 0
    if getattr(settings, "STORAGE_BACKEND", "local") in ("minio", "s3"):
        import boto3

        client = boto3.client(
            "s3",
            endpoint_url=getattr(settings, "AWS_S3_ENDPOINT_URL", None) or None,
            aws_access_key_id=getattr(settings, "AWS_ACCESS_KEY_ID", None) or None,
            aws_secret_access_key=getattr(settings, "AWS_SECRET_ACCESS_KEY", None) or None,
            region_name=getattr(settings, "AWS_S3_REGION_NAME", None) or None,
        )
        bucket = getattr(settings, "AWS_STORAGE_BUCKET_NAME", "") or ""
    else:
        client = None
        bucket = ""

    for s in expired_direct:
        att = s.attachment
        if client and bucket and att.file and att.file.name:
            try:
                client.delete_object(Bucket=bucket, Key=att.file.name)
            except Exception:
                pass
        s.status = DirectUploadSession.Status.EXPIRED
        s.save(update_fields=["status"])
        att.delete()
        deleted_direct += 1

    # Cleanup upload tmp dirs by expired sessions
    expired_uploads = UploadSession.objects.filter(expires_at__isnull=False, expires_at__lte=now).values_list("id", flat=True)
    removed_tmp = 0
    for sid in expired_uploads:
        tmp_dir = Path(str(settings.MEDIA_ROOT)) / "uploads" / "tmp" / str(sid)
        if tmp_dir.exists():
            import shutil

            shutil.rmtree(tmp_dir, ignore_errors=True)
            removed_tmp += 1

    # Retention policy
    keep_versions = int(getattr(settings, "ATTACHMENT_RETAIN_VERSIONS", 10))
    keep_days = int(getattr(settings, "ATTACHMENT_RETAIN_DAYS", 90))
    cutoff = now - timedelta(days=keep_days)

    deleted_versions = 0
    # Iterate attachments and delete old versions, but never delete current version.
    for att in Attachment.objects.all().only("id", "current_version"):
        qs = AttachmentVersion.objects.filter(attachment=att).exclude(version=att.current_version).order_by("-version")
        keep_ids = list(qs.filter(created_at__gte=cutoff).values_list("id", flat=True)[:keep_versions])
        old = qs.exclude(id__in=keep_ids)
        for v in old:
            key = v.storage_key
            if key:
                try:
                    default_storage.delete(key)
                except Exception:
                    # If storage delete fails, keep DB record (best-effort).
                    continue
            vnum = v.version
            v.delete()
            AttachmentAudit.objects.create(
                attachment=att,
                action=AttachmentAudit.Action.DELETE,
                actor=None,
                meta={"deleted_version": vnum, "reason": "retention"},
            )
            deleted_versions += 1

    return {"removed_tmp_dirs": removed_tmp, "deleted_versions": deleted_versions, "deleted_direct_uploads": deleted_direct}
