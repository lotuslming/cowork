from __future__ import annotations

import json

from asgiref.sync import sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer

from .models import BoardMember, ChatMessage


class BoardChatConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        self.board_id = self.scope["url_route"]["kwargs"]["board_id"]
        self.group_name = f"board_chat_{self.board_id}"

        user = self.scope.get("user")
        if not user or user.is_anonymous:
            await self.close(code=4401)
            return

        is_member = await sync_to_async(BoardMember.objects.filter(board_id=self.board_id, user=user).exists)()
        if not is_member:
            await self.close(code=4403)
            return

        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()

    async def disconnect(self, close_code):
        await self.channel_layer.group_discard(self.group_name, self.channel_name)

    async def receive(self, text_data=None, bytes_data=None):
        if not text_data:
            return
        msg = json.loads(text_data)
        content = (msg.get("content") or "").strip()
        if not content:
            return
        if len(content) > 5000:
            content = content[:5000]

        user = self.scope["user"]
        saved = await sync_to_async(ChatMessage.objects.create)(
            board_id=self.board_id,
            user=user,
            content=content,
        )

        payload = {
            "id": saved.id,
            "board_id": int(self.board_id),
            "user": {"id": user.id, "name": user.get_username()},
            "content": saved.content,
            "created_at": saved.created_at.isoformat(),
        }
        await self.channel_layer.group_send(
            self.group_name,
            {
                "type": "chat.message",
                "payload": payload,
            },
        )

    async def chat_message(self, event):
        await self.send(text_data=json.dumps(event["payload"]))


class BoardEventsConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        self.board_id = self.scope["url_route"]["kwargs"]["board_id"]
        self.group_name = f"board_events_{self.board_id}"

        user = self.scope.get("user")
        if not user or user.is_anonymous:
            await self.close(code=4401)
            return

        is_member = await sync_to_async(BoardMember.objects.filter(board_id=self.board_id, user=user).exists)()
        if not is_member:
            await self.close(code=4403)
            return

        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()

    async def disconnect(self, close_code):
        await self.channel_layer.group_discard(self.group_name, self.channel_name)

    async def receive(self, text_data=None, bytes_data=None):
        # Server-push only.
        return

    async def board_event(self, event):
        await self.send(text_data=json.dumps(event["payload"]))
