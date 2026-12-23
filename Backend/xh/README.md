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
- 问典 Mock 接口与烽火内置规则引擎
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

直接访问学业分析、画像和烽火管理接口需使用个人 Bearer 凭据。先按下文「烽火身份与权限」配置。以下分析、画像请求中的 `counselor_id` 是旧契约保留的校验值，必须与认证账号一致。

分析请求示例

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

联调授权从 `data/mock/identity.json` 读取。`*` 表示全部学生，数字前缀匹配 12 位学号，完整学号精确匹配。仅接受启用的辅导员及列表形式的范围。独立 JSON 样例中的 `T001/S001` 仍按有效师生关系判断。

### 长风内部学业查询

学海按年份和学期顺序选择最新记录，并用同样的顺序排列成绩历史。JSON Mock 和 Excel 都将同年的 `spring`（`1`）排在 `autumn`（`2`）之前，最新记录优先取秋季。Mock 明确查询学期时优先匹配原标签，只有对应的别名记录唯一时才按别名匹配。缺少指定学期时仍以 `period_matches=false` 提示范围不符。

开发联调使用独立服务令牌访问 `/internal/v1/academic/resolve`、`/internal/v1/academic/overview` 和 `/internal/v1/academic/visibility`。分别用于授权定位、读取学业概况和复核回复涉及的学生权限。学业概况走学海现有计算，返回来源、学期、指标与待核实字段。该路径只读业务数据，不运行或保存烽火预警。 [启动与身份映射](../changfeng/README.md#学海联调)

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

当前 MVP 使用文件存储。正式接入以[应用数仓](../../docs/数据引擎模块设计文档.md)为目标，通过授权的数据访问接口读取校方同步记录并保存所需业务状态。

## 智能体扩展边界

当前不安装或调用 LangChain。`AcademicCoordinator` 使用确定性规则生成调度计划，`AcademicProfileAgent` 使用程序计算生成学生画像，`AcademicAssessmentAgent` 使用程序模板完成学业问题研判。三者的输入输出均有固定契约。未来接入 LangChain 时，只新增接口实现类，不改变学业指标、规则判断和 API 契约。

问典和烽火属于学海外部模块，由主流程通过 Adapter 调用。画像智能体不查询制度或判断预警，研判智能体只消费问典和烽火的返回结果，不维护制度库，也不修改预警等级。

默认使用模板模式。

```env
AGENT_MODE=template
```

学海与鹏程从仓库根目录的 `.env` 读取模型地址、密钥和默认模型，模板见根目录的 `.env.example`。学海的 `AGENT_MODE` 和 `FENGHUO_EXTRACTION_MODE` 在 `Backend/xh/.env` 中设置。将对应模式设为 `llm` 后，请求会发送到共享配置指向的模型服务。

## 烽火内置预警

启动学海即可使用烽火。查询单个学生的考勤、成绩或画像时，学海在同一份响应中返回学业数据、可直接展示的 `warning_summary` 和含规则版本及证据的 `warning`。烽火使用发布版本或本地联调规则。规则引擎不可用时返回未知状态。旧请求可以继续传入 `run_warning_detection`，单学生查询会始终调用烽火。

演示 `S002`、`S003`、`S004` 时，在学海的 `.env` 设置 `ACADEMIC_DATA_MODE=mock`，使学生查询和规则试算都使用 JSON Mock 数据。默认 `auto` 优先使用 Excel。

旧配置 `FENGHUO_MODE=mock` 与 `local` 都使用同一个内置规则引擎。分析请求重复提交时复用同一条预警记录。要用新规则或新数据重新分析，请使用新的 `request_id`。

### 烽火身份与权限

只在 `APP_ENV=dev` 下启用个人联调凭据。服务端从[授权文件](app/data/mock/fenghuo_identity.json)逐次读取主角色和附加权限。辅导员均用 `counselor`，另有 `permissions: ["warning.review"]` 才可提交预警复核。撤回该项后可继续查询授权记录，写事务中重新检查该权限。设置 `active` 为 false 可暂停账号。主角色和附加授权决定能执行的操作，学海最新师生授权决定能查看的记录。聊天服务沿用内部令牌和服务端映射，不接受个人凭据代替内部令牌。

在学海目录使用以下命令生成配置行，填入仅本机可读、已被 Git 忽略的 `.env`。已有该配置时保留原值。请勿将生成的内容放入仓库或聊天消息。

```sh
python -c "import json, secrets; print('FENGHUO_ACCESS_TOKENS='+json.dumps({k:secrets.token_urlsafe(32) for k in ('teacher_003','teacher_004','T001','fenghuo_admin_001','fenghuo_auditor_001')}))"
```

重启后，在学海 `/docs` 页的 Authorize 中填入对应账号的凭据值。直接调用 API 时使用 `Authorization: Bearer <个人凭据>`。不接受 `X-User-Id`。未配置、凭据重复或与内部令牌相同时拒绝访问。个人令牌配置变更后需要重启。校方统一登录接入前不开放生产环境。

| 演示账号 | 可用操作 |
| --- | --- |
| teacher_003、T001 | 查看本人授权记录、复核待处理预警。T001 用于独立 JSON 样例 |
| teacher_004 | 查看本人授权记录，无复核权限 |
| fenghuo_admin_001 | 制度上传、草稿查询、内置样例试算、发布、当前版本查询 |
| fenghuo_auditor_001 | 只查审计事件，不可查预警明细和复核备注 |

### 预警复核与审计

以下路径的前缀为 `/api/v1/agents/fenghuo`。查询和复核请求均不传辅导员编号。

- `GET /warnings?state=pending&limit=20` 读取已触发且待复核的预警。状态也可取 `confirmed` 或 `rejected`。有下一页时将返回的 `next_before` 传入 `before`。先检查范围再分页，每页最多 100 条。
- `GET /warnings/{record_id}` 查阅判定快照和复核结论。本人可见自己的复核备注。不存在和无权访问均返回 404。
- `POST /warnings/{record_id}/review` 提交 `{"outcome":"confirmed","note":"已核对考勤"}` 或 `{"outcome":"rejected","note":"缺勤记录重复"}`。相同操作人和内容重试返回原结果，修改结论、备注、换人覆盖或复核未触发的记录返回 409。
- `GET /audit?target={record_id}&limit=50` 查询该记录的操作事件。也可按草稿编号查发布过程，或省略 target 查看全部事件。按事件编号倒序，使用 `next_before` 翻页。响应头 `X-Request-Id` 用于关联本次调用的审计事件。

本机验证可先在 `ACADEMIC_DATA_MODE=mock` 下用 T001 分析 S001，查待复核列表，提交复核，再用审计员查询相同记录编号。聊天入口只读预警，工作台的「已读」不会提交复核。

### 制度文档转规则

使用发布管理员的个人凭据访问以下接口。默认 `FENGHUO_EXTRACTION_MODE=mock`。将下列三行分别放入 Word 段落，保存为 `.docx`，也可以导出为可选中文字的 PDF。

```text
学业预警管理办法（模拟）
第一条 2026-autumn学期，累计缺勤达到5次，发出高等级学业预警。
第二条 未通过课程达到2门，发出高等级学业预警。
```

以下路径都以 `/api/v1/agents/fenghuo/rules` 开头，可在学海服务的 `/docs` 中联调。

- `POST /drafts?filename=policy.docx` 用 `application/octet-stream` 发送文件二进制。响应包含原文、出处、条款校验结果及可发布时的 `ruleset`。
- `GET /drafts/{draft_id}` 回查草稿。存在无法解析、单位不匹配或引擎无法执行的条款时，草稿整份阻止发布。
- `GET /drafts/{draft_id}/preview?student_id=S001&term=2026-autumn` 只用内置 Mock 学业数据试算。可更换为 `S002`（缺勤 0 次，未命中）、`S003`（考勤缺失，数据不足）或 `S004`（补录后缺勤刚好 5 次，仅考勤规则命中）。
- `POST /drafts/{draft_id}/publish` 提交 `{"confirmed":true}`。最新发布的整份规则集生效，之前的版本仍保存在 `VAR_DIR/fenghuo_rules.sqlite3`。接口响应中的 `ruleset` 可保存为 JSON 文件。
- `GET /active` 查看当前已发布版本。首次发布前，烽火使用本地联调规则文件。

默认 Mock 提取器识别上例这种明确的单指标句式。真实提取设为 `FENGHUO_EXTRACTION_MODE=llm`，复用 `LLM_PROVIDER=deepseek`、`LLM_API_KEY` 和已有模型配置。它会把提取后的制度正文发送给配置的模型服务，仅上传允许发送的制度样例。上传上限 5 MiB，PDF 最多 50 页，含无法提取正文的页面会被拒绝。

发布后，用新的 `request_id` 运行学海分析以观察新版本。历史预警保留原判定的规则快照。

聊天入口另用开发环境专用的 `POST /internal/v1/academic/fenghuo`，沿用学海内部服务鉴权与辅导员授权范围。请求含 `counselor_id`、`request_id`、`student_id`、`purpose`、`period`。时间取 `current` 或 `previous`。四种查询均不新增预警。详见[聊天联调](../changfeng/README.md#烽火联调)。

| 用途 | 只读返回范围 |
| --- | --- |
| `history` | 指定学期最近十条触发记录和复核结论 |
| `risk` | 现行规则试算结果、资料日期、截至所查学期的最多三个相邻学期摘要及所查学期未通过的必修课名称 |
| `program` | 核验适用培养方案所需的专业、班级和年级 |
| `combined` | 一次读取学期研判与方案匹配字段，累计进度和毕业审核日历由烽火按授权对象另行核对 |

批量筛查走 `POST /internal/v1/academic/fenghuo/screen`。只接受服务端传入的 `counselor_id`、`request_id` 和 `purpose`（risk、program、combined）。学海从主数据源获取学生标识，先按辅导员范围筛选，再使用同一版规则返回授权记录。无权学生不计入人数，个别学生缺资料保留缺项。联调超过 500 人、主数据源不可用或学生标识重复时整批失败，禁止降级为另一份名单。该接口不写入学海预警库。

## 交付与验收

### 学海验收

辅导员需要查清学生当前修读情况，或对一个学期的学业表现获得有证据的分析。当前独立服务可用 Excel 和 Mock 演示，已接入长风联调，校方同步和应用数仓待接入。开发流程及数据契约见[学海调度架构](./SCHEDULING_ARCHITECTURE.md)。

| 场景 | 回归步骤与预期 |
| --- | --- |
| 读取学生画像 | 以 `ACADEMIC_DATA_MODE=mock` 启动，用上文 `T001`、`S001` 的画像请求。返回学生、学业指标、来源和烽火摘要。 |
| 学期分析 | 提交上面的学期分析请求，检查指标、研判、建议和缺项状态。用同一 `request_id` 重试应复用结果。 |
| 重名或越权 | 使用对应测试夹具，重名返回授权范围内的候选，越权时无法获取画像。 |

### 烽火验收

辅导员需要知道预警是否触发、依据是什么，并能人工复核。学海内置的规则引擎、制度文档试算及发布均可用演示数据验证。聊天联调已接入。正式规则需学校核定。

| 场景 | 回归步骤与预期 |
| --- | --- |
| 预警命中、未命中和资料不足 | 在 Mock 模式分别查 `S001`、`S002`、`S003` 的画像，`warning.status` 应为 `hit`、`miss`、`insufficient_data`。 |
| 复核和规则换版 | 按上文完成草稿、试算、发布及人工复核。用新 `request_id` 重新分析应使用新规则版本，旧预警仍关联原规则快照。 |

从 `Backend/xh` 运行 `python -m pytest -q`。2026-12-08 在代码版本 `66958b5` 上通过 58 项，含学海及烽火的接口和失败场景。启动方式和请求体见上文。
