# 个人中心借阅服务

个人中心的“当前借阅”“即将到期”“借阅历史”是侧栏中的三个独立入口，分别位于 `/personal-center/current-loans`、`/personal-center/due-soon` 和 `/personal-center/borrowing-history`，不再使用“我的借阅”汇总页或页内分类标签。三个页面共用 `GET /api/v1/borrowing`，需要登录，从同一个响应中筛选各自的记录。旧的 `/personal-center/borrowing?tab=...` 地址会跳转到对应的新页面。

当前本地图书目录不包含学校读者的流通记录，因此默认的 `UnconnectedBorrowingAdapter` 返回 `connection_status: "not_connected"`。页面显示“尚未接入学校借阅系统”，不会将未接入误报为无借阅记录，也不会使用演示借阅数据。

## 接入学校系统

在 `app/integrations/library/borrowing.py` 中实现 `BorrowingPort.get_for_user(user_id)`，并通过 `get_borrowing_adapter` 返回实际适配器。`user_id` 来自已认证用户，适配器需将其映射到学校读者身份，只返回该读者的记录。

返回 `BorrowingOverview`：

- `connection_status`：已完成查询时为 `connected`。
- `as_of`：计算剩余天数所用的图书馆当地日期。
- `due_soon_days`：到期提醒窗口，默认 7 天。这是展示筛选窗口，不是借阅期限。
- `synced_at`：实际数据同步时间，未同步时留空。
- `records`：当前和已归还的借阅记录。保留原始借阅、应还和实际归还日期；`returned_on` 为空表示尚未归还。

已连接且 `records` 为空才表示没有借阅记录。连接或查询失败应抛出项目的 `AppError`，页面会显示获取失败并提供重试，不要把失败转换为空列表。

即将到期包含今日至提醒窗口最后一天，不含逾期记录。逾期图书保留在当前借阅中并置前显示。借阅历史按归还日期倒序，可搜索书名、作者、条码号，并按借阅日期筛选。

本次仅增加借阅查询，不提供模拟续借、借还写操作，也不将借阅或归还记录自动标记为“已读”或学习成就。真实续借需另行接入学校接口与规则。
