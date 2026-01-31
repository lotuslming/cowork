帮我设计一个python网页端程序，用于团队协作，实现以下功能：
1. 支持用户按项目构建看板，并允许看板内的用户邀请其他用户成为项目组成员；
2. 看板内的卡片支持html和markdown语法；
3. 看板内的卡片支持用户上传单个或多个文件作为卡片附件，并支持txt、word、excel、ppt、pdf等无互联网网页打开和协同编辑；
4. 看板卡片支持设置参与用户和完成时限；
5. 允许用户编辑事件类别，标记到不同卡片上；
6. 允许用户配置openai大模型接口，支持用户根据看板内容进行问答，以及多选看板内容总结为文档；
7. 每个看板卡片都支持已完成标记，便于区分待完成事项；
8. 支持对看板卡片的内容进行检索、筛选，仅显示符合条件的看板卡片；
9. 每个看板支持一个可以打开或隐藏的聊天窗口，看板内用户可以在聊天窗口聊天并共享文件，聊天内容和文件保存在服务端，用户登录后可查看历史记录。
注意看板的加载访问效率。

---

## 已确定技术选型
- 后端：Django 5 + DRF + Channels(WebSocket) + Celery(异步任务)
- 数据库/缓存：PostgreSQL + Redis
- 文档离线协同：OnlyOffice DocumentServer（Docker 本地部署，JWT 保护）
- 反向代理：Nginx（同源转发 `/onlyoffice/`、`/ws/`，并用 X-Accel-Redirect 提供 `/media/`）
- 前端：React/Vue（二选一；当前仓库提供 Vue+Vite 最小骨架，可选启动）

## 当前仓库骨架（已生成）
- `docker-compose.yml`：db/redis/backend/celery/onlyoffice/nginx（可选 `frontend`、`minio` profile）
- `backend/`：Django 项目（项目/看板/列/卡片/成员邀请/附件/聊天的最小模型与 API/WS）
- `nginx/nginx.conf`：OnlyOffice 同源反代 + WebSocket
- `minio/`：MinIO bucket CORS 配置（用于浏览器 presigned PUT 直传）
- `frontend/`：Vue+Vite demo（登录后下拉选择 board/card，演示 MinIO 直传 PUT+进度+complete，包含 CORS/403 排错提示）
- `README.md`：启动方式与已提供接口

## 下一步路线（按功能优先级）
1. 权限与成员体系：BoardMember 角色校验（owner/admin/member）、对象级权限（board/card/attachment/chat）、邀请过期/撤销（已完成：支持成员管理/邀请撤销/邀请过期）
2. 看板高性能加载：`/api/boards/<id>/snapshot/` 扩展为“列+轻量卡片”分页/增量；卡片详情与附件懒加载；WebSocket 推送卡片移动/更新（已完成基础：snapshot 返回列/卡片/成员/类别；新增 `/ws/boards/<id>/events/` 推送卡片增量事件）
3. 附件系统完善：多文件上传/分片直传；附件权限校验；版本化与审计；OnlyOffice callback 保存回写闭环（已完成基础+增强：bulk 上传、分片上传 API、MinIO/S3 presign 直传（仅 complete 后创建版本/审计，支持 abort/超时回收）、版本/审计、OnlyOffice 保存生成新版本；OnlyOffice 回写加入会话校验/版本一致性；定时清理过期分片与旧版本文件）
4. 卡片功能补齐：参与人/截止时间/完成标记/事件类别编辑与筛选；到期提醒（Celery Beat）（已完成基础：参与人/类别写入与筛选、完成标记接口、到期提醒通知 MVP）
5. 检索与筛选：Postgres 全文检索（卡片+附件抽取文本）；组合筛选（状态/负责人/类别/日期/关键字）（已完成基础：board 级 search 接口；Postgres 下优先全文检索；待做：附件文本抽取与索引）
6. LLM：用户/看板级 OpenAI 配置（加密存储）；RAG 问答；多选卡片/附件总结导出文档（异步任务）（已完成基础：LLM 配置表 + board 级 ask/summarize；待做：api_key 加密存储、RAG、导出产物落库/下载）
7. 聊天增强：消息/文件历史分页、搜索、权限、敏感内容与限流；大文件走对象存储（可选 MinIO）（已完成基础：聊天历史分页+按 q 搜索、REST 发送消息并支持附件、WS 实时广播）

## 待办补充（建议后续补齐）
- 附件抽取：pdf/doc/xls/ppt 的离线抽取（Celery 异步）→ 存储抽取文本 → 供 search/LLM 使用
- 安全：LLM api_key 加密存储；OnlyOffice callback 更严格的鉴权与审计字段
- 性能：snapshot 分页/按列分批、缓存；附件列表/卡片详情懒加载
- 运维：备份恢复策略、日志/监控、限流、测试覆盖
