from __future__ import annotations

from urllib.parse import parse_qs

from channels.auth import AuthMiddlewareStack
from channels.db import database_sync_to_async
from channels.middleware import BaseMiddleware
from django.contrib.auth.models import AnonymousUser
from rest_framework_simplejwt.authentication import JWTAuthentication


@database_sync_to_async
def _get_user_for_token(raw_token: str):
    auth = JWTAuthentication()
    validated = auth.get_validated_token(raw_token)
    return auth.get_user(validated)


class JwtAuthMiddleware(BaseMiddleware):
    """
    SimpleJWT auth for WebSocket.

    Usage: ws://host/ws/.../?token=<access_token>
    """

    async def __call__(self, scope, receive, send):
        scope = dict(scope)
        scope["user"] = scope.get("user", AnonymousUser())

        try:
            qs = parse_qs((scope.get("query_string") or b"").decode("utf-8"))
            token = (qs.get("token") or [None])[0]
            if token:
                scope["user"] = await _get_user_for_token(token)
        except Exception:
            # Keep AnonymousUser on any auth failure.
            scope["user"] = AnonymousUser()

        return await super().__call__(scope, receive, send)


def JwtAuthMiddlewareStack(inner):
    return JwtAuthMiddleware(AuthMiddlewareStack(inner))

