# Instabox 部署

部署日期：2026-11-24（北京时间）。

2026-12-07 注册规则更新：已移除注册页、管理后台及服务端的邀请码模块。新学生注册要求去除首尾空格后恰好为8位数字 `0–9`；学号以文本保存，保留前导零。同一学号只能注册一个账号，并发请求也受数据库唯一约束保护。现有账号及密码保留，管理员等历史账号照常登录。公开注册保持开启，账号总数上限仍为50。

本次升级仅删除 `system_settings` 中废弃的 `registration_invite` 设置，数据库版本升级为 `f629b23a810e`；没有调整现有用户、聊天、馆藏或阅读数据。升级前数据库、程序、配置及旧镜像保留于服务器 `/data/home/bookpath-updates/registration-20261207_041101/`，该目录时间为 UTC。账户及业务数据在维护窗口中逐表校验一致。

此前程序更新：2026-12-07，发布代码版本 `c017b099163425a7f62bb345d1be7b966a0f0e4e`。公网前端文件已切换为 `index-D2zJfj-_.js` / `index-Hl5-x_FC.css`，数据库升级到 `eb48f70e4c53`；完整保留线上账号、会话及业务记录，补齐现有馆藏的内容取向和用途字段。当前版本可查看 [`/build-info.json`](https://8180-agrazil7kddepuxpn3avhjqu6q.instabox.tech/build-info.json)。本地修改不会自动发布到 Instabox。

本次升级前备份位于服务器 `/data/home/bookpath-updates/20261207_033228/`，包含原数据库、程序、配置、检索索引和上传文件；原后端和前端镜像另以 `before-20261207_033228` 标签保留。数据库恢复最终备份使用 `postgres-final.dump`，它在升级维护窗口内生成。前述目录时间采用 UTC。

- 实例：`fck`（`m_agrazil7kddepuxpn3avhjqu6q`），4 vCPU / 8 GiB 内存。
- 网站：<https://8180-agrazil7kddepuxpn3avhjqu6q.instabox.tech>。
- 服务器项目目录：`/data/home/Library-AI-Agent`。
- 配置：`docker-compose.instabox.yml` 与 `.env.instabox`。
- 管理员学号：`admin`；迁移后沿用原电脑上该账号的当前密码。其他账号同样保留原密码。

`.env.instabox` 已被 Git 忽略，包含此部署独立生成的数据库密码、JWT 密钥和管理员密码，以及已有生产配置中的 DeepSeek 配置。请保留该文件，不要提交或公开。

## 暂停后恢复

在 Instabox 控制台恢复实例。容器使用 `restart: unless-stopped`，Docker 随系统启动。需要手动启动或恢复端口入口时，在这台实例的终端执行：

```sh
cd /data/home/Library-AI-Agent
sh scripts/instabox/start.sh
```

实例详情显示空闲 30 分钟自动暂停，部署时单次最长运行 2 小时（随使用增长，最高 8 小时）。网站受平台运行限制，不能作为全天在线服务。保留实例及其磁盘；删除实例会丢失该实例内的数据。

## 更新与检查

更新服务器上的源代码后执行：

```sh
cd /data/home/Library-AI-Agent
docker compose -f docker-compose.instabox.yml up -d --build --wait
docker compose -f docker-compose.instabox.yml ps
curl -fsS http://127.0.0.1:8180/health
```

前端使用相对路径 `/api/v1` 连接后端，由 Nginx 统一转发。仅网站入口绑定本机 `8180` 端口，并通过 Instabox 提供 HTTPS 地址；PostgreSQL 和后端没有对外发布端口。

## 数据与账号

已导入仓库中的 `可借_2021 至今_去重_已标注领域难度.xlsx`：6,621 条馆藏记录，聚合为 6,604 本图书；随后执行规则标签和全部图书的索引构建。

2026-12-16 起，A 的应用连接 [Supabase 项目 bookpath](https://supabase.com/dashboard/project/aqhyrshehjaioypfpnrb)，通过美国西部区域的会话连接池访问私有架构 `bookpath`。应用使用专用角色 `bookpath_app` 和原有账号体系。部署时保留服务器上的 `.env.instabox`、JWT 密钥和 `.supabase-certs/prod-ca-2021.crt`，使用 `sslmode=verify-full` 校验证书。重新部署时请勿用旧环境文件覆盖服务器配置。

切换时已核对全部 28 张表的行数与内容摘要，包括 9 个账号、35 个会话和 162 条消息。A 的 `/data/home/bookpath-supabase-20261216_035554-Uq2Y/` 保存切换前的数据库快照、校验记录、上传文件、向量索引与原配置。本机 `data/migrations/bookpath-supabase-20261216_035554-Uq2Y/` 保存已校验的备份和仅当前 Windows 用户可解密的数据库凭据。原卷 `bookpath-instabox_postgres_data` 保留切换时的数据。回退前需先停写并从 Supabase 同步切换后的新增和修改记录。

### 文件和向量的共享读写

2026-12-16，A 在原有 22 门课程版本上切换了后端。头像和馆藏导入表使用 Supabase 私有桶 `bookpath-uploads`。头像 URL 保持不变，后台处理导入表前校验 SHA-256。支持图书封面的本地新版本还会使用桶内的 `covers/` 目录。馆藏建索引和查询使用 `bookpath_search.collections` 和 `bookpath_search.embeddings`，沿用 384 维向量和原有 L2 评分。两版共 13,208 条，其中已发布版 6,604 条。当前索引使用原有 `hash-fallback`，更换嵌入模型时需单独重建对应索引。

- 在 `.env.instabox` 中设置 `VECTOR_BACKEND=pgvector` 和 `SUPABASE_STORAGE_URL`（项目 HTTPS 根地址）。仅后端读取的 `.env.instabox.storage` 保存 `SUPABASE_STORAGE_KEY`，文件权限为 600。自定义桶名可配置 `SUPABASE_STORAGE_BUCKET`。不要把密钥嵌入前端、镜像或 Git。
- 私有桶和两个共享架构已在现有 Supabase 项目中建好。所有应用实例必须使用同一项目、相同 JWT 密钥、同一索引前缀和模型，且运行相同版本。使用新实例时先核对数据库版本，不要直接运行含额外迁移的本地开发版。
- `/health` 汇总数据库、已发布索引和私有桶状态。桶检查成功后缓存 60 秒。健康检查不会写入测试对象。正式接入流量前还需单独核验跨实例写入、读取和登录。
- 切换时 28 张业务表和 2 张检索表的行数及内容摘要均一致。3 个原始文件与云端副本校验一致。已使用同一台主机的两个独立容器验证文件和向量的跨容器读写并清理测试数据。
- A 的原程序、配置、文件与索引备份位于 `/data/home/bookpath-updates/shared-20261216_041729-l2Fa/`，原后端镜像为 `bookpath-instabox-backend:before-shared-20261216`。保留原始卷。切换后新增对象和索引只写入云端，回退本地读写前须停写、同步差异并校验。

2026-11-24 已将原电脑的家庭部署完整迁入此实例，包含账号、密码哈希、聊天、推荐、收藏、阅读路径、学习画像、系统设置、检索索引和上传文件。原电脑上的服务保留，并在快照完成后恢复运行。此后两边各自写入，不会自动同步。

现有账号使用原部署的当前密码；`.env.instabox` 中的 `BOOTSTRAP_ADMIN_PASSWORD` 仅用于空数据库初始化，不能代表迁移后的现有账号密码。已启用请求限流。2026-12-07 已开放公开注册，无需邀请码；账户总数上限维持 50，管理员可登录后管理用户。详情见 [数据迁移记录](./INSTABOX_MIGRATION.md)。

## 部署验收

- 三个容器均为 healthy。数据库迁移版本以线上后端的 Alembic 记录为准。
- 公网 HTTPS 登录页、前端静态资源和页面直接访问正常。
- 健康检查、管理员登录、当前用户、后台概览及 AI 配置接口均返回 HTTP 200。
- HTTPS 来源的跨域预检通过。
- 完整对话推荐返回 3 本真实在馆可借的 Python 机器学习图书，包含推荐理由和索书号，流式响应正常结束。验收会话随后删除。

## 平台说明

2026-12-16 已启用 [Cloudflare 入口](https://bookpath.bookpath-ai-a6ed6e1c.workers.dev)，按北京时间每天 08:00 至 24:00 接受请求，当前仅连接原实例 A。原 Instabox 直连地址独立于入口的时间限制。旧 Worker 的定时请求已停用。参见 [入口配置和切换条件](../../ops/cloudflare-keepalive/README.md)。

- [SSH 连接](https://instabox.sh/docs/ssh)
- [HTTPS 端口发布](https://instabox.sh/docs/ports)
- 本次授权创建的 SSH 凭据名称为 `Codex deployment 2026-11-24`，有效期 24 小时。到期只影响后续 SSH 连接，不影响已部署的应用。
