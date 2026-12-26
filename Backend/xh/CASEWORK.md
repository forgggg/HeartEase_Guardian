# 学海和内置烽火联调说明

基线为 HeartEase_Guardian 的 master 提交 1cf0f1a9c15c83787104a6cdccb3d5b388850b30。只在 Backend/xh 增加接口、业务逻辑、适配器和测试。原有文件的接入点是 app/main.py 注册路由和 app/api/fenghuo.py 在原复核成功后调用 on_review。原预警、权限、审计和存储逻辑保持原调用。

## 合入和复测

压缩包内只有改动文件、此说明和 Git 补丁。可在团队仓库根目录先执行 `git apply --check xh-casework.patch`，通过后执行 `git apply xh-casework.patch`。使用补丁后不需要再复制同名源码。若已有工作副本比基线更新，请先核对两个接入点。

在项目根目录激活 Python 虚拟环境，安装团队根目录 requirements.txt 和 Backend/xh/requirements.txt。执行以下 PowerShell 命令。测试仅使用模拟数据和临时目录，跨模块测试需要同仓库的长风、鹏程和问典。

~~~powershell
$env:PYTHONPATH = "$PWD;$PWD/Backend/xh"
Set-Location Backend/xh
python -X utf8 -m pytest -q tests
~~~

本次运行 112 项通过，其中原有 100 项，新增 12 项。tests/test_casework.py 覆盖原接口确认及重试、驳回、分派、权限、修订冲突、逾期与回访、结案、取消、双来源模拟判定、变更重算、跨学期、长风会话及提醒、鹏程和问典契约。测试通过 ASGI 请求实际应用路由，使用模拟身份和审核，未进行浏览器点击或生产联调。

## 长风仍是唯一用户入口

沿用团队的长风和学海启动方式，无新增独立启动入口。开发联调需要长风启用意图识别、配置学海服务地址、双方一致的服务令牌和辅导员映射，学海配置当前学期和模拟数据。长风若配置了独立数据引擎模式，查询可能由数据引擎处理。测试针对学海服务模式。

- 长风问句走 /v1/chat/sessions 和消息 SSE。学业问句调用既有 /internal/v1/academic 下的 resolve、visibility、overview 或 fenghuo。提醒和重新筛查使用 GET /v1/chat/alerts 与 POST /v1/chat/alerts/refresh。只读筛查不建单。提醒已读与确认预警是不同动作。
- 长风默认尚未注入待办读取器。现有扩展点接受 Backend.xh.app.integrations.casework.make_record_reader(client, counselor_map) 返回的异步函数。client 是配置学海根地址、Bearer 服务令牌及超时的 httpx.AsyncClient，生命周期由调用方管理。映射从长风账号到学海辅导员工号。长风负责人在原 create_app 的 record_reader 参数传入即可。此处仅在测试中注入，未改动长风。注入后 warning_lookup 也经读取器走学业预警历史。记录按范围复核并返回 xh 引用。
- 新增待办操作是后端接口。主界面已有查询和筛查入口，没有新增按钮。待办、复核和跟进页面的后续接线由界面维护方负责。

## 联调接口

下表业务路径均以 /api/v1/agents 为前缀。使用学海原有开发环境个人 Bearer 令牌。查询使用 Reader，复核及动作要求 warning.review。服务令牌与个人令牌分开。新上游判定入口使用各自独立的环境变量 XH_PENGCHENG_TOKEN 或 XH_WENDIAN_TOKEN，未配置时拒绝请求。不要把密钥提交到仓库。

|方法与路径|行为|
|---|---|
|POST /academic/support|按 term 和可选 student_ids、class_name 筛选，compare_term 可传更早学期。返回授权范围内按风险、最早跟进期限、未通过门数排序的清单|
|POST /academic/support/changes|上游通知变更后仅对传入的 student_ids 和 term 重读重算，最多 500 人。未接自动消息源|
|POST /fenghuo/decisions|接收鹏程或问典已判定的结果，返回 record_id。相同请求、学生、预警类型重复提交返回原回执，内容冲突返回 409|
|GET /fenghuo/inbox|合并原学业命中与新上游命中，按 state、warning_level、warning_type 筛选。可区分 pending、confirmed、rejected|
|GET /fenghuo/inbox/{record_id}|查看实测值、判定条件、证据及复核摘要|
|POST /fenghuo/inbox/{record_id}/review|发送 outcome 为 confirmed 或 rejected。原学业 /fenghuo/warnings/{record_id}/review 也能触发建单|
|GET /fenghuo/tasks|仅查看自己负责且仍有学生权限的任务。可传 status 或 overdue=true|
|POST /fenghuo/tasks/{task_id}/actions|提交 revision、action_code 与对应参数。版本过旧或终态操作返回 409|
|GET /fenghuo/tasks/{task_id}/timeline|预警时间、复核摘要、当前任务和历次跟进|

## 最小演示

使用 academic_data_mode=mock、当前学期 2026-autumn、模拟辅导员 T001。鉴权配置参考 tests/test_casework.py 的 local 夹具。先用原分析接口和 tests/conftest.py 的 request_body 构造 S001 学业预警，也可按下面的合成示例向 decisions 提交一条就业判定。示例中的规则仅用于接口测试。

~~~json
{"request_id":"demo-1","student_id":"S001","term":"2026-autumn","warning_type":"employment_risk","checked_by":"pengcheng","warning_level":"high","status":"hit","triggered":true,"reason":"联调判定","ruleset_id":"example","ruleset_version":"v1","facts":[{"rule_id":"demo","rule_version":"v1","field_code":"stage","comparator":"==","threshold_value":1,"actual_value":1,"decision":"hit","evidence_refs":["mock:1"]}]}
~~~

复核时发送 `{"outcome":"confirmed"}`，默认负责人取复核人，due_at 为空。驳回不建单。每一步使用刚返回的 revision。下列各行分别为一次动作。

~~~json
{"revision":1,"action_code":"claim"}
{"revision":2,"action_code":"schedule","due_at":"2027-01-15T18:00:00+08:00"}
{"revision":3,"action_code":"talk","evidence_ref":"mock:talk-1","next_due_at":"2027-01-12T12:00:00+08:00"}
{"revision":4,"action_code":"follow_up","outcome_code":"visited"}
{"revision":5,"action_code":"complete","outcome_code":"resolved"}
~~~

assign 需附 assignee_id，目标应为具有复核权限且能查看该生的辅导员，转交后回到 pending。cancel 取消。complete 结束跟进，保留原始命中与复核结论。逾期和未来 24 小时内到期按任务期限和最新回访计划较早者在查询时计算。今天按北京时间，无期限时按创建日。没有外部推送。谈话仅关联证据引用。新外部复核未接加密服务，拒绝明文备注。

## 字段与边界

按《西理长风核心业务表与字段清单》V1 第 1 至 3 页和第 6 页核对，10 张学籍学业表 122 字段和 5 张烽火表 48 字段。字段名已逐表比对。来源没有提供的值保留空或缺失，实际数据覆盖取决于数据方。

- app/domain/academic/v1.py 的 FIELDS、AcademicFeed.read、read_v1 和 snapshot 定义字段映射。原 name、grade、major、rank、type、status 等字段继续兼容旧接口。新增视图区分学期与累计，补修使用 record_type 和 record_status。注入 academic_feed 可补校历和累计数据，其余业务读数仍走既有学海数据源。没有新建或迁移表。
- app/schemas/casework.py 对应 warning_record、warning_decision_fact、warning_review、work_task、task_followup。record_id 和 created_at 由服务生成。旧记录没有 ruleset_id 时返回空。note_cipher 仅留正式存储用，不回传。预警优先级与提醒为计算结果。
- app/domain/casework.py 的 CasePort 预留正式保存及读取，由 register_cases 在服务初始化时注册。默认新增内容只在单进程内有效，重启会丢失，不支持多副本共享。原学业预警仍由原存储保存。原复核和新增内存建单分两步，重试同一复核可补建，正式接入需处理跨存储一致性。
- app/integrations/casework.py 的 career_profile 对接鹏程 /internal/v1/career/profile，plan_evidence 复用问典 find_plan，使用该函数时须保证团队仓库根可导入。目前两方未提供统一风险判定推送，decisions 是拟定协议，DecisionProvider 是后续调用接口。就业等级由上游给出。已有画像、方案和推荐数据不会自行触发就业预警。
- 学院督办依赖领导授权范围，补修可选学期依赖未来开课安排，当前字段和现有授权不足。仅提供当前辅导员范围与已有补重修依据。自动消息、正式持久化、前端操作按钮仍需相应团队接入。
