# 借阅模块与学校系统接入

## 当前基础版本

无需学校接口即可使用本地借阅记录：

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
- `library_loans`：借阅记录，包括 `source`、`source_record_id`、实体书 `barcode`、借出/应还/实际归还日期、续借次数和登记管理员。

同一条码只能有一条未归还的本地记录。归还后再次借阅生成新记录。重复提交同一天的归还或同一应还日期的续借不会重复计数。应还日期不能早于借出日期，实际借出/归还日期不能晚于图书馆当地今天（Asia/Shanghai）。

## API

接口均使用现有 `ApiResponse` 包装，以下路径带 `/api/v1` 前缀。

| 方法与路径 | 权限 | 用途 |
|---|---|---|
| `GET /borrowing` | 登录用户 | 当前登录用户的借阅总览，不接受目标用户身份参数 |
| `GET /admin/borrowing/readers?query=...` | 管理员 | 查找读者，最多返回 20 位 |
| `PUT /admin/borrowing/readers/{user_id}/binding` | 管理员 | 登记 `reader_id`，不会将新编号标记为已验证 |
| `GET /admin/borrowing/loans` | 管理员 | `query`、`state=all/current/overdue/returned`、`page`、`page_size` |
| `POST /admin/borrowing/loans` | 管理员 | `user_id`、`title`、`barcode`、`borrowed_on`、`due_on`，可附作者和馆藏地 |
| `POST /admin/borrowing/loans/{id}/return` | 管理员 | 登记 `returned_on` |
| `POST /admin/borrowing/loans/{id}/renew` | 管理员 | 登记新的 `due_on`，累加续借次数 |
| `GET /admin/borrowing/stats` | 管理员 | 可选 `from_date`、`to_date`，按借出日期包含两端 |

`BorrowingOverview` 保留原字段并增加：

- `data_source`：`local`、`school` 或 `none`。
- `binding`：读者编号与 `pending_verification` / `verified` 状态，未登记时为 `null`。
- 每条记录的 `source`：当前默认适配器只读取 `local`。

本地模式返回 `connection_status: "not_connected"`、`data_source: "local"`、`synced_at: null`。本地有数据不代表连接了学校系统。查询失败通过 `AppError` 返回失败，不能转成空记录。

## 以后接入学校真实数据的位置

`app/integrations/library/borrowing.py` 是切换点：

```python
class BorrowingPort(Protocol):
    def get_for_user(self, user_id: UUID) -> BorrowingOverview: ...
```

当前 `get_borrowing_adapter(session)` 返回 `LocalBorrowingAdapter`，API 和学生页面仅依赖该契约。拿到学校接口后，新增供应商适配器并替换这个工厂的返回值；无需重写学生的三个页面。`UnconnectedBorrowingAdapter` 仍可用于明确的未接入状态。

学校适配器应完成：

1. 从认证用户查找绑定，通过学校认证或学校认可的校验方式验证读者身份。只有真实验证成功才设置 `verified_at`；管理员登记编号不等于学校验证。
2. 后端使用服务器凭据访问该读者的数据，映射为 `BorrowingRecord`。不要将学校密钥交给前端，不要信任前端传入的任意读者编号。
3. 使用 `data_source="school"`，仅在真实查询成功后返回 `connection_status="connected"`；`synced_at` 为实际成功查询或同步时间。保留借出、应还、实际归还日期，不用推测日期补齐历史。
4. 若缓存学校记录，使用明确的供应商名称作为 `source`，原始借阅编号作为 `source_record_id`。数据库已提供二者的唯一约束，可用于幂等更新；ISBN 不能替代实体书条码或借阅记录编号。
5. 只根据上游明确归还信息更新 `returned_on`，不能因某记录从当前列表消失就自动判定已归还。上游只提供当前借阅时，应说明历史覆盖范围。
6. 学校接口失败时返回项目 `AppError`，不能将失败或未接入解释为无借阅。真实续借、定时同步和通知发送应在取得学校规则后另行实现。

本地记录与学校数据使用不同来源。当前管理端只管理、统计本地记录，不能通过本地归还/续借接口改写学校记录；正式接入时再确定迁移、对账和统计来源，避免将同一次借阅重复计算。

## 验证

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_borrowing_api.py tests/test_borrowing_foundation.py -q
cd frontend
npm test
npm run build
```

基础模块测试使用独立 SQLite 内存数据库，不依赖学校接口或运行中的 PostgreSQL。生产数据库为现有 PostgreSQL，新增迁移需在其可用后实际执行。
