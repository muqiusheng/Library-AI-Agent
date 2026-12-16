# BookPath 访问入口

[统一网址](https://bookpath.bookpath-ai-a6ed6e1c.workers.dev) 每天北京时间 08:00 至次日 00:00 接受新请求。其他时段返回 HTTP 503 和距离下次开放的秒数，已建立的流式连接可以继续。原 Instabox 直连地址独立于该时间限制。浏览器按域名保存登录凭证，首次使用新网址需要重新登录。

当前生产配置仅有 A。原 `bookpath-instabox-keepalive` 定时任务已停用。Worker 在收到访问时检查 `/health` 的 HTTP 状态以及应用、数据库、向量检索的状态。后端总状态还包含私有文件桶的可用性。所有可用来源均失败时返回 503。

## 备用服务器

只有在平台允许双实例、两台应用运行相同版本且完成共享数据验收后，才能在 `wrangler.jsonc` 的 `vars` 中增加 `BACKUP_ORIGIN`。两个来源都应使用可信的 HTTPS 根地址，应用会收到用户的认证请求。

上线前备份 A 的数据库和文件，核对两台连接的 PostgreSQL、私有桶、向量检索服务和 JWT 密钥。用测试账号验证跨实例登录、读取和保存，确认 A 离线时 B 仍能访问这些数据。仅凭 `/health` 无法证明两台实例访问同一份数据。参见[共享读写配置](../../docs/deployment/INSTABOX.md#文件和向量的共享读写)。

配置备用后，每次请求优先选择健康的 A。A 未通过检查时才检查 B。已发出的 GET 和 HEAD 请求遇到网络故障或 502、503、504 时可再尝试备用站。写请求一旦发出就不会自动重放。已开始传输的响应无法跨站续传。

## 发布

在本目录完成 Cloudflare 登录后运行以下命令。使用 `npm run deploy` 只发布入口。

```sh
npm ci
npm test
npm run check
npm run deploy
```

[Instabox 服务条款](https://instabox.sh/terms) 限制使用多个账号获取额外免费资源和定时保活。
