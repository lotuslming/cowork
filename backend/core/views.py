from __future__ import annotations

import json
from datetime import timedelta
import math
import os
import shutil
from typing import Optional
from urllib.parse import urlparse
from urllib.parse import urljoin

import jwt
import requests
import boto3
from asgiref.sync import async_to_sync
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files import File
from django.db import transaction
from django.db.models import Q
from django.db import connection
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from channels.layers import get_channel_layer
from django.views.decorators.csrf import csrf_exempt
from rest_framework import permissions, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response

from .models import (
    Attachment,
    AttachmentAudit,
    AttachmentVersion,
    Board,
    BoardInvite,
    BoardMember,
    Card,
    Category,
    ChatMessage,
    Column,
    Notification,
    Project,
    LLMSetting,
    UploadSession,
    OnlyOfficeSession,
    DirectUploadSession,
)
from .permissions import get_board_role, is_board_member
from .serializers import (
    AttachmentSerializer,
    AttachmentVersionSerializer,
    BoardInviteSerializer,
    BoardMemberSerializer,
    BoardSerializer,
    CardSerializer,
    CardLiteSerializer,
    ChatMessageSerializer,
    CategorySerializer,
    ColumnSerializer,
    ProjectSerializer,
    NotificationSerializer,
    LLMSettingSerializer,
)

def _broadcast_board_event(*, board_id: int, payload: dict) -> None:
    channel_layer = get_channel_layer()
    if not channel_layer:
        return
    async_to_sync(channel_layer.group_send)(
        f"board_events_{board_id}",
        {"type": "board.event", "payload": payload},
    )


def _broadcast_chat_message(*, board_id: int, payload: dict) -> None:
    channel_layer = get_channel_layer()
    if not channel_layer:
        return
    async_to_sync(channel_layer.group_send)(
        f"board_chat_{board_id}",
        {"type": "chat.message", "payload": payload},
    )


def _attachment_storage_name(*, att: Attachment, version: int, filename: str) -> str:
    # Keep versioned files immutable; this is the key to supporting basic version history.
    safe = os.path.basename(filename or "file")
    now = timezone.now()
    return f"attachments/{now:%Y/%m}/{att.storage_id}/v{version}/{safe}"


def _s3_client(*, public: bool = False):
    endpoint_url = getattr(settings, "AWS_S3_ENDPOINT_URL", None) or None
    if public:
        endpoint_url = getattr(settings, "S3_PUBLIC_ENDPOINT_URL", "") or endpoint_url
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=getattr(settings, "AWS_ACCESS_KEY_ID", None) or None,
        aws_secret_access_key=getattr(settings, "AWS_SECRET_ACCESS_KEY", None) or None,
        region_name=getattr(settings, "AWS_S3_REGION_NAME", None) or None,
    )


def _s3_bucket() -> str:
    return getattr(settings, "AWS_STORAGE_BUCKET_NAME", "") or ""


def _upload_tmp_dir(session_id) -> str:
    return os.path.join(settings.MEDIA_ROOT, "uploads", "tmp", str(session_id))


def _resolve_openai_url(base_url: str) -> str:
    base = (base_url or "").rstrip("/")
    if not base:
        return "https://api.openai.com/v1/chat/completions"
    if base.endswith("/v1"):
        return base + "/chat/completions"
    # Assume OpenAI-compatible root.
    return base + "/v1/chat/completions"


def _get_llm_setting(*, user, board: Board) -> Optional[LLMSetting]:
    # Prefer board-level setting, fallback to user-level.
    s = LLMSetting.objects.filter(user=user, scope=LLMSetting.Scope.BOARD, board=board).order_by("-id").first()
    if s:
        return s
    return LLMSetting.objects.filter(user=user, scope=LLMSetting.Scope.USER, board__isnull=True).order_by("-id").first()


def _call_openai_chat(*, setting: LLMSetting, messages: list[dict], temperature: float = 0.2) -> str:
    url = _resolve_openai_url(setting.base_url)
    headers = {"Content-Type": "application/json"}
    if setting.api_key:
        headers["Authorization"] = f"Bearer {setting.api_key}"
    payload = {"model": setting.model or "gpt-4o-mini", "messages": messages, "temperature": temperature}
    r = requests.post(url, headers=headers, json=payload, timeout=120)
    r.raise_for_status()
    data = r.json()
    return (((data.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""


def _make_onlyoffice_doc_key(*, attachment_id: int, storage_id, base_version: int, session_id) -> str:
    # Keep this parseable for callback validation (avoid '-' because UUIDs contain it).
    return f"att:{attachment_id}|sid:{storage_id}|v:{base_version}|sess:{session_id}"


@api_view(["POST"])
@permission_classes([permissions.IsAuthenticated])
def uploads_init(request):
    owner_type = request.data.get("owner_type")
    try:
        owner_id = int(request.data.get("owner_id"))
    except Exception:
        raise ValidationError({"owner_id": "invalid"})

    filename = (request.data.get("filename") or "").strip() or "file"
    mime = (request.data.get("mime") or "").strip()
    try:
        total_size = int(request.data.get("total_size") or 0)
        chunk_size = int(request.data.get("chunk_size") or 0)
    except Exception:
        raise ValidationError({"total_size": "invalid", "chunk_size": "invalid"})

    if chunk_size <= 0 or chunk_size > 20 * 1024 * 1024:
        raise ValidationError({"chunk_size": "invalid"})

    if owner_type == Attachment.OwnerType.CARD:
        card = get_object_or_404(Card, pk=owner_id)
        board = card.column.board
    elif owner_type == Attachment.OwnerType.CHAT:
        try:
            board_id = int(request.data.get("board_id"))
        except Exception:
            raise ValidationError({"board_id": "invalid"})
        board = get_object_or_404(Board, pk=board_id)
    else:
        raise ValidationError({"owner_type": "invalid"})

    if not is_board_member(user=request.user, board_id=board.id):
        raise PermissionDenied("not a board member")

    total_chunks = int(math.ceil(total_size / chunk_size)) if total_size else 0
    expires_at = timezone.now() + timedelta(days=1)

    session = UploadSession.objects.create(
        board=board,
        owner_type=owner_type,
        owner_id=owner_id,
        filename=filename,
        mime=mime,
        total_size=total_size,
        chunk_size=chunk_size,
        total_chunks=total_chunks,
        created_by=request.user,
        expires_at=expires_at,
    )

    os.makedirs(_upload_tmp_dir(session.id), exist_ok=True)
    return Response(
        {
            "session_id": str(session.id),
            "total_chunks": total_chunks,
            "expires_at": expires_at,
        }
    )


@api_view(["POST"])
@permission_classes([permissions.IsAuthenticated])
def uploads_chunk(request, session_id):
    session = get_object_or_404(UploadSession, pk=session_id, created_by=request.user)
    if session.status != UploadSession.Status.INIT:
        raise ValidationError({"status": "not init"})
    if session.expires_at and timezone.now() >= session.expires_at:
        return Response({"error": "upload expired"}, status=410)

    try:
        index = int(request.data.get("index"))
    except Exception:
        raise ValidationError({"index": "invalid"})

    if session.total_chunks and (index < 0 or index >= session.total_chunks):
        raise ValidationError({"index": "out of range"})

    chunk = request.FILES.get("chunk")
    if not chunk:
        raise ValidationError({"chunk": "required"})

    tmp_dir = _upload_tmp_dir(session.id)
    os.makedirs(tmp_dir, exist_ok=True)
    chunk_path = os.path.join(tmp_dir, f"{index}.part")

    with open(chunk_path, "wb") as f:
        for c in chunk.chunks():
            f.write(c)

    received = set(session.received or [])
    received.add(index)
    session.received = sorted(received)
    session.save(update_fields=["received"])
    return Response({"ok": True, "received": len(session.received)})


@api_view(["POST"])
@permission_classes([permissions.IsAuthenticated])
def uploads_complete(request, session_id):
    session = get_object_or_404(UploadSession, pk=session_id, created_by=request.user)
    if session.status != UploadSession.Status.INIT:
        raise ValidationError({"status": "not init"})
    if session.expires_at and timezone.now() >= session.expires_at:
        return Response({"error": "upload expired"}, status=410)

    if session.total_chunks:
        expected = set(range(session.total_chunks))
        got = set(session.received or [])
        if got != expected:
            raise ValidationError({"received": "incomplete"})

    tmp_dir = _upload_tmp_dir(session.id)
    assembled_path = os.path.join(tmp_dir, "assembled.bin")

    with open(assembled_path, "wb") as out:
        for idx in range(session.total_chunks):
            part = os.path.join(tmp_dir, f"{idx}.part")
            if not os.path.exists(part):
                raise ValidationError({"received": "missing chunk"})
            with open(part, "rb") as inp:
                shutil.copyfileobj(inp, out, length=1024 * 1024)

    size = os.path.getsize(assembled_path)

    att = Attachment.objects.create(
        owner_type=session.owner_type,
        owner_id=session.owner_id,
        board=session.board,
        filename=session.filename,
        mime=session.mime,
        size=size,
        created_by=request.user,
    )
    key = _attachment_storage_name(att=att, version=att.current_version, filename=att.filename)
    with open(assembled_path, "rb") as fp:
        att.file.save(key, File(fp), save=False)
    att.save(update_fields=["file"])

    AttachmentVersion.objects.create(
        attachment=att,
        version=att.current_version,
        storage_key=att.file.name,
        filename=att.filename,
        mime=att.mime,
        size=att.size,
        source=AttachmentVersion.Source.UPLOAD,
        created_by=request.user,
    )
    AttachmentAudit.objects.create(
        attachment=att,
        action=AttachmentAudit.Action.UPLOAD,
        actor=request.user,
        meta={"owner_type": att.owner_type, "owner_id": att.owner_id, "source": "chunked"},
    )

    session.status = UploadSession.Status.COMPLETE
    session.save(update_fields=["status"])
    shutil.rmtree(tmp_dir, ignore_errors=True)

    return Response(AttachmentSerializer(att, context={"request": request}).data)


@api_view(["DELETE"])
@permission_classes([permissions.IsAuthenticated])
def uploads_abort(request, session_id):
    session = get_object_or_404(UploadSession, pk=session_id, created_by=request.user)
    session.status = UploadSession.Status.ABORTED
    session.save(update_fields=["status"])
    shutil.rmtree(_upload_tmp_dir(session.id), ignore_errors=True)
    return Response({"aborted": True})


@api_view(["POST"])
@permission_classes([permissions.IsAuthenticated])
def uploads_presign_init(request):
    """
    Direct-to-S3/MinIO upload (big files):
      1) POST /api/uploads/presign/init/ -> returns presigned PUT url + attachment_id
      2) Client PUTs bytes to presigned url
      3) POST /api/uploads/presign/<attachment_id>/complete/ -> server HEADs object, finalizes size + audit
    """
    if getattr(settings, "STORAGE_BACKEND", "local") not in ("minio", "s3"):
        raise ValidationError({"storage": "presign requires STORAGE_BACKEND=minio|s3"})

    owner_type = request.data.get("owner_type")
    try:
        owner_id = int(request.data.get("owner_id"))
    except Exception:
        raise ValidationError({"owner_id": "invalid"})

    filename = (request.data.get("filename") or "").strip() or "file"
    mime = (request.data.get("mime") or "").strip() or "application/octet-stream"
    try:
        total_size = int(request.data.get("total_size") or 0)
    except Exception:
        total_size = 0

    if owner_type == Attachment.OwnerType.CARD:
        card = get_object_or_404(Card, pk=owner_id)
        board = card.column.board
    elif owner_type == Attachment.OwnerType.CHAT:
        try:
            board_id = int(request.data.get("board_id"))
        except Exception:
            raise ValidationError({"board_id": "invalid"})
        board = get_object_or_404(Board, pk=board_id)
    else:
        raise ValidationError({"owner_type": "invalid"})

    if not is_board_member(user=request.user, board_id=board.id):
        raise PermissionDenied("not a board member")

    # Create attachment placeholder to allocate storage_id and record permissions.
    # IMPORTANT: do NOT create AttachmentVersion/Audit until complete() succeeds.
    att = Attachment.objects.create(
        owner_type=owner_type,
        owner_id=owner_id,
        board=board,
        file="",
        filename=filename,
        mime=mime,
        size=0,
        created_by=request.user,
    )
    key = _attachment_storage_name(att=att, version=att.current_version, filename=att.filename)
    att.file.name = key
    att.save(update_fields=["file"])

    session = DirectUploadSession.objects.create(
        attachment=att,
        board=board,
        object_key=key,
        expected_size=total_size,
        created_by=request.user,
        expires_at=timezone.now() + timedelta(hours=2),
    )

    bucket = _s3_bucket()
    if not bucket:
        raise ValidationError({"storage": "S3_BUCKET not configured"})
    client = _s3_client(public=True)
    upload_url = client.generate_presigned_url(
        "put_object",
        Params={"Bucket": bucket, "Key": key, "ContentType": mime},
        ExpiresIn=3600,
    )
    return Response({"attachment_id": att.id, "session_id": str(session.id), "object_key": key, "upload_url": upload_url})


@api_view(["POST"])
@permission_classes([permissions.IsAuthenticated])
def uploads_presign_complete(request, attachment_id: int):
    if getattr(settings, "STORAGE_BACKEND", "local") not in ("minio", "s3"):
        raise ValidationError({"storage": "presign requires STORAGE_BACKEND=minio|s3"})

    att = get_object_or_404(Attachment, pk=attachment_id)
    if not is_board_member(user=request.user, board_id=att.board_id):
        raise PermissionDenied("not a board member")

    session = getattr(att, "direct_upload_session", None)
    if not session:
        raise ValidationError({"session": "missing"})
    if session.status == DirectUploadSession.Status.COMPLETE:
        return Response(AttachmentSerializer(att, context={"request": request}).data)
    if session.expires_at and timezone.now() >= session.expires_at:
        session.status = DirectUploadSession.Status.EXPIRED
        session.save(update_fields=["status"])
        return Response({"error": "upload expired"}, status=410)

    bucket = _s3_bucket()
    if not bucket:
        raise ValidationError({"storage": "S3_BUCKET not configured"})
    client = _s3_client(public=False)
    try:
        head = client.head_object(Bucket=bucket, Key=att.file.name)
    except Exception:
        return Response({"error": "object not found"}, status=404)

    size = int(head.get("ContentLength") or 0)
    mime = head.get("ContentType") or att.mime
    with transaction.atomic():
        att = Attachment.objects.select_for_update().get(pk=att.id)
        session = DirectUploadSession.objects.select_for_update().get(attachment=att)
        if session.status == DirectUploadSession.Status.COMPLETE:
            return Response(AttachmentSerializer(att, context={"request": request}).data)

        att.size = size
        att.mime = mime
        att.save(update_fields=["size", "mime"])

        AttachmentVersion.objects.create(
            attachment=att,
            version=att.current_version,
            storage_key=att.file.name,
            filename=att.filename,
            mime=att.mime,
            size=att.size,
            source=AttachmentVersion.Source.UPLOAD,
            created_by=request.user,
        )
        AttachmentAudit.objects.create(
            attachment=att,
            action=AttachmentAudit.Action.UPLOAD,
            actor=request.user,
            meta={"source": "presign_complete", "size": size, "session_id": str(session.id)},
        )
        session.status = DirectUploadSession.Status.COMPLETE
        session.save(update_fields=["status"])

    return Response(AttachmentSerializer(att, context={"request": request}).data)


@api_view(["DELETE"])
@permission_classes([permissions.IsAuthenticated])
def uploads_presign_abort(request, attachment_id: int):
    if getattr(settings, "STORAGE_BACKEND", "local") not in ("minio", "s3"):
        raise ValidationError({"storage": "presign requires STORAGE_BACKEND=minio|s3"})

    att = get_object_or_404(Attachment, pk=attachment_id)
    if att.created_by_id != request.user.id:
        raise PermissionDenied("only uploader can abort")
    session = getattr(att, "direct_upload_session", None)
    if not session:
        raise ValidationError({"session": "missing"})
    if session.status in (DirectUploadSession.Status.COMPLETE,):
        raise ValidationError({"status": "already complete"})

    bucket = _s3_bucket()
    client = _s3_client(public=False)
    try:
        client.delete_object(Bucket=bucket, Key=att.file.name)
    except Exception:
        pass

    session.status = DirectUploadSession.Status.ABORTED
    session.save(update_fields=["status"])
    att.delete()
    return Response({"aborted": True})


@api_view(["GET"])
@permission_classes([permissions.AllowAny])
def health(request):
    return Response({"ok": True})


class ProjectViewSet(viewsets.ModelViewSet):
    serializer_class = ProjectSerializer

    def get_queryset(self):
        return Project.objects.filter(created_by=self.request.user).order_by("-id")

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)


class BoardViewSet(viewsets.ModelViewSet):
    serializer_class = BoardSerializer

    def get_queryset(self):
        return Board.objects.filter(memberships__user=self.request.user).distinct().order_by("-id")

    def perform_create(self, serializer):
        project = serializer.validated_data["project"]
        if project.created_by_id != self.request.user.id:
            raise PermissionDenied("invalid project")

        board = serializer.save(created_by=self.request.user)
        BoardMember.objects.create(board=board, user=self.request.user, role=BoardMember.Role.OWNER)

    def perform_update(self, serializer):
        board = self.get_object()
        role = get_board_role(user=self.request.user, board_id=board.id)
        if role not in (BoardMember.Role.OWNER, BoardMember.Role.ADMIN):
            raise PermissionDenied("insufficient role")
        new_project = serializer.validated_data.get("project")
        if new_project and new_project.id != board.project_id:
            raise ValidationError({"project": "changing project not allowed"})
        serializer.save()

    def perform_destroy(self, instance):
        role = get_board_role(user=self.request.user, board_id=instance.id)
        if role != BoardMember.Role.OWNER:
            raise PermissionDenied("only owner can delete board")
        instance.delete()

    @action(detail=True, methods=["GET"])
    def snapshot(self, request, pk=None):
        """
        Efficient initial board load:
        - columns
        - lightweight cards (no heavy fields beyond cached HTML)
        """
        board = self.get_object()
        columns = list(board.columns.all().order_by("position", "id"))
        col_data = ColumnSerializer(columns, many=True).data

        # Filtering hooks (expand later)
        status = request.query_params.get("status")
        assignee_id = request.query_params.get("assignee_id")
        category_id = request.query_params.get("category_id")
        q = (request.query_params.get("q") or "").strip()

        qs = (
            Card.objects.filter(column__board=board)
            .select_related("column")
            .prefetch_related("assignees", "categories")
        )
        if status:
            qs = qs.filter(status=status)
        if assignee_id:
            qs = qs.filter(assignees__user_id=int(assignee_id))
        if category_id:
            qs = qs.filter(categories__id=int(category_id))
        if q:
            qs = qs.filter(Q(title__icontains=q) | Q(content_markdown__icontains=q))

        qs = qs.order_by("column_id", "position", "id")

        cards = CardLiteSerializer(qs, many=True).data

        categories = CategorySerializer(board.categories.all(), many=True).data
        members = BoardMemberSerializer(board.memberships.select_related("user").all(), many=True).data
        return Response({"board": BoardSerializer(board).data, "columns": col_data, "cards": cards, "categories": categories, "members": members})

    @action(detail=True, methods=["GET"])
    def search(self, request, pk=None):
        """
        Board-scoped search (MVP):
        - If using PostgreSQL, use full-text search on title/content_markdown.
        - Otherwise fallback to icontains.
        """
        board = self.get_object()
        q = (request.query_params.get("q") or "").strip()
        if not q:
            raise ValidationError({"q": "required"})

        qs = Card.objects.filter(column__board=board).select_related("column").prefetch_related("assignees", "categories")

        if connection.vendor == "postgresql":
            try:
                from django.contrib.postgres.search import SearchQuery, SearchRank, SearchVector

                vector = SearchVector("title", weight="A") + SearchVector("content_markdown", weight="B")
                query = SearchQuery(q)
                qs = qs.annotate(rank=SearchRank(vector, query)).filter(rank__gt=0.0).order_by("-rank", "updated_at")
            except Exception:
                qs = qs.filter(Q(title__icontains=q) | Q(content_markdown__icontains=q)).order_by("-updated_at")
        else:
            qs = qs.filter(Q(title__icontains=q) | Q(content_markdown__icontains=q)).order_by("-updated_at")

        page = self.paginate_queryset(qs)
        if page is not None:
            ser = CardLiteSerializer(page, many=True)
            return self.get_paginated_response(ser.data)
        return Response(CardLiteSerializer(qs, many=True).data)

    @action(detail=True, methods=["POST"], url_path="llm/ask")
    def llm_ask(self, request, pk=None):
        board = self.get_object()
        question = (request.data.get("question") or "").strip()
        if not question:
            raise ValidationError({"question": "required"})

        setting = _get_llm_setting(user=request.user, board=board)
        if not setting:
            raise ValidationError({"llm": "no llm setting configured"})

        card_ids = request.data.get("card_ids") or []
        if not isinstance(card_ids, list) or not card_ids:
            raise ValidationError({"card_ids": "required (select cards to ground the answer)"})

        cards = (
            Card.objects.filter(column__board=board, id__in=card_ids)
            .select_related("column")
            .order_by("column_id", "position", "id")
        )
        context = "\n\n".join([f"- {c.title}\n{c.content_markdown}".strip() for c in cards])

        messages = [
            {"role": "system", "content": "You are a helpful assistant for a team kanban board. Answer based on provided board context."},
            {"role": "user", "content": f"Board context:\n{context}\n\nQuestion:\n{question}"},
        ]

        try:
            answer = _call_openai_chat(setting=setting, messages=messages)
        except requests.RequestException as e:
            raise ValidationError({"llm": f"request failed: {e}"})

        return Response({"answer": answer})

    @action(detail=True, methods=["POST"], url_path="llm/summarize")
    def llm_summarize(self, request, pk=None):
        board = self.get_object()
        setting = _get_llm_setting(user=request.user, board=board)
        if not setting:
            raise ValidationError({"llm": "no llm setting configured"})

        card_ids = request.data.get("card_ids") or []
        if not isinstance(card_ids, list) or not card_ids:
            raise ValidationError({"card_ids": "required"})

        instruction = (request.data.get("instruction") or "Summarize the selected items into a structured Markdown document.").strip()

        cards = (
            Card.objects.filter(column__board=board, id__in=card_ids)
            .select_related("column")
            .order_by("column_id", "position", "id")
        )
        context = "\n\n".join([f"## {c.title}\n{c.content_markdown}".strip() for c in cards])

        messages = [
            {"role": "system", "content": "You are a helpful assistant. Output Markdown."},
            {"role": "user", "content": f"{instruction}\n\nSelected content:\n{context}"},
        ]
        try:
            doc = _call_openai_chat(setting=setting, messages=messages)
        except requests.RequestException as e:
            raise ValidationError({"llm": f"request failed: {e}"})
        return Response({"markdown": doc})

    @action(detail=True, methods=["GET"])
    def chat(self, request, pk=None):
        board = self.get_object()
        q = (request.query_params.get("q") or "").strip()
        qs = (
            ChatMessage.objects.filter(board=board)
            .select_related("user")
            .prefetch_related("attachments__attachment")
            .order_by("-id")
        )
        if q:
            qs = qs.filter(content__icontains=q)
        page = self.paginate_queryset(qs)
        if page is not None:
            ser = ChatMessageSerializer(page, many=True)
            return self.get_paginated_response(ser.data)
        return Response(ChatMessageSerializer(qs, many=True).data)

    @action(detail=True, methods=["POST"], url_path="chat/send")
    def chat_send(self, request, pk=None):
        """
        Send a chat message with optional file attachments.
        This is REST-based to support multipart uploads; receivers get message via WebSocket.
        """
        board = self.get_object()
        if not is_board_member(user=request.user, board_id=board.id):
            raise PermissionDenied("not a board member")

        content = (request.data.get("content") or "").strip()
        if not content and not request.FILES.getlist("files"):
            raise ValidationError({"content": "content or files required"})
        if len(content) > 5000:
            content = content[:5000]

        msg = ChatMessage.objects.create(board=board, user=request.user, content=content)

        # Attach files (optional)
        files = request.FILES.getlist("files")
        for f in files:
            filename = getattr(f, "name", "")
            mime = getattr(f, "content_type", "")
            size = getattr(f, "size", 0)
            att = Attachment.objects.create(
                owner_type=Attachment.OwnerType.CHAT,
                owner_id=msg.id,
                board=board,
                file=f,
                filename=filename,
                mime=mime,
                size=size,
                created_by=request.user,
            )
            desired = _attachment_storage_name(att=att, version=att.current_version, filename=att.filename)
            if att.file.name != desired:
                att.file.save(desired, f, save=False)
                att.save(update_fields=["file"])
            AttachmentVersion.objects.create(
                attachment=att,
                version=att.current_version,
                storage_key=att.file.name,
                filename=att.filename,
                mime=att.mime,
                size=att.size,
                source=AttachmentVersion.Source.UPLOAD,
                created_by=request.user,
            )
            AttachmentAudit.objects.create(
                attachment=att,
                action=AttachmentAudit.Action.UPLOAD,
                actor=request.user,
                meta={"owner_type": att.owner_type, "owner_id": att.owner_id},
            )
            # Link to message
            from .models import ChatAttachment

            ChatAttachment.objects.create(message=msg, attachment=att)

        payload = ChatMessageSerializer(msg, context={"request": request}).data
        _broadcast_chat_message(board_id=board.id, payload=payload)
        return Response(payload)

    @action(detail=True, methods=["POST"])
    def invite(self, request, pk=None):
        board = self.get_object()
        role = get_board_role(user=request.user, board_id=board.id)
        if role not in (BoardMember.Role.OWNER, BoardMember.Role.ADMIN):
            raise PermissionDenied("insufficient role")
        expires_at = timezone.now() + timedelta(days=settings.BOARD_INVITE_TTL_DAYS)
        invite = BoardInvite.objects.create(
            board=board,
            invited_by=request.user,
            email=request.data.get("email", ""),
            token=BoardInvite.new_token(),
            expires_at=expires_at,
        )
        return Response(BoardInviteSerializer(invite).data)

    @action(detail=True, methods=["GET"], url_path="invites")
    def list_invites(self, request, pk=None):
        board = self.get_object()
        role = get_board_role(user=request.user, board_id=board.id)
        if role not in (BoardMember.Role.OWNER, BoardMember.Role.ADMIN):
            raise PermissionDenied("insufficient role")
        qs = BoardInvite.objects.filter(board=board).order_by("-id")
        return Response(BoardInviteSerializer(qs, many=True).data)

    @action(detail=True, methods=["POST"], url_path=r"invites/(?P<invite_id>\d+)/revoke")
    def revoke_invite(self, request, pk=None, invite_id=None):
        board = self.get_object()
        role = get_board_role(user=request.user, board_id=board.id)
        if role not in (BoardMember.Role.OWNER, BoardMember.Role.ADMIN):
            raise PermissionDenied("insufficient role")

        invite = get_object_or_404(BoardInvite, pk=int(invite_id), board=board)
        if invite.revoked_at is None and invite.accepted_at is None:
            invite.revoked_at = timezone.now()
            invite.revoked_by = request.user
            invite.save(update_fields=["revoked_at", "revoked_by"])
        return Response({"revoked": True})

    @action(detail=True, methods=["GET"], url_path="members")
    def members(self, request, pk=None):
        board = self.get_object()
        qs = BoardMember.objects.filter(board=board).select_related("user").order_by("id")
        return Response(BoardMemberSerializer(qs, many=True).data)

    @action(detail=True, methods=["DELETE"], url_path=r"members/(?P<user_id>\d+)")
    def remove_member(self, request, pk=None, user_id=None):
        board = self.get_object()
        actor_role = get_board_role(user=request.user, board_id=board.id)
        if actor_role not in (BoardMember.Role.OWNER, BoardMember.Role.ADMIN):
            raise PermissionDenied("insufficient role")

        member = get_object_or_404(BoardMember, board=board, user_id=int(user_id))
        if member.role == BoardMember.Role.OWNER:
            raise PermissionDenied("cannot remove owner")
        member.delete()
        return Response({"removed": True})

    @action(detail=True, methods=["POST"], url_path=r"members/(?P<user_id>\d+)/role")
    def set_member_role(self, request, pk=None, user_id=None):
        board = self.get_object()
        actor_role = get_board_role(user=request.user, board_id=board.id)
        if actor_role != BoardMember.Role.OWNER:
            raise PermissionDenied("only owner can change roles")

        role = request.data.get("role")
        if role not in (BoardMember.Role.ADMIN, BoardMember.Role.MEMBER):
            raise ValidationError({"role": "invalid"})

        member = get_object_or_404(BoardMember, board=board, user_id=int(user_id))
        if member.role == BoardMember.Role.OWNER:
            raise PermissionDenied("cannot change owner role")
        member.role = role
        member.save(update_fields=["role"])
        return Response({"updated": True, "role": role})

    @action(detail=False, methods=["POST"], permission_classes=[permissions.IsAuthenticated])
    def accept_invite(self, request):
        token = request.data.get("token", "")
        invite = get_object_or_404(BoardInvite, token=token)
        if invite.revoked_at is not None:
            raise PermissionDenied("invite revoked")
        if invite.is_expired():
            return Response({"error": "invite expired"}, status=410)
        if invite.accepted_at is not None and invite.accepted_by_id != request.user.id:
            raise PermissionDenied("invite already used")

        BoardMember.objects.get_or_create(board=invite.board, user=request.user, defaults={"role": BoardMember.Role.MEMBER})
        if invite.accepted_at is None:
            invite.accepted_at = timezone.now()
            invite.accepted_by = request.user
            invite.save(update_fields=["accepted_at", "accepted_by"])
        return Response({"joined": True, "board_id": invite.board_id})


class ColumnViewSet(viewsets.ModelViewSet):
    serializer_class = ColumnSerializer

    def get_queryset(self):
        return Column.objects.filter(board__memberships__user=self.request.user).distinct().order_by("position", "id")

    def perform_create(self, serializer):
        board = serializer.validated_data["board"]
        role = get_board_role(user=self.request.user, board_id=board.id)
        if role not in (BoardMember.Role.OWNER, BoardMember.Role.ADMIN):
            raise PermissionDenied("insufficient role")
        serializer.save()

    def perform_update(self, serializer):
        column = self.get_object()
        new_board = serializer.validated_data.get("board")
        if new_board and new_board.id != column.board_id:
            raise ValidationError({"board": "cross-board update not allowed"})
        role = get_board_role(user=self.request.user, board_id=column.board_id)
        if role not in (BoardMember.Role.OWNER, BoardMember.Role.ADMIN):
            raise PermissionDenied("insufficient role")
        serializer.save()

    def perform_destroy(self, instance):
        role = get_board_role(user=self.request.user, board_id=instance.board_id)
        if role not in (BoardMember.Role.OWNER, BoardMember.Role.ADMIN):
            raise PermissionDenied("insufficient role")
        instance.delete()

class CategoryViewSet(viewsets.ModelViewSet):
    serializer_class = CategorySerializer

    def get_queryset(self):
        qs = Category.objects.filter(board__memberships__user=self.request.user).distinct()
        board_id = self.request.query_params.get("board")
        if board_id:
            qs = qs.filter(board_id=int(board_id))
        return qs.order_by("sort", "id")

    def perform_create(self, serializer):
        board = serializer.validated_data["board"]
        role = get_board_role(user=self.request.user, board_id=board.id)
        if role not in (BoardMember.Role.OWNER, BoardMember.Role.ADMIN):
            raise PermissionDenied("insufficient role")
        serializer.save()

    def perform_update(self, serializer):
        category = self.get_object()
        new_board = serializer.validated_data.get("board")
        if new_board and new_board.id != category.board_id:
            raise ValidationError({"board": "cross-board update not allowed"})
        role = get_board_role(user=self.request.user, board_id=category.board_id)
        if role not in (BoardMember.Role.OWNER, BoardMember.Role.ADMIN):
            raise PermissionDenied("insufficient role")
        serializer.save()

    def perform_destroy(self, instance):
        role = get_board_role(user=self.request.user, board_id=instance.board_id)
        if role not in (BoardMember.Role.OWNER, BoardMember.Role.ADMIN):
            raise PermissionDenied("insufficient role")
        instance.delete()


class CardViewSet(viewsets.ModelViewSet):
    serializer_class = CardSerializer

    def get_queryset(self):
        return Card.objects.filter(column__board__memberships__user=self.request.user).distinct().order_by("position", "id")

    def perform_create(self, serializer):
        column = serializer.validated_data["column"]
        if not is_board_member(user=self.request.user, board_id=column.board_id):
            raise PermissionDenied("not a board member")
        card = serializer.save(created_by=self.request.user)
        _broadcast_board_event(
            board_id=card.column.board_id,
            payload={"type": "card.created", "card": CardLiteSerializer(card).data},
        )

    def perform_update(self, serializer):
        card = self.get_object()
        # Prevent cross-board reassignment.
        new_column = serializer.validated_data.get("column")
        if new_column and new_column.board_id != card.column.board_id:
            raise ValidationError({"column": "cross-board move not allowed"})
        if not is_board_member(user=self.request.user, board_id=card.column.board_id):
            raise PermissionDenied("not a board member")
        card = serializer.save()
        _broadcast_board_event(
            board_id=card.column.board_id,
            payload={"type": "card.updated", "card": CardLiteSerializer(card).data},
        )

    def perform_destroy(self, instance):
        role = get_board_role(user=self.request.user, board_id=instance.column.board_id)
        if role not in (BoardMember.Role.OWNER, BoardMember.Role.ADMIN):
            raise PermissionDenied("insufficient role")
        board_id = instance.column.board_id
        card_id = instance.id
        instance.delete()
        _broadcast_board_event(board_id=board_id, payload={"type": "card.deleted", "card_id": card_id})

    @action(detail=True, methods=["POST"])
    def move(self, request, pk=None):
        card = self.get_object()
        new_column_id = int(request.data.get("column_id", card.column_id))
        new_column = get_object_or_404(Column, pk=new_column_id)
        if new_column.board_id != card.column.board_id:
            raise ValidationError({"column_id": "cross-board move not allowed"})
        if not is_board_member(user=self.request.user, board_id=new_column.board_id):
            raise PermissionDenied("not a board member")

        card.column_id = new_column_id
        card.position = int(request.data.get("position", card.position))
        card.save(update_fields=["column_id", "position", "updated_at", "content_html"])
        _broadcast_board_event(
            board_id=new_column.board_id,
            payload={"type": "card.moved", "card": CardLiteSerializer(card).data},
        )
        return Response({"ok": True})

    @action(detail=True, methods=["POST"])
    def mark_done(self, request, pk=None):
        card = self.get_object()
        if not is_board_member(user=request.user, board_id=card.column.board_id):
            raise PermissionDenied("not a board member")
        card.status = Card.Status.DONE
        card.save(update_fields=["status", "updated_at", "content_html"])
        _broadcast_board_event(
            board_id=card.column.board_id,
            payload={"type": "card.updated", "card": CardLiteSerializer(card).data},
        )
        return Response({"ok": True})

    @action(detail=True, methods=["POST"])
    def mark_todo(self, request, pk=None):
        card = self.get_object()
        if not is_board_member(user=request.user, board_id=card.column.board_id):
            raise PermissionDenied("not a board member")
        card.status = Card.Status.TODO
        card.save(update_fields=["status", "updated_at", "content_html"])
        _broadcast_board_event(
            board_id=card.column.board_id,
            payload={"type": "card.updated", "card": CardLiteSerializer(card).data},
        )
        return Response({"ok": True})


class AttachmentViewSet(viewsets.ModelViewSet):
    serializer_class = AttachmentSerializer

    def get_queryset(self):
        return Attachment.objects.filter(board__memberships__user=self.request.user).distinct().order_by("-id")

    def perform_create(self, serializer):
        owner_type = self.request.data.get("owner_type")
        try:
            owner_id = int(self.request.data.get("owner_id"))
        except Exception:
            raise ValidationError({"owner_id": "invalid"})

        if owner_type == Attachment.OwnerType.CARD:
            card = get_object_or_404(Card, pk=owner_id)
            board = card.column.board
        elif owner_type == Attachment.OwnerType.CHAT:
            try:
                board_id = int(self.request.data.get("board_id"))
            except Exception:
                raise ValidationError({"board_id": "invalid"})
            board = get_object_or_404(Board, pk=board_id)
            if owner_id:
                msg = get_object_or_404(ChatMessage, pk=owner_id)
                if msg.board_id != board.id:
                    raise ValidationError({"owner_id": "chat message not in this board"})
        else:
            raise ValidationError({"owner_type": "invalid"})

        if not BoardMember.objects.filter(board=board, user=self.request.user).exists():
            raise PermissionDenied("not a board member")

        f = self.request.FILES.get("file")
        size = getattr(f, "size", 0) if f else 0
        filename = self.request.data.get("filename") or (getattr(f, "name", "") if f else "")
        mime = self.request.data.get("mime") or (getattr(f, "content_type", "") if f else "")
        att = serializer.save(created_by=self.request.user, size=size, board=board, filename=filename, mime=mime)

        # Ensure file stored under a versioned name (v1); move if needed.
        if att.file and att.file.name and f:
            desired = _attachment_storage_name(att=att, version=att.current_version, filename=att.filename)
            if att.file.name != desired:
                # Save again under desired name; old file may remain (acceptable for MVP).
                att.file.save(desired, f, save=False)
                att.save(update_fields=["file"])

        AttachmentVersion.objects.get_or_create(
            attachment=att,
            version=att.current_version,
            defaults={
                "storage_key": att.file.name,
                "filename": att.filename,
                "mime": att.mime,
                "size": att.size,
                "source": AttachmentVersion.Source.UPLOAD,
                "created_by": self.request.user,
            },
        )
        AttachmentAudit.objects.create(
            attachment=att,
            action=AttachmentAudit.Action.UPLOAD,
            actor=self.request.user,
            meta={"owner_type": att.owner_type, "owner_id": att.owner_id},
        )

    def perform_destroy(self, instance):
        # Allow deletion by uploader or board admin/owner.
        if instance.created_by_id == self.request.user.id:
            AttachmentAudit.objects.create(attachment=instance, action=AttachmentAudit.Action.DELETE, actor=self.request.user, meta={})
            instance.delete()
            return
        role = get_board_role(user=self.request.user, board_id=instance.board_id)
        if role not in (BoardMember.Role.OWNER, BoardMember.Role.ADMIN):
            raise PermissionDenied("insufficient role")
        AttachmentAudit.objects.create(attachment=instance, action=AttachmentAudit.Action.DELETE, actor=self.request.user, meta={})
        instance.delete()

    @action(detail=True, methods=["GET"])
    def versions(self, request, pk=None):
        att = self.get_object()
        qs = AttachmentVersion.objects.filter(attachment=att).order_by("-version")
        return Response(AttachmentVersionSerializer(qs, many=True).data)

    @action(detail=False, methods=["POST"], url_path="bulk")
    def bulk_upload(self, request):
        """
        Upload multiple files for the same owner in one request.
        Expected multipart:
          - owner_type: card|chat
          - owner_id: int
          - board_id: required for chat
          - files: multiple
        """
        owner_type = request.data.get("owner_type")
        try:
            owner_id = int(request.data.get("owner_id"))
        except Exception:
            raise ValidationError({"owner_id": "invalid"})

        if owner_type == Attachment.OwnerType.CARD:
            card = get_object_or_404(Card, pk=owner_id)
            board = card.column.board
        elif owner_type == Attachment.OwnerType.CHAT:
            try:
                board_id = int(request.data.get("board_id"))
            except Exception:
                raise ValidationError({"board_id": "invalid"})
            board = get_object_or_404(Board, pk=board_id)
            if owner_id:
                msg = get_object_or_404(ChatMessage, pk=owner_id)
                if msg.board_id != board.id:
                    raise ValidationError({"owner_id": "chat message not in this board"})
        else:
            raise ValidationError({"owner_type": "invalid"})

        if not is_board_member(user=request.user, board_id=board.id):
            raise PermissionDenied("not a board member")

        files = request.FILES.getlist("files")
        if not files:
            raise ValidationError({"files": "required"})

        created = []
        for f in files:
            filename = getattr(f, "name", "")
            mime = getattr(f, "content_type", "")
            size = getattr(f, "size", 0)

            att = Attachment.objects.create(
                owner_type=owner_type,
                owner_id=owner_id,
                board=board,
                file=f,
                filename=filename,
                mime=mime,
                size=size,
                created_by=request.user,
            )
            desired = _attachment_storage_name(att=att, version=att.current_version, filename=att.filename)
            if att.file.name != desired:
                att.file.save(desired, f, save=False)
                att.save(update_fields=["file"])

            AttachmentVersion.objects.create(
                attachment=att,
                version=att.current_version,
                storage_key=att.file.name,
                filename=att.filename,
                mime=att.mime,
                size=att.size,
                source=AttachmentVersion.Source.UPLOAD,
                created_by=request.user,
            )
            AttachmentAudit.objects.create(
                attachment=att,
                action=AttachmentAudit.Action.UPLOAD,
                actor=request.user,
                meta={"owner_type": owner_type, "owner_id": owner_id},
            )
            created.append(att)

        return Response(AttachmentSerializer(created, many=True, context={"request": request}).data)

    @action(detail=True, methods=["GET"])
    def onlyoffice_config(self, request, pk=None):
        """
        Provide OnlyOffice editor config for an attachment (docx/xlsx/pptx/txt).

        This is a starter stub: it returns a config and JWT token, and expects OnlyOffice to call back
        to /api/onlyoffice/callback/<attachment_id>/ with the same JWT secret.
        """
        att = self.get_object()
        if not is_board_member(user=request.user, board_id=att.board_id):
            raise PermissionDenied("not a board member")

        # Create an edit session; callback must match this session and base_version.
        session = OnlyOfficeSession.objects.create(
            attachment=att,
            board_id=att.board_id,
            opened_by=request.user,
            base_version=att.current_version,
            expires_at=timezone.now() + timedelta(hours=8),
        )

        # OnlyOffice server (documentserver) fetches document.url and posts callbackUrl.
        # Those URLs must be reachable from the OnlyOffice container, so we use APP_INTERNAL_URL,
        # and we avoid redirect-to-public-host issues by generating an internal presigned GET for S3/MinIO.
        if getattr(settings, "STORAGE_BACKEND", "local") in ("minio", "s3"):
            client = _s3_client(public=False)
            bucket = _s3_bucket()
            if not bucket:
                raise ValidationError({"storage": "S3_BUCKET not configured"})
            internal_file_url = client.generate_presigned_url(
                "get_object",
                Params={"Bucket": bucket, "Key": att.file.name},
                ExpiresIn=300,
            )
        else:
            internal_file_url = urljoin(settings.APP_INTERNAL_URL.rstrip("/") + "/", f"api/attachments/{att.id}/download/")
        internal_callback_url = urljoin(settings.APP_INTERNAL_URL.rstrip("/") + "/", f"api/onlyoffice/callback/{att.id}/")

        ext = (att.filename.split(".")[-1].lower() if "." in att.filename else "")
        if ext in {"xlsx", "xls", "csv"}:
            doc_type = "cell"
        elif ext in {"pptx", "ppt"}:
            doc_type = "slide"
        else:
            doc_type = "word"

        document = {
            "fileType": (att.filename.split(".")[-1] if "." in att.filename else ""),
            "key": _make_onlyoffice_doc_key(
                attachment_id=att.id,
                storage_id=att.storage_id,
                base_version=att.current_version,
                session_id=session.id,
            ),
            "title": att.filename,
            "url": internal_file_url,
        }

        editor_config = {
            "callbackUrl": internal_callback_url,
            "lang": "zh",
            "mode": "edit",
            "user": {"id": str(request.user.id), "name": request.user.get_username()},
        }

        config = {
            "document": document,
            "documentType": doc_type,
            "editorConfig": editor_config,
            "height": "100%",
            "width": "100%",
        }

        if not settings.ONLYOFFICE_JWT_SECRET:
            return Response({"error": "ONLYOFFICE_JWT_SECRET not set"}, status=500)

        token = jwt.encode(config, settings.ONLYOFFICE_JWT_SECRET, algorithm="HS256")

        # Frontend typically loads OnlyOffice JS from /onlyoffice/web-apps/apps/api/documents/api.js
        # and passes { ...config, token } to DocsAPI.DocEditor.
        return Response(
            {
                "onlyoffice_public_url": settings.ONLYOFFICE_PUBLIC_URL,
                "docs_api_url": urljoin(settings.ONLYOFFICE_PUBLIC_URL.rstrip("/") + "/", "web-apps/apps/api/documents/api.js"),
                "config": config,
                "token": token,
            }
        )

    @action(detail=True, methods=["GET"])
    def download(self, request, pk=None):
        att = self.get_object()
        if getattr(settings, "STORAGE_BACKEND", "local") in ("minio", "s3"):
            # This URL is for browser clients (public). Configure S3_PUBLIC_ENDPOINT_URL accordingly.
            client = _s3_client(public=True)
            bucket = _s3_bucket()
            if not bucket:
                raise ValidationError({"storage": "S3_BUCKET not configured"})
            url = client.generate_presigned_url(
                "get_object",
                Params={"Bucket": bucket, "Key": att.file.name},
                ExpiresIn=300,
            )
            resp = HttpResponse(status=302)
            resp["Location"] = url
            return resp
        resp = HttpResponse()
        resp["X-Accel-Redirect"] = f"/media/{att.file.name}"
        resp["Content-Disposition"] = f'attachment; filename="{att.filename}"'
        resp["Content-Type"] = att.mime or "application/octet-stream"
        return resp


class NotificationViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = NotificationSerializer

    def get_queryset(self):
        return Notification.objects.filter(user=self.request.user).order_by("-id")

    @action(detail=True, methods=["POST"])
    def mark_read(self, request, pk=None):
        n = self.get_object()
        if n.read_at is None:
            n.read_at = timezone.now()
            n.save(update_fields=["read_at"])
        return Response({"ok": True})


class LLMSettingViewSet(viewsets.ModelViewSet):
    serializer_class = LLMSettingSerializer

    def get_queryset(self):
        return LLMSetting.objects.filter(user=self.request.user).order_by("-id")

    def perform_create(self, serializer):
        scope = serializer.validated_data.get("scope")
        board = serializer.validated_data.get("board")
        if scope == LLMSetting.Scope.BOARD:
            if not board:
                raise ValidationError({"board": "required for board scope"})
            role = get_board_role(user=self.request.user, board_id=board.id)
            if role not in (BoardMember.Role.OWNER, BoardMember.Role.ADMIN):
                raise PermissionDenied("insufficient role")
        else:
            # user scope should not bind to a board
            serializer.validated_data["board"] = None
        serializer.save(user=self.request.user)

    def perform_update(self, serializer):
        inst = self.get_object()
        if inst.scope == LLMSetting.Scope.BOARD and inst.board_id:
            role = get_board_role(user=self.request.user, board_id=inst.board_id)
            if role not in (BoardMember.Role.OWNER, BoardMember.Role.ADMIN):
                raise PermissionDenied("insufficient role")
        serializer.save()


@csrf_exempt
def onlyoffice_callback(request, attachment_id: int):
    """
    OnlyOffice save callback endpoint.

    Production setup should:
    - validate JWT from Authorization header
    - verify attachment belongs to board and user permissions
    - download the updated file from OnlyOffice url and overwrite stored file
    """
    if request.method != "POST":
        return JsonResponse({"error": "method not allowed"}, status=405)

    if not settings.ONLYOFFICE_JWT_SECRET:
        return JsonResponse({"error": "ONLYOFFICE_JWT_SECRET not set"}, status=500)

    payload = json.loads(request.body.decode("utf-8") or "{}")

    # OnlyOffice may send JWT in Authorization header or as payload["token"].
    auth = request.headers.get("Authorization", "")
    header_token = auth.removeprefix("Bearer ").strip() if auth.startswith("Bearer ") else ""
    body_token = payload.get("token", "")
    token = header_token or body_token
    if not token:
        return JsonResponse({"error": "missing jwt"}, status=401)
    try:
        decoded = jwt.decode(token, settings.ONLYOFFICE_JWT_SECRET, algorithms=["HS256"])
    except Exception:
        return JsonResponse({"error": "invalid jwt"}, status=401)

    # Basic binding: ensure token was minted for this attachment id.
    doc_key = ((decoded.get("document") or {}).get("key")) or ""
    if not str(doc_key).startswith(f"att:{attachment_id}|"):
        return JsonResponse({"error": "jwt attachment mismatch"}, status=401)

    status = payload.get("status")

    # OnlyOffice statuses: 2 means ready for saving, 6 means force saved.
    if status in (2, 6):
        url = payload.get("url") or payload.get("downloadUri")
        if not url:
            return JsonResponse({"error": 0})

        # Parse and validate doc key: att:<id>|sid:<uuid>|v:<int>|sess:<uuid>
        try:
            parts = dict(p.split(":", 1) for p in str(doc_key).split("|"))
            if str(parts.get("att")) != str(attachment_id):
                return JsonResponse({"error": 1})
            base_storage_id = parts["sid"]
            base_version = int(parts["v"])
            session_id = parts["sess"]
        except Exception:
            return JsonResponse({"error": 1})

        with transaction.atomic():
            att = Attachment.objects.select_for_update().get(pk=attachment_id)
            if str(att.storage_id) != str(base_storage_id):
                return JsonResponse({"error": 1})

            session = OnlyOfficeSession.objects.select_for_update().filter(id=session_id, attachment=att).first()
            if not session:
                return JsonResponse({"error": 1})
            if session.expires_at and timezone.now() >= session.expires_at:
                session.status = OnlyOfficeSession.Status.EXPIRED
                session.save(update_fields=["status"])
                return JsonResponse({"error": 1})
            if session.status == OnlyOfficeSession.Status.SAVED:
                return JsonResponse({"error": 0})
            if session.base_version != base_version:
                return JsonResponse({"error": 1})
            # Version consistency: reject if attachment has moved forward since the session started.
            if att.current_version != session.base_version:
                return JsonResponse({"error": 1})

        # Basic SSRF mitigation: Only fetch from OnlyOffice service.
        try:
            parsed = urlparse(url)
            allowed = urlparse(settings.ONLYOFFICE_BASE_URL)
            if parsed.scheme not in ("http", "https") or parsed.hostname != allowed.hostname:
                return JsonResponse({"error": 1})
        except Exception:
            return JsonResponse({"error": 1})

        try:
            r = requests.get(url, timeout=60)
            r.raise_for_status()
        except Exception:
            return JsonResponse({"error": 1})

        with transaction.atomic():
            att = Attachment.objects.select_for_update().get(pk=attachment_id)
            session = OnlyOfficeSession.objects.select_for_update().get(id=session_id, attachment=att)
            if session.status == OnlyOfficeSession.Status.SAVED:
                return JsonResponse({"error": 0})
            if att.current_version != session.base_version:
                return JsonResponse({"error": 1})

            next_version = att.current_version + 1
            new_key = _attachment_storage_name(att=att, version=next_version, filename=att.filename)
            att.file.save(new_key, ContentFile(r.content), save=False)
            att.size = len(r.content)
            att.current_version = next_version
            att.save(update_fields=["file", "size", "current_version"])

            AttachmentVersion.objects.create(
                attachment=att,
                version=att.current_version,
                storage_key=att.file.name,
                filename=att.filename,
                mime=att.mime,
                size=att.size,
                source=AttachmentVersion.Source.ONLYOFFICE,
                created_by=None,
            )
            AttachmentAudit.objects.create(
                attachment=att,
                action=AttachmentAudit.Action.ONLYOFFICE_SAVE,
                actor=None,
                meta={"status": status, "session_id": str(session.id), "base_version": session.base_version},
            )
            session.status = OnlyOfficeSession.Status.SAVED
            session.saved_version = att.current_version
            session.save(update_fields=["status", "saved_version"])
        return JsonResponse({"error": 0})
    return JsonResponse({"error": 0})
