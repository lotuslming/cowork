本仓库是一个“团队协作看板”项目：Django(DRF + Channels + Celery) + Docker Compose + OnlyOffice DocumentServer（离线自建）+（可选）MinIO 直传。

## 启动（本地/内网）
1) 复制环境变量：
```bash
cp .env.example .env
```

2) 启动服务：
```bash
docker compose up --build
```

3) 访问：
- 后端健康检查：`http://localhost/api/health/`
- Django Admin：`http://localhost/admin/`
- OnlyOffice（反代）：`http://localhost/onlyoffice/`

4) 创建管理员（首次）：
```bash
docker compose exec backend python manage.py createsuperuser
```

## 启动前端（可选，Vue + Vite）
本仓库提供一个 Vue+Vite 前端 demo（含 MinIO 直传示例），默认不随 compose 启动（用 profile 控制）。

```bash
docker compose --profile frontend up --build
```

然后访问 `http://localhost:5173/`。

如果要体验“大文件直传”，建议同时启动 MinIO：
```bash
docker compose --profile minio --profile frontend up --build
```

## 关键说明
- OnlyOffice 采用 JWT；`.env` 里的 `ONLYOFFICE_JWT_SECRET` 需与 `docker-compose.yml` 保持一致。
- OnlyOffice 回写保存会生成附件“新版本”（不会覆盖旧版本），并做了会话与版本一致性校验。
- WebSocket 使用 SimpleJWT，通过 querystring 传 `token`。
- 看板加载：`snapshot` 返回轻量卡片 + members/categories；卡片变更通过 events WS 增量推送。

## 已提供的关键接口（当前实现）
- JWT 登录：`POST /api/auth/token/`（simplejwt）
- 看板快照：`GET /api/boards/<id>/snapshot/`
- 看板检索：`GET /api/boards/<id>/search/?q=...`（Postgres 下优先全文检索，否则 icontains）
- 聊天历史：`GET /api/boards/<id>/chat/`
- 聊天 WS：`/ws/boards/<id>/chat/`
- 发送聊天（支持附件）：`POST /api/boards/<id>/chat/send/`（multipart: `content`, `files[]`）
- 看板事件 WS（卡片增量更新）：`/ws/boards/<id>/events/`
- 附件下载：`GET /api/attachments/<id>/download/`（local: Nginx X-Accel-Redirect；MinIO: 302 到 presigned GET）
- OnlyOffice 配置：`GET /api/attachments/<id>/onlyoffice_config/`
- 附件版本列表：`GET /api/attachments/<id>/versions/`
- 多文件上传：`POST /api/attachments/bulk/`
- 分片上传（最小可用）：`POST /api/uploads/init/` → `POST /api/uploads/<session_id>/chunk/` → `POST /api/uploads/<session_id>/complete/`
- MinIO/S3 直传（大文件）：`POST /api/uploads/presign/init/` → 客户端 PUT 到 `upload_url` → `POST /api/uploads/presign/<attachment_id>/complete/`（仅 complete 后创建 AttachmentVersion/Audit）
- 直传取消：`DELETE /api/uploads/presign/<attachment_id>/`

## 通知（到期提醒 MVP）
- 列表：`GET /api/notifications/`
- 标记已读：`POST /api/notifications/<id>/mark_read/`
- 后台任务：Celery Beat 每 5 分钟执行一次 `core.tasks.notify_due_cards`（默认提醒未来 30 分钟到期且未完成的卡片）

## LLM（OpenAI 兼容，MVP）
- 配置（用户维度）：`POST/PATCH/GET /api/llm_settings/`（`api_key` 写入专用，不会在读取时返回）
- 看板问答：`POST /api/boards/<id>/llm/ask/`（body: `question`, `card_ids`）
- 多选总结：`POST /api/boards/<id>/llm/summarize/`（body: `card_ids`, 可选 `instruction`）

## 权限与成员/邀请（已实现）
- 角色：`owner / admin / member`
- 邀请创建（owner/admin）：`POST /api/boards/<id>/invite/`（默认 7 天过期，可用 `BOARD_INVITE_TTL_DAYS` 配置）
- 邀请列表（owner/admin）：`GET /api/boards/<id>/invites/`
- 邀请撤销（owner/admin）：`POST /api/boards/<id>/invites/<invite_id>/revoke/`
- 接受邀请（登录后）：`POST /api/boards/accept_invite/`
- 成员列表：`GET /api/boards/<id>/members/`
- 移除成员（owner/admin）：`DELETE /api/boards/<id>/members/<user_id>/`
- 设置成员角色（仅 owner）：`POST /api/boards/<id>/members/<user_id>/role/`（body: `{"role":"admin"|"member"}`）

## 事件类别（Category）
- 列表：`GET /api/categories/?board=<board_id>`（建议前端用 snapshot 返回的 categories）
- 创建/修改/删除：`POST/PATCH/DELETE /api/categories/<id>/`（owner/admin）

## WebSocket 鉴权（JWT）
WebSocket 使用 SimpleJWT access token，通过 querystring 传入：
- 示例：`ws://localhost/ws/boards/<id>/events/?token=<access_token>`

## MinIO（可选，用于大文件直传）
启动 MinIO：
```bash
docker compose --profile minio up --build
```

需要在 `.env` 设置（示例见 `.env.example`）：
- `STORAGE_BACKEND=minio`
- `S3_ENDPOINT_URL=http://minio:9000`
- `S3_PUBLIC_ENDPOINT_URL=http://localhost:9000`（用于给浏览器生成 presigned URL；生产环境建议指向你对外的 MinIO/Nginx 域名）
- `S3_BUCKET=cowork`
- `S3_ACCESS_KEY=...`
- `S3_SECRET_KEY=...`

说明：
- 直传模式下，客户端用 presigned PUT 直接把文件上传到 MinIO，后端只负责签名与落库，避免大文件经过 Django。
- `GET /api/attachments/<id>/download/` 在 MinIO 模式下会返回一个短时有效的 presigned GET 重定向。

同源反代（可选）：
- Nginx 额外提供 `/minio/`（API）和 `/minio-console/`（控制台）反代路径，便于同源访问。
- 但 presigned URL 的签名通常要求 “URL 的 host/port/path 与 MinIO 实际接收的一致”，因此生产环境仍建议 `S3_PUBLIC_ENDPOINT_URL` 指向你的 MinIO 对外域名/端口（允许独立域名/端口）。

## 大文件直传（生产形态要点）
- 直传 init 不会立刻创建 `AttachmentVersion`；只有 `complete` 成功后才会创建版本与审计。
- 未完成的直传会话有超时（默认 2 小时），`core.tasks.cleanup_files` 会清理过期对象与 Attachment 记录。

## MinIO CORS（用于浏览器直传 PUT）
本仓库默认在 `minio_init` 容器里对 bucket 应用 `minio/cors.json`（允许 `http://localhost:5173` 的 PUT/GET/HEAD）。

如果你的前端域名/端口不同（或生产环境），请修改 `minio/cors.json` 里的 `AllowedOrigins`，然后重启：
```bash
docker compose --profile minio up --build
```

## 前端 demo（直传）
前端 demo 支持：
- 登录后下拉选择 board / card
- presign init → PUT（带进度）→ complete
- UI 内包含 CORS/403 常见排错提示

## 从 0 到可用：最短操作流程
下面以“管理员账号 + Admin 页面建数据 + 前端直传 demo”为例，快速把核心链路跑通。

1) 启动（建议包含 MinIO + 前端）：
```bash
cp .env.example .env
docker compose --profile minio --profile frontend up --build
docker compose exec backend python manage.py createsuperuser
```

2) 登录后台管理：
- 打开 `http://localhost/admin/`，用 superuser 登录。

3) 创建项目/看板/列：
- Project：创建一个 Project（`created_by` 选当前用户）
- Board：创建一个 Board（选择上一步 Project；`created_by` 选当前用户）
  - 创建后需要确保你是该看板成员（一般会在 API 创建时自动加入；若你在 Admin 手工建 Board，请到 BoardMember 里把自己加入并设为 `owner`）
- Column：为该 Board 创建 2~3 个 Column（position 0/1/2）

4) 创建卡片（用于后续附件/直传/OnlyOffice）：
- Card：选择某个 Column，填写 title/content_markdown/due_at（可选），保存。

5) 普通上传（local 存储或 MinIO 存储都可用）：
- 方式 A：走 API（multipart）上传附件到卡片：
  - `POST /api/attachments/`（字段：`owner_type=card`, `owner_id=<card_id>`, `file=<上传文件>`）
- 方式 B：多文件上传：
  - `POST /api/attachments/bulk/`（字段：`owner_type=card`, `owner_id=<card_id>`, `files[]`）

6) OnlyOffice 编辑（docx/xlsx/pptx 等）：
- 先上传一个可编辑的 Office 文件作为卡片附件（如 `.docx`）
- 调用 `GET /api/attachments/<attachment_id>/onlyoffice_config/` 获取：
  - `docs_api_url`（OnlyOffice 前端 SDK）
  - `config` + `token`
- 前端页面用 OnlyOffice SDK 初始化 `DocsAPI.DocEditor` 即可打开编辑器
  - 保存后 OnlyOffice 会回调 `/api/onlyoffice/callback/<attachment_id>/`，后端会生成附件新版本（可用 `GET /api/attachments/<id>/versions/` 查看）

7) 大文件直传 demo（MinIO presigned PUT）：
- 打开 `http://localhost:5173/`
- 用同一账号登录（JWT）
- 下拉选择 board / card，选择文件
- 按顺序点击：
  1. Init（调用 `POST /api/uploads/presign/init/`）
  2. PUT to MinIO（浏览器直接 PUT 到 presigned URL，带进度）
  3. Complete（调用 `POST /api/uploads/presign/<attachment_id>/complete/`，complete 后才会创建版本/审计）

提示：
- 若 PUT 报 CORS/403，前端 demo 页面内有排错提示；同时检查 `minio/cors.json` 与 `.env` 的 `S3_PUBLIC_ENDPOINT_URL` 是否与浏览器实际访问的 MinIO 域名/端口一致。

## 下一步（建议实现顺序）
1) 附件文本抽取（pdf/doc/xls/ppt）+ 建索引（为检索/LLM RAG 做准备）
2) LLM：api_key 加密存储、RAG（pgvector/全文混合检索）、总结导出（异步任务产物落库/下载）
3) 权限细化：更严格的对象级权限（尤其是附件/OnlyOffice 回写与聊天附件关联）、审计字段完善
4) 性能：看板快照分页/按列分批、缓存、热点看板增量同步策略
5) 测试与运维：单元测试/集成测试、备份恢复、限流与日志监控
