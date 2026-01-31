from __future__ import annotations

from typing import Optional

from rest_framework.permissions import BasePermission

from .models import BoardMember


class IsBoardMember(BasePermission):
    def has_object_permission(self, request, view, obj) -> bool:
        # obj can be Board or something with .board
        board = getattr(obj, "board", obj)
        return BoardMember.objects.filter(board=board, user=request.user).exists()


def get_board_role(*, user, board_id: int) -> Optional[str]:
    return (
        BoardMember.objects.filter(board_id=board_id, user=user)
        .values_list("role", flat=True)
        .first()
    )


def is_board_member(*, user, board_id: int) -> bool:
    return BoardMember.objects.filter(board_id=board_id, user=user).exists()
