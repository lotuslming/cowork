from django.urls import re_path

from core.consumers import BoardChatConsumer, BoardEventsConsumer

websocket_urlpatterns = [
    re_path(r"^ws/boards/(?P<board_id>\d+)/chat/$", BoardChatConsumer.as_asgi()),
    re_path(r"^ws/boards/(?P<board_id>\d+)/events/$", BoardEventsConsumer.as_asgi()),
]
