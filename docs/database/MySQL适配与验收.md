# 西理长风 MySQL 数据库适配与验收

## 适用范围

远端 `yiban` 是测试来源。学校目前没有交付正式有效的带班清册、校方认证接口和分域数据发布标准。先用独立库验证技术链路。应用启动不会改表，不会访问上游，不会迁移原 SQLite 数据。

| 模式 | 登录与审核 | 数据及存储 |
| --- | --- | --- |
| 默认开发 | dev、mock，未指定审核时用 rules-only | 原有模拟服务与 SQLite，继续使用原启动脚本 |
| 独立 MySQL 联调 | dev、mock，使用单独的临时口令表 | 仅 `changfeng_test` 且标识为 synthetic。只放虚构数据 |
| 受管接入 | prod、campus、服务端凭据校验器、主体准入清单、Ollama 审核、明确的留存期 | 仅 `changfeng` 且标识为 managed。禁止开发口令，不接入测试身份。校方确认前保持关闭 |

应用层实现位于 [连接校验](../../Backend/database/application.py)、[批次与授权](../../Backend/database/sync.py)、[数据服务](../../Backend/database/directory.py)、[会话存储](../../Backend/database/chat.py)。[核心字段清单](core_fields.json)来自《西理长风核心业务表与字段清单(1)》六页，按表逐列核对了 22 张表和 272 个列名。清单用于检查应用库结构，不能据此认定远端已具备这些业务数据。

## 在本地验证

先按根目录 requirements.txt 安装依赖。在已安装 MySQL 的 macOS 或 Linux 上，从仓库根目录运行下列命令。mysqld 不在 PATH 时追加 `--bin-dir /本机的MySQL安装目录/bin`。

```sh
python scripts/test_application_db.py
```

脚本自行初始化临时数据目录，关闭 TCP 和 MySQL X，核对 Unix socket、数据目录和网络状态，安装结构、执行回归并清理。不要使用 root 运行 mysqld。它不使用现有 MySQL 连接。普通 pytest 环境默认跳过依赖该临时库的测试。

### 需要保留测试会话时

1. 由运维创建**全新、独立**的 `changfeng_test`。先核实当前实例和 `SELECT DATABASE()`。仅在这个库按顺序执行以下脚本，使用遇错即停的客户端。旧脚本没有库名保护，禁止在来源库执行。已按当前版本执行 001、003、004、006 的空应用测试库可在备份后只装 008。MySQL DDL 不保证整套脚本一次回滚，失败后核对实际状态再恢复。
   - 依次执行 [001](../../Backend/pc/sql/001_schema.sql)、[003](003_academic.sql)、[004](004_guardian.sql)、[006](006_session_memory.sql)、[008](008_application.sql)。
   - 仅兼容旧版 MySQL 招聘查询时，在 001 后加装[可选的 002](../../Backend/pc/sql/optional/002_recruitment.sql)。上面的隔离回归脚本包含这个兼容步骤。
2. 复制 [changfeng.example.ini](../../config/changfeng.example.ini) 到 `config/changfeng.local.ini`，已有文件请保留。权限设为 600。填写独立应用库地址、用户名、密码和可信 CA。TCP 强制 TLS 并验证主机名。仅本机虚构测试库允许使用 `localhost` 和绝对路径 `unix-socket`。来源仍用 `config/database.local.ini`，两份配置不能互换。
3. 在空测试库执行一次 seed。它写入 4 个虚构学生、2 个辅导员和独立授予的范围，批次有效 24 小时。已有账号或批次时拒绝覆盖。运行身份无需 DDL 权限。

```sh
python scripts/application_db.py check
python scripts/application_db.py seed
python scripts/application_db.py status
```

4. 在本机私有环境配置下列变量，两个账号分别设置不同的临时口令。旧 `CHANGFENG_DEV_TOKENS` 不参与此模式。公共后端直接使用进程内数据适配器，原学海、鹏程模拟服务地址不会被调用。建议先在空闲端口运行，保留已有工作台。

```dotenv
CHANGFENG_DATA_SOURCE=mysql
CHANGFENG_APPLICATION_CONFIG=config/changfeng.local.ini
CHANGFENG_ENV=dev
CHANGFENG_AUTH_MODE=mock
CHANGFENG_MYSQL_TEST_TOKENS='{"sample_a":"请替换口令甲","sample_b":"请替换口令乙"}'
CHANGFENG_DEMO_REPLY=false
CHANGFENG_INTENT_PREVIEW=true
CHANGFENG_REVIEW_PROVIDER=rules-only
CHANGFENG_INTENT_MODEL_ENABLED=false
CHANGFENG_REPLY_MODEL_ENABLED=false
```

```sh
python -m uvicorn Backend.common.main:app --host 127.0.0.1 --port 8020 --no-access-log
```

打开 [就绪检查](http://127.0.0.1:8020/health/ready) 和 [测试工作台](http://127.0.0.1:8020/)。检查结果给出组件状态及目录时间，不包含姓名、编号或凭据。就绪仅代表目录与服务接口可用。用 sample_a 的口令登录，依次问「我都带哪些学生」「他们的学号呢」「查询赵晨的个人信息」「学号0000000003」「我刚刚都问了你哪些问题」。应先显示 3 人，同名时需要学号。sample_b 只能查到另 1 人。意图模型关闭时，需语义识别的问法仍可能无法判定。

## 上游、发布和授权

- 来源账号仅授予三张允许表的必要列 SELECT。提取器只读 `user_tbl_student_info`、`user_tbl_personal_info` 和 `user_tbl_teacher_info`，在只读事务内检查引擎和隔离级别，再用一次 UNION ALL 读取学籍与教师信息，最后回滚。支持 InnoDB 的 READ COMMITTED 和 REPEATABLE READ。不读取账号密码、电话、邮箱、家庭住址或业务备注。
- `col_id` 定位学籍行，`col_person_id` 关联人员主键。两边 `col_personal_id` 一致、标记为 1、十位数字且无冲突的记录才进入试点。此口径仍须校方核准。未确认在校、断链、冲突、编号格式异常和必需资料无效分别隔离。每条异常只记来源键、批次和原因。
- 008 之后，新导入学生的 `school_student.student_id` 是 32 位随机内部键。映射表保存来源行号、人员键、文本学号，前导零保留。旧版学号直作主键的数据必须另行清查，不能直接混入或原地替换。来源键复用或唯一性冲突中止整批。
- 教师工号、姓名、重名和空值仅形成核对候选。有效范围取自启用的 staff 账号、counselor 岗位、角色资源权限、有效批次和按人核准的 student_access_scope。审批选择学生用来源学籍行键，不使用姓名。目录、学业摘要和联系方式权限分开。批次更换后旧关系立即不再命中，重新核准前范围为空。过期或缺少批次时停止查询。
- 受管库按职责分开部署、发布、授权和在线查询账号。使用 `--target` 传各自的本机配置路径。发布账号只读写批次、映射、学籍和质量表。授权账号读取岗位和目录，维护本地清册及主体版本。运行账号只读已核准的业务列与授权信息，写会话和回执，只向审计表追加事件。授权账号和运行账号均不能写源库。安装时要保证结构检查账号能看到清单元数据，建议通过最小列权限或元数据权限配置。
- 管理命令不会自动运行。当前 yiban 为测试源，未确认正式清册与安全链路前不要发布。预览会在进程内读取允许的明细，只输出对账计数，需上游提供可信 TLS。没有自动明文降级。正式库另行部署同一结构，必须先备份。

下例为控制文件格式，所有编号、日期与计数为示意。使用有权限保护的本机文件。每次都要填写该批实际截止时间、有效期和独立核准的输入总数、各类异常数。时间为北京时间，精确到秒。对账不符、过期、倒序、复用批次号但内容不同均停止发布。相同内容重放不重复写入。导入失败时旧版本仍受原有效期约束。

```json
{"source_code":"yiban","batch":"example-01","cutoff":"2026-12-23T08:00:00","expires":"2026-12-24T08:00:00","expected":4,"expected_issues":{"invalid_number":1}}
```

```sh
python scripts/application_db.py preview --source config/database.local.ini
python scripts/application_db.py publish --managed --manifest config/batch.manifest.local.json
```

独立授权操作按指定主体**整体替换**，必须已由身份负责人创建账号、岗位和资源策略。每次比对当前 revision，失败回滚。空清册必须指定 `"revoke_all":true`。新增或撤销后旧登录失效。调班先撤销原关系并确认，再授予新关系。共同带班须分别审批。

```json
{"actor":"example_staff","batch":"example-01","reference":"approval-01","expected_revision":1,"grants":[
  {"source_id":101,"resource":"student.directory","starts":"2026-12-23T08:00:00","ends":"2026-12-24T08:00:00"},
  {"source_id":101,"resource":"academic.summary","starts":"2026-12-23T08:00:00","ends":"2026-12-24T08:00:00"}
]}
```

```sh
python scripts/application_db.py approve --managed --manifest config/assignment.manifest.local.json
```

## 聊天链路和边界

公共后端按可信身份和当前版本生成范围，意图 V2 处理审核通过的请求。明确的单人学号查询由服务器限定字段并换成不透明引用。Harness 继续使用原内部服务契约，通过私有传输执行参数化查询。应用库复查岗位、资源、批次、关系起止时间与撤销状态。审计只记录请求号、主体、操作、决策和版本等必要元数据。读取失败不会改查模拟数据。

- 按 100 人分批核验名单，按稳定内部键排序。当前每名辅导员的同步核验上限为 1,000 名学生和 5,000 条资源关系，超限关闭该请求，不截断后冒充全量。学号仅交付时拼入，普通名单不选取学号。同名不自动合并。电话、邮箱缺少可信来源时先核权再说明无依据。跨批次或授权版本变动时不沿用旧历史。
- [学海适配器](../../Backend/xh/app/data/mysql_source.py)仅接受已绑定主体，读取已授权的学期摘要。按校历区分本学期、上学期与最新已有摘要。指定学期缺数据时不替换学期，不将未知值改为零。没有从 yiban 推算成绩、风险、就业、资助、住宿、预警或正式待办。未交付域不启用。独立学海和鹏程原有联调入口不作生产数据入口。
- 会话行锁保护幂等预留和发布，模型与外部调用不持锁。全局排序键与会话内轮序分离。撤权和到期会清除原轮与关联回顾的正文、索引、证据和短期状态，保留幂等占位。历史、重连、追问、派生内容和交付字段都重新核验。提醒回执独立存储，不写正式预警。
- 受管部署需使用受信任应用工厂向 `create_app(settings, verify_credential=...)` 注入校方凭据验证，返回唯一校内主体或空值。需配置 `campus_actors`、留存期限及本地语义审核的用途清单，不能启用开发凭据。校方身份验证器和生产数据授权未交付，不应开放线上入口。
- 退回开发环境时恢复 `CHANGFENG_DATA_SOURCE=mock` 和原配置。两套会话相互隔离。已有正式写入时先暂停服务、备份对账、恢复到独立验证实例并核实后再切换，不以旧 SQLite 覆盖正式数据。

## 验证记录

以下记录对应精简前的 65 张表。当前版本的基础表、扩展表与可选招聘表数量见[建库说明](README.md#2-如何建库)。

本次在 MySQL 9.7.0 隔离实例和 Python 3.12 下验证。检查范围含建表、重复批次、异常隔离、回滚、同名、跨人拒绝、调班、过期、撤权、五个并发请求、历史级联清理、回执和学期缺项。临时 HTTP 服务验证了登录、SSE、重启后回顾和幂等重放。虚构库备份恢复到另一空库后 65 张基础表校验值一致。另用 76,960 条虚构学籍验证整批导入，26,359 条通过，50,601 条因未确认在校而隔离，400 人授权名单分 4 批读取。这些数字是测试输入和结果。

远端只核实元数据、隔离级别及带 LIMIT 0 的查询投影，三张来源表均为 InnoDB。未导出或发布远端学生明细。真实校方身份、网络负载、真实模型联调、正式迁移和生产可用性不在本次验证结果内。
