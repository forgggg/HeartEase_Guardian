# 学海（学业辅导）第一阶段 MVP

本目录提供面向主智能体的单学生学业画像与单学期学业分析服务。第一阶段支持仓库 Excel 和完全脱敏的 Mock 数据，不连接真实数据库，也不会自动执行辅导员处置动作。

## 已实现

- `POST /api/v1/agents/academic/analyze` 固定请求/响应契约
- `POST /api/v1/agents/academic/profile` 生成或复用学生最新画像
- Excel 整源读取、Mock 整源降级及 MySQL 适配器接口占位
- 最多 6 个历史学期、0.6 指数衰减的变化趋势
- 当前完整画像覆盖存储、旧画像精简历史存储和来源可信度保护
- 单学生、单学期与辅导员数据范围校验
- 成绩、挂科、考勤、学分、补考和重修指标
- 四条带版本、证据、阈值和缺失事实的确定性技术规则
- 可替换的问典、烽火抽象接口及离线 Mock
- 主智能体、学生画像智能体和学业问题研判智能体的固定接口及离线实现
- 外部依赖失败时返回 `partial`，LLM 使用程序模板降级
- 评估快照、请求幂等和 JSONL 审计
- 自动化单元测试、API 测试与失败模式测试

规则中的阈值均为 `mock-tech-v1` 技术配置，不代表正式学校制度。正式制度只能由问典返回，并保留来源和版本。

## 环境

建议 Python 3.11 或 3.12。

```powershell
cd D:\HeartEase_Guardian-xh\Backend\xh
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

`.env` 和运行产生的 `var/` 已被忽略。不要在仓库中保存真实密钥或学生隐私数据。

## 启动

```powershell
uvicorn app.main:app --reload --port 8010
```

- 健康检查：`GET http://127.0.0.1:8010/health`
- Swagger：`http://127.0.0.1:8010/docs`

请求示例：

```json
{
  "request_id": "req_20261118_001",
  "counselor_id": "T001",
  "student_scope": {"type": "single", "student_ids": ["S001"]},
  "term": "2026-autumn",
  "task_type": "academic_risk_analysis",
  "requirement": "分析该生本学期成绩下降和缺勤情况，判断是否存在学业问题，并给出处置建议",
  "focus": ["grades", "attendance", "credits"],
  "options": {
    "query_regulations": true,
    "run_warning_detection": true,
    "max_suggestions": 3
  }
}
```

画像请求示例：

```json
{"counselor_id": "T001", "student_ref": "S001"}
```

`student_ref` 可以是学号或姓名。姓名唯一时直接生成画像；若辅导员权限范围内存在重名，接口返回 `409 STUDENT_NAME_AMBIGUOUS`，并在 `details.candidates` 中提供候选学生的 `student_id` 和 `class_name`。主智能体应向用户展示这些候选项，取得明确学号后重新请求，不得自动选择。

Excel 数据放在 `data/academic/`。只有 `students.xlsx`、`academic_summary.xlsx`、`course_results.xlsx`、`attendance.xlsx`、`credit_progress.xlsx` 五张关键表全部存在且字段有效时才使用 Excel；否则本次请求整体使用 Mock，不会跨来源拼表。

当前本地测试集由仓库 `data/mock/students.json`、`data/mock/academic.json` 和 `data/mock/manifest.json` 转换生成：学生20名、课程160条。`batch_metadata.xlsx` 保存版本、来源文件和批次截止日期；画像同时读取GPA、排名、CET4和CET6。原始Mock没有学期，因此使用 `unknown`；没有考勤，因此 `attendance.xlsx` 只保留表头，画像中的考勤指标为未知；学分进度仅表示这批课程中应修与已通过的学分，不代表培养方案或毕业总学分。

Mock权限读取 `data/mock/identity.json`：`*` 表示全部学生，学号前缀表示该前缀范围，完整学号表示单个学生。身份必须为 `counselor`；同时保留原有离线Mock权限，避免影响 `T001/S001` 回归测试。

Mock 学生：

- `S001`：四类问题同时命中，且有一项缺失考勤；业务状态为 `partial`。
- `S002`：无明显问题；业务状态为 `completed`。
- `S003`：部分学业数据缺失；相关规则返回 `unknown`。

## 测试

```powershell
python -m pytest -q
```

测试全程离线，不访问 DeepSeek、问典或烽火真实服务。

## 本地运行数据

- `var/assessments.json`：以 `request_id` 幂等保存评估结果。
- `var/academic_profiles.json`：每个学生一份当前完整画像。
- `var/academic_profile_history.json`：画像更新前追加的精简历史摘要。
- `var/audit/audit.jsonl`：保存最小化输入/输出摘要，不记录完整敏感数据。

MySQL 是后续正式存储目标。第一阶段用文件存储完成可运行闭环，真实 HTTP 与数据库适配器可在不修改领域计算逻辑的前提下替换现有 Mock。

## 智能体扩展边界

当前不安装或调用 LangChain。`AcademicCoordinator` 使用确定性规则生成调度计划，`AcademicProfileAgent` 使用程序计算生成学生画像，`AcademicAssessmentAgent` 使用程序模板完成学业问题研判。三者的输入输出均有固定契约。未来接入 LangChain 时，只新增接口实现类，不改变学业指标、规则判断和 API 契约。

问典和烽火属于学海外部模块，由主流程通过 Adapter 调用。画像智能体不查询制度或判断预警，研判智能体只消费问典和烽火的返回结果，不维护制度库，也不修改预警等级。

当前唯一可用模式为：

```env
AGENT_MODE=template
```

`.env.example` 中的 LLM 配置只是预留项，不会读取密钥或发起网络请求。
