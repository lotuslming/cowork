from django.urls import include, path
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from .views import (
    AttachmentViewSet,
    BoardViewSet,
    CardViewSet,
    CategoryViewSet,
    ColumnViewSet,
    NotificationViewSet,
    LLMSettingViewSet,
    ProjectViewSet,
    health,
    onlyoffice_callback,
    uploads_abort,
    uploads_chunk,
    uploads_complete,
    uploads_init,
    uploads_presign_complete,
    uploads_presign_init,
    uploads_presign_abort,
)

router = DefaultRouter()
router.register(r"projects", ProjectViewSet, basename="project")
router.register(r"boards", BoardViewSet, basename="board")
router.register(r"columns", ColumnViewSet, basename="column")
router.register(r"categories", CategoryViewSet, basename="category")
router.register(r"cards", CardViewSet, basename="card")
router.register(r"attachments", AttachmentViewSet, basename="attachment")
router.register(r"notifications", NotificationViewSet, basename="notification")
router.register(r"llm_settings", LLMSettingViewSet, basename="llmsetting")

urlpatterns = [
    path("health/", health),
    path("auth/token/", TokenObtainPairView.as_view(), name="token_obtain_pair"),
    path("auth/token/refresh/", TokenRefreshView.as_view(), name="token_refresh"),
    path("uploads/init/", uploads_init),
    path("uploads/<uuid:session_id>/chunk/", uploads_chunk),
    path("uploads/<uuid:session_id>/complete/", uploads_complete),
    path("uploads/<uuid:session_id>/", uploads_abort),
    path("uploads/presign/init/", uploads_presign_init),
    path("uploads/presign/<int:attachment_id>/complete/", uploads_presign_complete),
    path("uploads/presign/<int:attachment_id>/", uploads_presign_abort),
    path("onlyoffice/callback/<int:attachment_id>/", onlyoffice_callback),
    path("", include(router.urls)),
]
