# 动态选书需求澄清

用户描述需求后，`NeedClarificationService` 在一次结构化模型调用中提取需求，并决定是否需要补充信息。模型根据实际缺口选择问题，不再按用途、基础、偏好的固定顺序逐项询问。

## 决策与停止条件

- `next_action=ask`：返回 1 至 3 个问题，通常只需要 1 至 2 个。每项提供稳定的英文 `id`、中文 `label` 和填写示例 `placeholder`。
- `next_action=recommend`：已有信息足以推荐，不要求所有需求字段都填满。
- `action=reply`：用户在咨询先修知识或选项区别时，先回答咨询，保留仍未回答的问题。
- `decision_reason`：简短记录决策依据，不向用户展示模型内部处理细节。
- 允许 `project_task`、`reading_obstacle` 等自定义问题。已有字段的问题使用原字段名，便于合并旧状态。

没有固定的总追问轮数上限。代码过滤已回答、已跳过和重复的问题；主题明确后，用户要求直接推荐，或连续两次没有新增有效需求信息时，使用当前信息推荐。单纯咨询不消耗这项无进展计数。选书方向仍完全不明确时，保留方向问题。

模型不可用、返回缺少决策或无效问题时，使用已有规则和问题模板兜底。无法理解的聊天回答不覆盖原状态。填写的答案即使未能被模型解析，也会保留并进入后续推荐查询。

## 用途与推荐排序

模型输入中的 `purpose_options` 来自 `app/core/book_purposes.py` 的共享用途定义。用途和具体任务统一保存在 `learning_goal` 中，支持多用途、否定和用途变更，保留任务范围及时间要求。课程学习与工具查阅归入学习场景；只有明确备考任务才归入考试场景。用途不自动设置理论/实践偏好或严格筛选条件。

询问总体用途时使用 `id=learning_goal`。询问具体项目任务、考试范围等细节时，允许自定义 `id`，并设置 `target_field=learning_goal`。后端会把这些问题的有效答案合入目标，供用途召回和排序读取；表单提交及聊天的 `answer_updates` 均适用。旧表单中的 `purpose`、`reading_purpose`、`project_task` 等标识仍可兼容。

只有用户实际回答的内容进入目标，问题里的选项和占位示例不参与用途识别。留空或回答“不知道”不会生成用途。单项回答仍最多 700 字，合并后的 `learning_goal` 最多 8000 字，以容纳总体用途和多项任务细节。

## 表单交互

助手消息中的表单支持填写多个答案、留空、其他补充和直接推荐。留空视为跳过；示例只作为占位提示，不会提交为答案。用户也可以继续用聊天回答，模型通过 `answer_updates` 将内容对应到已问问题。

提交期间禁用表单，保留当前输入。历史表单显示为只读问题记录，同一个表单在多条消息中出现时，仅最新一条可操作。切换会话后，依据服务端的待答表单恢复状态。

## 接口

原消息接口和文字消息保持兼容。新增的 SSE 事件为 `clarification_form`，内容示例：

```json
{
  "id": "ed80cc6e-18fd-4afd-8ef1-f23b2fc4fa92",
  "intro": "补充你的项目任务，帮你找到更合适的书。",
  "can_recommend": true,
  "questions": [
    {
      "id": "project_task",
      "label": "你的项目主要想解决什么问题？",
      "placeholder": "例如：预测商品销量",
      "target_field": "learning_goal"
    }
  ]
}
```

表单提交仍使用 `POST /api/v1/conversations/{conversation_id}/messages/stream`：

```json
{
  "clarification_response": {
    "form_id": "ed80cc6e-18fd-4afd-8ef1-f23b2fc4fa92",
    "answers": { "project_task": "预测商品销量" },
    "additional_notes": "希望三周内完成",
    "direct": false
  }
}
```

每项回答和其他补充最多 700 字。服务端使用已保存的问题标签生成用户消息，校验表单归属和字段；过期表单返回 409，未询问的字段返回 422，均不写入用户消息。

## 存储与验证

表单保存在助手消息的 `structured_payload.clarification_form` 中。待答表单、问题历史、逐项答案、决策依据及无进展计数保存在现有 `learning_need` JSON 中，无需数据库迁移。旧状态缺少新字段时使用默认值。

主要回归用例位于 `tests/test_dynamic_clarification.py`，覆盖动态字段、聊天作答、批量提交、跳过、直接推荐、换主题、状态恢复、重复问题、超过两轮澄清和模型不可用。前端会话测试位于 `frontend/src/stores/conversation.test.ts`。

`tests/test_book_purposes.py` 另覆盖课程与考试场景区分、用途答案进入实际排序、旧表单兼容、自定义字段映射、用途替换，以及问题选项不污染用途识别。
