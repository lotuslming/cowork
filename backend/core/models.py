from __future__ import annotations

import secrets
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone


class Project(models.Model):
    name = models.CharField(max_length=200)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="projects_created")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.name


class Board(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="boards")
    name = models.CharField(max_length=200)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="boards_created")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.name


class BoardMember(models.Model):
    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        ADMIN = "admin", "Admin"
        MEMBER = "member", "Member"

    board = models.ForeignKey(Board, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="board_memberships")
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.MEMBER)
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("board", "user")]


class BoardInvite(models.Model):
    board = models.ForeignKey(Board, on_delete=models.CASCADE, related_name="invites")
    invited_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="invites_sent")
    email = models.EmailField(blank=True, default="")
    token = models.CharField(max_length=64, unique=True, db_index=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="invites_revoked",
    )
    accepted_at = models.DateTimeField(null=True, blank=True)
    accepted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="invites_accepted",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    @staticmethod
    def new_token() -> str:
        return secrets.token_urlsafe(32)

    def is_expired(self) -> bool:
        return bool(self.expires_at and timezone.now() >= self.expires_at)

    def is_active(self) -> bool:
        return self.revoked_at is None and self.accepted_at is None and not self.is_expired()


class Column(models.Model):
    board = models.ForeignKey(Board, on_delete=models.CASCADE, related_name="columns")
    name = models.CharField(max_length=100)
    position = models.IntegerField(default=0, db_index=True)

    class Meta:
        ordering = ["position", "id"]


class Category(models.Model):
    board = models.ForeignKey(Board, on_delete=models.CASCADE, related_name="categories")
    name = models.CharField(max_length=50)
    color = models.CharField(max_length=20, default="#64748b")
    sort = models.IntegerField(default=0)

    class Meta:
        unique_together = [("board", "name")]
        ordering = ["sort", "id"]


class Card(models.Model):
    class Status(models.TextChoices):
        TODO = "todo", "Todo"
        DOING = "doing", "Doing"
        DONE = "done", "Done"

    column = models.ForeignKey(Column, on_delete=models.CASCADE, related_name="cards")
    title = models.CharField(max_length=200)
    content_markdown = models.TextField(blank=True, default="")
    # Cache of sanitized HTML for faster board rendering; recompute on save or async.
    content_html = models.TextField(blank=True, default="")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.TODO, db_index=True)
    due_at = models.DateTimeField(null=True, blank=True, db_index=True)
    position = models.IntegerField(default=0, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="cards_created")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True, db_index=True)

    categories = models.ManyToManyField(Category, through="CardCategory", related_name="cards", blank=True)

    class Meta:
        ordering = ["position", "id"]

    def save(self, *args, **kwargs):
        # Keep a cached, sanitized HTML representation to speed up board rendering.
        from .utils import render_card_html

        self.content_html = render_card_html(self.content_markdown)
        super().save(*args, **kwargs)


class CardAssignee(models.Model):
    card = models.ForeignKey(Card, on_delete=models.CASCADE, related_name="assignees")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)

    class Meta:
        unique_together = [("card", "user")]


class CardCategory(models.Model):
    card = models.ForeignKey(Card, on_delete=models.CASCADE)
    category = models.ForeignKey(Category, on_delete=models.CASCADE)

    class Meta:
        unique_together = [("card", "category")]


class Attachment(models.Model):
    class OwnerType(models.TextChoices):
        CARD = "card", "Card"
        CHAT = "chat", "Chat"

    owner_type = models.CharField(max_length=10, choices=OwnerType.choices, db_index=True)
    owner_id = models.BigIntegerField(db_index=True)
    # Denormalized for efficient permission checks and board-scoped listing.
    board = models.ForeignKey("Board", on_delete=models.CASCADE, related_name="attachments")
    storage_id = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    current_version = models.PositiveIntegerField(default=1)
    file = models.FileField(upload_to="attachments/%Y/%m/")
    filename = models.CharField(max_length=255)
    mime = models.CharField(max_length=200, blank=True, default="")
    size = models.BigIntegerField(default=0)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)


class ChatMessage(models.Model):
    board = models.ForeignKey(Board, on_delete=models.CASCADE, related_name="chat_messages")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    content = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)


class ChatAttachment(models.Model):
    message = models.ForeignKey(ChatMessage, on_delete=models.CASCADE, related_name="attachments")
    attachment = models.ForeignKey(Attachment, on_delete=models.CASCADE)


class AttachmentVersion(models.Model):
    class Source(models.TextChoices):
        UPLOAD = "upload", "Upload"
        ONLYOFFICE = "onlyoffice", "OnlyOffice"

    attachment = models.ForeignKey(Attachment, on_delete=models.CASCADE, related_name="versions")
    version = models.PositiveIntegerField()
    storage_key = models.CharField(max_length=500)
    filename = models.CharField(max_length=255)
    mime = models.CharField(max_length=200, blank=True, default="")
    size = models.BigIntegerField(default=0)
    source = models.CharField(max_length=20, choices=Source.choices)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("attachment", "version")]
        ordering = ["-version", "-id"]


class AttachmentAudit(models.Model):
    class Action(models.TextChoices):
        UPLOAD = "upload", "Upload"
        ONLYOFFICE_SAVE = "onlyoffice_save", "OnlyOfficeSave"
        DELETE = "delete", "Delete"

    attachment = models.ForeignKey(Attachment, on_delete=models.CASCADE, related_name="audits")
    action = models.CharField(max_length=30, choices=Action.choices)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    meta = models.JSONField(default=dict, blank=True)


class UploadSession(models.Model):
    class Status(models.TextChoices):
        INIT = "init", "Init"
        COMPLETE = "complete", "Complete"
        ABORTED = "aborted", "Aborted"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    board = models.ForeignKey(Board, on_delete=models.CASCADE, related_name="upload_sessions")
    owner_type = models.CharField(max_length=10, choices=Attachment.OwnerType.choices, db_index=True)
    owner_id = models.BigIntegerField(db_index=True)
    filename = models.CharField(max_length=255)
    mime = models.CharField(max_length=200, blank=True, default="")
    total_size = models.BigIntegerField(default=0)
    chunk_size = models.IntegerField(default=0)
    total_chunks = models.IntegerField(default=0)
    received = models.JSONField(default=list, blank=True)  # list of received chunk indexes
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.INIT, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True)


class OnlyOfficeSession(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        SAVED = "saved", "Saved"
        EXPIRED = "expired", "Expired"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    attachment = models.ForeignKey(Attachment, on_delete=models.CASCADE, related_name="onlyoffice_sessions")
    board = models.ForeignKey(Board, on_delete=models.CASCADE, related_name="onlyoffice_sessions")
    opened_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    base_version = models.PositiveIntegerField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.OPEN, db_index=True)
    saved_version = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True, db_index=True)


class DirectUploadSession(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        COMPLETE = "complete", "Complete"
        ABORTED = "aborted", "Aborted"
        EXPIRED = "expired", "Expired"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    attachment = models.OneToOneField(Attachment, on_delete=models.CASCADE, related_name="direct_upload_session")
    board = models.ForeignKey(Board, on_delete=models.CASCADE, related_name="direct_upload_sessions")
    object_key = models.CharField(max_length=500)
    expected_size = models.BigIntegerField(default=0)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True, db_index=True)


class Notification(models.Model):
    class Type(models.TextChoices):
        DUE_SOON = "due_soon", "DueSoon"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications")
    board = models.ForeignKey(Board, on_delete=models.CASCADE, related_name="notifications")
    card = models.ForeignKey(Card, on_delete=models.CASCADE, related_name="notifications", null=True, blank=True)
    type = models.CharField(max_length=30, choices=Type.choices)
    title = models.CharField(max_length=200, blank=True, default="")
    body = models.TextField(blank=True, default="")
    meta = models.JSONField(default=dict, blank=True)
    read_at = models.DateTimeField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        indexes = [
            models.Index(fields=["user", "read_at", "-created_at"]),
            models.Index(fields=["user", "type", "-created_at"]),
        ]


class LLMSetting(models.Model):
    """
    OpenAI-compatible configuration.
    Note: For production, api_key should be encrypted at rest (KMS/field-level encryption).
    """

    class Scope(models.TextChoices):
        USER = "user", "User"
        BOARD = "board", "Board"

    scope = models.CharField(max_length=10, choices=Scope.choices, default=Scope.USER, db_index=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="llm_settings")
    board = models.ForeignKey(Board, on_delete=models.CASCADE, null=True, blank=True, related_name="llm_settings")

    base_url = models.CharField(max_length=500, blank=True, default="")  # e.g. http://host:port/v1
    api_key = models.CharField(max_length=500, blank=True, default="")
    model = models.CharField(max_length=200, blank=True, default="gpt-4o-mini")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["user", "scope"]), models.Index(fields=["board", "scope"])]
