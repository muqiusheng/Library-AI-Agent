# 借阅模块与学校系统接入

## 到期提醒与一次续借

- 尚未归还的图书在距离应还日 0～7 天（含首尾）时进入到期提醒；已逾期图书单独展示逾期天数。
- 学生进入系统时检查借阅记录，有待处理图书则弹出“逾期提醒”。弹窗按北京时间、学生账号和当前浏览器每天展示一次，刷新或切换页面不重复弹出；借阅页面持续展示提醒。
- 当前借阅、即将到期和提醒弹窗均提供“续借 30 天”。每条借阅记录可随时续借一次，不同图书独立计次，归还后重新借阅重新计次。
- 未逾期（含应还当天）从原应还日延长 30 个自然日；已逾期从办理续借当天延长 30 个自然日。
- 学生通过 `POST /api/v1/borrowing/{loan_id}/renew` 办理，无须提交日期或用户编号。后端校验登录身份、记录归属、归还状态和续借次数，并通过条件更新保证重复或并发请求不会再次延期。管理员登记续借遵循相同的次数和日期规则。
- 本地续借只修改本地记录，不代表学校系统操作成功；学校数据须由后续学校适配器办理。
- 当前不增加逾期罚金、停借或其他处罚。知识库借阅规则同步采用此口径。

## 当前基础版本

无需学校接口即可使用本地借阅记录：

- 学生在推荐图书、热门想读或我的想读中打开**馆藏详情**，在可借副本旁点击**借书**，后端立即为当前登录学生创建本地记录；成功后可点击“查看当前借阅”。
- 学生端借阅使用当前馆藏的副本编号，书名、作者、馆藏地、借阅日期和应还日期由后端确定。默认本地借期 30 天，可通过 `LOCAL_BORROWING_DAYS` 配置（1–365 天），不代表学校的实际借阅规则。
- 管理后台 → **借阅管理**：按学号或姓名查找已注册且启用的读者，登记实体书借阅，登记归还或续借。
- 支持登记学校读者编号。编号唯一，登记后状态为“待学校身份验证”；不能仅凭一个学号取得学校借阅数据。
- 学生个人中心保留三个独立入口：`/personal-center/current-loans`、`/personal-center/due-soon`、`/personal-center/borrowing-history`。
- 学生只查询自己的记录，支持关键词、历史借阅日期筛选和分页；逾期在当前借阅中显示，即将到期包含今日至未来 7 天，不含逾期。
- 管理端支持关键词、借阅状态筛选和服务端分页，以及按借出日期统计借出次数、去重借阅人数、已归还数。
- 当前在借和当前逾期为全部本地记录的即时统计，不随借出日期区间变化；续借不增加借出次数。

**本地登记不会操作学校借还机、修改学校库存或完成真实续借。** 界面明确标记“本地记录 · 学校系统未接入”。数据库初始为空，不自动填充演示记录；借还记录不会自动标记为已读或学习成就。

## 启用

在项目根目录使用现有 Python 环境执行：

```powershell
.\.venv\Scripts\python.exe -m alembic upgrade head
```

然后重启后端并按现有流程重新构建/启动前端。新增迁移 `d91e42ac7300` 建立：

- `library_reader_bindings`：项目用户与学校读者编号的对应关系，以及未来验证器设置的 `verified_at`。
- `library_loans`：借阅记录，包括 `source`、`source_record_id`、副本标识 `barcode`、借出/应还/实际归还日期、续借次数和登记管理员。学生自行登记时 `recorded_by` 为空，借阅归属仍由 `user_id` 保存。

当前导入目录没有标准化的实体书条码字段。学生借阅使用 `local-holding:{holding_id}` 作为本地副本标识，界面标明“本地副本编号”；这不是学校的物理条码，也不会改写导入馆藏中的学校库存状态。更换馆藏版本时副本 ID 可能变化，学校对接应使用校方提供的稳定条码映射和对账。

本次学生自助借阅复用上述表，无需额外迁移；尚未启用基础模块的环境仍需执行迁移。

同一条码只能有一条未归还的本地记录。归还后再次借阅生成新记录。重复提交同一天的归还或同一应还日期的续借不会重复计数。应还日期不能早于借出日期，实际借出/归还日期不能晚于图书馆当地今天（Asia/Shanghai）。

## API

接口均使用现有 `ApiResponse` 包装，以下路径带 `/api/v1` 前缀。

| 方法与路径 | 权限 | 用途 |
|---|---|---|
| `GET /borrowing` | 登录用户 | 当前登录用户的借阅总览，不接受目标用户身份参数 |
| `POST /borrowing` | 学生 | 仅接收 `holding_id`，办理当前登录学生的借阅；返回记录、`data_source` 和成功说明 |
| `GET /admin/borrowing/readers?query=...` | 管理员 | 查找读者，最多返回 20 位 |
| `PUT /admin/borrowing/readers/{user_id}/binding` | 管理员 | 登记 `reader_id`，不会将新编号标记为已验证 |
| `GET /admin/borrowing/loans` | 管理员 | `query`、`state=all/current/overdue/returned`、`page`、`page_size` |
| `POST /admin/borrowing/loans` | 管理员 | `user_id`、`title`、`barcode`、`borrowed_on`、`due_on`，可附作者和馆藏地 |
| `POST /admin/borrowing/loans/{id}/return` | 管理员 | 登记 `returned_on` |
| `POST /borrowing/{id}/renew` | 学生 | 为自己的未归还本地记录续借一次，后端计算新的应还日期 |
| `POST /admin/borrowing/loans/{id}/renew` | 管理员 | 登记续借一次，`due_on` 须符合延长 30 天的规则 |
| `GET /admin/borrowing/stats` | 管理员 | 可选 `from_date`、`to_date`，按借出日期包含两端 |

`BorrowingOverview` 保留原字段并增加：

- `data_source`：`local`、`school` 或 `none`。
- `binding`：读者编号与 `pending_verification` / `verified` 状态，未登记时为 `null`。
- 每条记录的 `source`：当前默认适配器只读取 `local`。
- 每条记录可包含 `holding_id`，用于图书详情识别已在借的副本；本地记录根据本地副本标识还原，未来学校适配器应映射为本项目的副本 ID。

学生提交时不允许自带 `user_id`、书名、借期或应还日期。后端检查启用账号、当前已发布馆藏和副本流通状态；同一学生重复提交同一在借副本返回原记录，其他学生借用已占用的副本返回冲突。归还后可产生新的借阅记录。

本地模式返回 `connection_status: "not_connected"`、`data_source: "local"`、`synced_at: null`。本地有数据不代表连接了学校系统。查询失败通过 `AppError` 返回失败，不能转成空记录。

## 以后接入学校真实数据的位置

`app/integrations/library/borrowing.py` 是切换点：

```python
class BorrowingPort(Protocol):
    def get_for_user(self, user_id: UUID) -> BorrowingOverview: ...
    def borrow(self, user_id: UUID, holding_id: UUID) -> BorrowResult: ...
```

当前 `get_borrowing_adapter(session)` 返回 `LocalBorrowingAdapter`，查询和办理借阅都经由该契约。拿到学校接口后，新增供应商适配器并替换这个工厂的返回值；无需更换学生端请求地址或重写三个借阅页面。`UnconnectedBorrowingAdapter` 的借阅命令返回 503，不会生成成功记录。

学校适配器应完成：

1. 从认证用户查找绑定，通过学校认证或学校认可的校验方式验证读者身份。只有真实验证成功才设置 `verified_at`；管理员登记编号不等于学校验证。
2. 后端使用服务器凭据访问该读者的数据，映射为 `BorrowingRecord`。不要将学校密钥交给前端，不要信任前端传入的任意读者编号。
3. 使用 `data_source="school"`，仅在真实查询成功后返回 `connection_status="connected"`；`synced_at` 为实际成功查询或同步时间。保留借出、应还、实际归还日期，不用推测日期补齐历史。
4. 若缓存学校记录，使用明确的供应商名称作为 `source`，原始借阅编号作为 `source_record_id`。数据库已提供二者的唯一约束，可用于幂等更新；ISBN 不能替代实体书条码或借阅记录编号。
5. 只根据上游明确归还信息更新 `returned_on`，不能因某记录从当前列表消失就自动判定已归还。上游只提供当前借阅时，应说明历史覆盖范围。
6. 学校接口失败时返回项目 `AppError`，不能将失败或未接入解释为无借阅。真实续借、定时同步和通知发送应在取得学校规则后另行实现。
7. 在 `borrow()` 中完成已验证读者身份、本地副本到学校条码的映射，再调用学校办理借阅接口；只有校方明确成功后才返回 `BorrowResult(data_source="school", record=..., message=...)`。失败不得回退为本地成功。若校方只提供查询接口，借阅命令应返回明确的不可用错误，继续通过线下机器办理。

本地记录与学校数据使用不同来源。当前管理端只管理、统计本地记录，不能通过本地归还/续借接口改写学校记录；正式接入时再确定迁移、对账和统计来源，避免将同一次借阅重复计算。

## 验证

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_borrowing_api.py tests/test_borrowing_foundation.py tests/test_borrowing_self_service.py -q
cd frontend
npm test
npm run build
```

基础模块测试使用独立 SQLite 内存数据库，不依赖学校接口或运行中的 PostgreSQL。生产数据库为现有 PostgreSQL，新增迁移需在其可用后实际执行。
