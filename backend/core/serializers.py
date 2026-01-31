from __future__ import annotations

from django.contrib.auth import get_user_model
from rest_framework import serializers

from typing import Optional

from .models import (
    Attachment,
    AttachmentAudit,
    AttachmentVersion,
    Board,
    BoardInvite,
    BoardMember,
    ChatMessage,
    Card,
    CardAssignee,
    Category,
    Column,
    Notification,
    LLMSetting,
    Project,
)


User = get_user_model()


class UserLiteSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["id", "username", "email"]


class ProjectSerializer(serializers.ModelSerializer):
    class Meta:
        model = Project
        fields = ["id", "name", "created_by", "created_at"]
        read_only_fields = ["created_by", "created_at"]


class BoardSerializer(serializers.ModelSerializer):
    class Meta:
        model = Board
        fields = ["id", "project", "name", "created_by", "created_at"]
        read_only_fields = ["created_by", "created_at"]


class ColumnSerializer(serializers.ModelSerializer):
    class Meta:
        model = Column
        fields = ["id", "board", "name", "position"]


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ["id", "board", "name", "color", "sort"]


class CardAssigneeSerializer(serializers.ModelSerializer):
    user = UserLiteSerializer(read_only=True)

    class Meta:
        model = CardAssignee
        fields = ["id", "user"]


class CardSerializer(serializers.ModelSerializer):
    assignees = CardAssigneeSerializer(many=True, read_only=True)
    category_ids = serializers.ListField(child=serializers.IntegerField(), write_only=True, required=False)
    assignee_ids = serializers.ListField(child=serializers.IntegerField(), write_only=True, required=False)

    class Meta:
        model = Card
        fields = [
            "id",
            "column",
            "title",
            "content_markdown",
            "content_html",
            "status",
            "due_at",
            "position",
            "created_by",
            "created_at",
            "updated_at",
            "assignees",
            "category_ids",
            "assignee_ids",
        ]
        read_only_fields = ["created_by", "created_at", "updated_at"]

    def _get_board_id(self, *, instance: Optional[Card], validated_data: dict) -> int:
        if instance is not None:
            return instance.column.board_id
        column = validated_data["column"]
        return column.board_id

    def validate(self, attrs):
        attrs = super().validate(attrs)
        instance = getattr(self, "instance", None)
        board_id = self._get_board_id(instance=instance, validated_data=attrs if instance is None else {**attrs, "column": instance.column})

        # Validate category ids within board
        if "category_ids" in attrs:
            ids = list(dict.fromkeys(attrs["category_ids"]))  # de-dupe keep order
            if ids:
                cats = Category.objects.filter(board_id=board_id, id__in=ids)
                if cats.count() != len(set(ids)):
                    raise serializers.ValidationError({"category_ids": "invalid (not in this board)"})

        # Validate assignee ids are board members
        if "assignee_ids" in attrs:
            ids = list(dict.fromkeys(attrs["assignee_ids"]))
            if ids:
                member_user_ids = set(
                    BoardMember.objects.filter(board_id=board_id, user_id__in=ids).values_list("user_id", flat=True)
                )
                if member_user_ids != set(ids):
                    raise serializers.ValidationError({"assignee_ids": "invalid (not board members)"})
        return attrs

    def _sync_categories(self, *, card: Card, category_ids: Optional[list[int]]):
        if category_ids is None:
            return
        ids = list(dict.fromkeys(category_ids))
        cats = list(Category.objects.filter(board_id=card.column.board_id, id__in=ids))
        card.categories.set(cats)

    def _sync_assignees(self, *, card: Card, assignee_ids: Optional[list[int]]):
        if assignee_ids is None:
            return
        ids = list(dict.fromkeys(assignee_ids))
        # Remove missing
        CardAssignee.objects.filter(card=card).exclude(user_id__in=ids).delete()
        # Add new
        existing = set(CardAssignee.objects.filter(card=card, user_id__in=ids).values_list("user_id", flat=True))
        to_create = [CardAssignee(card=card, user_id=uid) for uid in ids if uid not in existing]
        if to_create:
            CardAssignee.objects.bulk_create(to_create)

    def create(self, validated_data):
        category_ids = validated_data.pop("category_ids", None)
        assignee_ids = validated_data.pop("assignee_ids", None)
        card = super().create(validated_data)
        self._sync_categories(card=card, category_ids=category_ids)
        self._sync_assignees(card=card, assignee_ids=assignee_ids)
        return card

    def update(self, instance, validated_data):
        category_ids = validated_data.pop("category_ids", None)
        assignee_ids = validated_data.pop("assignee_ids", None)
        card = super().update(instance, validated_data)
        self._sync_categories(card=card, category_ids=category_ids)
        self._sync_assignees(card=card, assignee_ids=assignee_ids)
        return card


class CardLiteSerializer(serializers.ModelSerializer):
    assignee_ids = serializers.SerializerMethodField()
    category_ids = serializers.SerializerMethodField()

    class Meta:
        model = Card
        fields = ["id", "column", "title", "content_html", "status", "due_at", "position", "updated_at", "assignee_ids", "category_ids"]
        read_only_fields = ["updated_at"]

    def get_assignee_ids(self, obj):
        # Prefetch-friendly when 'assignees' is prefetched.
        return [a.user_id for a in getattr(obj, "assignees", []).all()] if hasattr(obj, "assignees") else list(
            CardAssignee.objects.filter(card=obj).values_list("user_id", flat=True)
        )

    def get_category_ids(self, obj):
        return list(obj.categories.values_list("id", flat=True))


class AttachmentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Attachment
        fields = ["id", "owner_type", "owner_id", "board", "filename", "mime", "size", "file", "created_by", "created_at"]
        read_only_fields = ["created_by", "created_at", "size", "board"]


class AttachmentLiteSerializer(serializers.ModelSerializer):
    class Meta:
        model = Attachment
        fields = ["id", "filename", "mime", "size", "file", "created_at"]


class AttachmentVersionSerializer(serializers.ModelSerializer):
    class Meta:
        model = AttachmentVersion
        fields = ["id", "attachment", "version", "storage_key", "filename", "mime", "size", "source", "created_by", "created_at"]


class AttachmentAuditSerializer(serializers.ModelSerializer):
    class Meta:
        model = AttachmentAudit
        fields = ["id", "attachment", "action", "actor", "created_at", "meta"]


class BoardMemberSerializer(serializers.ModelSerializer):
    user = UserLiteSerializer(read_only=True)

    class Meta:
        model = BoardMember
        fields = ["id", "board", "user", "role", "joined_at"]
        read_only_fields = ["joined_at"]


class BoardInviteSerializer(serializers.ModelSerializer):
    is_active = serializers.SerializerMethodField()
    is_expired = serializers.SerializerMethodField()

    class Meta:
        model = BoardInvite
        fields = [
            "id",
            "board",
            "email",
            "token",
            "expires_at",
            "revoked_at",
            "accepted_at",
            "created_at",
            "is_active",
            "is_expired",
        ]
        read_only_fields = ["board", "token", "created_at", "revoked_at", "accepted_at"]

    def get_is_active(self, obj) -> bool:
        return obj.is_active()

    def get_is_expired(self, obj) -> bool:
        return obj.is_expired()


class ChatMessageSerializer(serializers.ModelSerializer):
    user = UserLiteSerializer(read_only=True)
    attachments = serializers.SerializerMethodField()

    class Meta:
        model = ChatMessage
        fields = ["id", "board", "user", "content", "created_at", "attachments"]
        read_only_fields = ["created_at"]

    def get_attachments(self, obj):
        # Prefetch-friendly when 'attachments__attachment' is prefetched.
        if hasattr(obj, "attachments"):
            atts = [ca.attachment for ca in obj.attachments.all()]
        else:
            atts = list(Attachment.objects.filter(chatattachment__message=obj))
        return AttachmentLiteSerializer(atts, many=True, context=self.context).data


class NotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        fields = ["id", "type", "title", "body", "meta", "read_at", "created_at", "board", "card"]
        read_only_fields = ["created_at"]


class LLMSettingSerializer(serializers.ModelSerializer):
    has_api_key = serializers.SerializerMethodField()

    class Meta:
        model = LLMSetting
        fields = ["id", "scope", "user", "board", "base_url", "api_key", "has_api_key", "model", "created_at", "updated_at"]
        read_only_fields = ["user", "created_at", "updated_at"]
        extra_kwargs = {"api_key": {"write_only": True}}

    def get_has_api_key(self, obj) -> bool:
        return bool(obj.api_key)
