from django.contrib import admin

from .models import (
    Attachment,
    AttachmentAudit,
    AttachmentVersion,
    Board,
    BoardInvite,
    BoardMember,
    Card,
    Category,
    Column,
    Notification,
    Project,
    LLMSetting,
    OnlyOfficeSession,
)


admin.site.register(Project)
admin.site.register(Board)
admin.site.register(BoardMember)
admin.site.register(BoardInvite)
admin.site.register(Column)
admin.site.register(Category)
admin.site.register(Card)
admin.site.register(Attachment)
admin.site.register(AttachmentVersion)
admin.site.register(AttachmentAudit)
admin.site.register(Notification)
admin.site.register(LLMSetting)
admin.site.register(OnlyOfficeSession)
