# 西理长风 V1 数据库表设计

**首批建议落地 18 张表，先打通辅导员按权限查学生、查学期成绩、追溯来源这一条链路。** 完整方案共 58 张表，含鹏程已有 10 张。以学生主档关联各模块，学校同步、个人填报、智能体推断和人工确认分别留存。

[打开数据字典与源字段映射](西理长风数据字典.xlsx) · [首批建表](003_academic.sql) · [扩展建表](004_guardian.sql) · [数据核对](005_checks.sql)

## 1. 范围与选型

按单校、学号稳定且不复用设计。学号按文本保存，与现有接口的 `student_id` 对齐。如果学校会复用学号，或一个学生需要跨多段学籍跟踪，正式导入前改用学校稳定人员标识，并另设学籍标识与学号历史映射。姓名仅用于检索。

项目介绍第 2 页列出 PostgreSQL，仓库的[应用数据库设计](../应用数据库（数仓）设计文档.md)仍开放选型。这份实现暂按 **MySQL 8.4 / InnoDB** 编写，原因是鹏程已经有 MySQL 表、SQLAlchemy 映射和导入器，学海也预留了 [MySQL 数据源](../../Backend/xh/app/data/mysql_source.py)。实测版本为本机隔离实例 MySQL 9.6.0。若学校最终指定 PostgreSQL，需转换自增键、枚举、排序规则、生成列和 JSON 类型后再验证。

- 统计时点用 `data_as_of`，生成时间用 `generated_at`，发布时间用 `published_at`。业务时间统一按北京时间写入，迁移长风 SQLite 时间戳时先转换。
- 学号、专业代码、行政区划和岗位标识均按文本传输。课程分数、学分与绩点用定点数。状态或数值未知保留 `NULL`。
- 常用检索、排序、授权、统计字段独立成列。JSON 用于小型列表、动态规则、证据快照和有版本的对话结果。列是否必填、复合键顺序和关联字段以建表脚本及字典为准。

## 2. 如何建库

所有脚本只面向**应用侧**。校方库只读，数据单向同步。建议先在选定的空应用测试库内验证，脚本不创建数据库、业务账号或数据库授权，不包含正式学生数据。新表脚本执行一次即可，重复执行会报告同名表。

| 顺序 | 文件 | 用途 |
|---|---|---|
| 001 | [鹏程既有简历表](../../Backend/pc/sql/001_schema.sql) | 7 张简历、附件与审计表 |
| 002 | [鹏程既有招聘表](../../Backend/pc/sql/002_recruitment.sql) | 3 张企业、岗位和条件表 |
| 003 | [学业及基础权限](003_academic.sql) | 18 张，可独立部署，不依赖 001 和 002 |
| 004 | [其余模块](004_guardian.sql) | 30 张，依赖前序表，含对招聘企业的外键 |
| 005 | [样例数据检查](005_checks.sql) | 只读，完整建库并导入后运行。Q1 至 Q3、Q6 至 Q9 可在首批库单独执行 |

以下命令假设已在本机 MySQL 客户端中选定独立的空测试库，启动客户端时的工作目录为仓库根目录。

```sql
-- 只验证学业时，单独执行 003。完整空库依次执行以下四行。
SOURCE Backend/pc/sql/001_schema.sql;
SOURCE Backend/pc/sql/002_recruitment.sql;
SOURCE docs/database/003_academic.sql;
SOURCE docs/database/004_guardian.sql;
-- 导入测试数据后再核对
SOURCE docs/database/005_checks.sql;
```

若已有 001 和 002，先比对表结构、主键类型及排序规则，在同一应用库执行缺少的脚本。原鹏程初始化工具只读取 `Backend/pc/sql`，不会自动执行本目录的 SQL。跨库部署需要另行明确招聘数据的同步与引用边界。

## 3. 首批 18 张表

| 业务 | 表 | 一行表示什么 |
|---|---|---|
| 校方交付 | `school_import_batch` | 一个数据集的一次交付，源批号用于重试，生成列限制每个数据集至多一个生效批次 |
| 文件与行回执 | `import_file`、`import_row_result` | 一个输入文件及其逐条接收、拒绝或去重结果 |
| 统一身份 | `app_actor`、`access_role`、`actor_role` | 一个主体、一个角色、一次主体与角色关联 |
| 行列权限 | `access_policy`、`student_access_scope` | 角色能做的操作，以及某人对某学生、某字段组的有效授权 |
| 审计 | `data_access_audit` | 一次访问、拒绝或授权变更，关联请求号 |
| 学籍 | `school_student`、`student_enrollment` | 稳定学号及每批次一行的姓名、年级、专业、班级与学籍状态 |
| 课程目录 | `academic_term`、`school_course` | 校历学期和全校统一课程。课程号是主键，规范课名有唯一约束 |
| 修读与成绩 | `school_course_result` | 每批次、每名学生、每学期、每门课一条认定成绩，保留来源和考试性质 |
| 汇总与学分 | `academic_term_fact`、`school_credit_progress` | 每人每学期的摘要，按学分口径区分实获、应获、毕业要求 |
| 考勤与补修 | `school_attendance`、`school_remedial_record` | 每人每学期每课的考勤计数，以及补考、重修两类状态和次数 |

### 主要关系

```mermaid
erDiagram
    app_actor ||--o{ student_access_scope : "获准访问"
    school_student ||--o{ student_access_scope : "授权对象"
    school_student ||--o{ student_enrollment : "历次学籍"
    school_import_batch ||--o{ student_enrollment : "名册快照"
    school_import_batch ||--o{ school_course_result : "交付"
    school_student ||--o{ school_course_result : "修读"
    school_course ||--o{ school_course_result : "认定成绩"
    school_course ||--o{ school_attendance : "课程考勤"
    school_course ||--o{ school_remedial_record : "补考重修"
    academic_term ||--o{ school_course_result : "所属学期"
    school_student ||--o{ academic_term_fact : "学期汇总"
    school_student ||--o{ school_credit_progress : "学分进度"
    school_student ||--o{ school_attendance : "考勤"
    school_student ||--o{ school_remedial_record : "补考和重修"
```

同名检索应先求出授权学生集合，再在已发布的名册中按姓名或学号定位。若多人同名，保留各自学号、年级和班级。学生详情按同一批次的主键分别查询，避免一次联接多张明细表导致成绩、考勤和补修行数相乘。

## 4. 与源资料的对照

[字段字典](西理长风数据字典.xlsx)含全部 58 张表、559 列、94 组外键、171 个索引。Excel 映射逐列注明 248 项的去向，JSON 映射按 204 个路径或对象组列示。业务需求页保留[收集表](../../data/学工思政智能体业务收集表.xlsx)六个工作页的 79 项实际需求与原行号。

| [数据底座汇报版](../../data/数据底座-数据表结构（汇报版）.xlsx) | 对应存储和取数方式 |
|---|---|
| 1 学生基本信息 | 主档与学籍快照。证件、家庭及住宿信息按授权选入独立受限表。原表序号只用于行定位 |
| 2 学业汇总 | `academic_cumulative_summary` 的 `academic` 行。源表是累计口径，学期平均分不能替代加权平均分 |
| 3 不及格课程明细 | 按学号、学期、课号核对学校认定结果。同课重复来源不重复记分，成绩冲突须核实后入库 |
| 4 不及格门数统计 | 累计摘要的 `failures` 行保留校方统计。重算先核定课程等价、补考覆盖和重修认定规则 |
| 5 成绩单摘要 | 累计摘要的 `transcript` 行，保留学分分类与四、六级分值 |
| 6 成绩单课程明细 | PDF 无课号时按规范课名精确匹配目录，无法匹配则在导入回执登记待核，不能凭行号编造课程号 |
| 7 批次管理 | 校方源批号、文件摘要、上传人、截止日期和行校验结果分层保存 |

### 课程号与课名对照

以下是[学业样例](../../data/academic/course_results.xlsx)的固定课程目录，初始编号取自[课程池](../../data/mock/profile_pools.json)的顺序。后续新增课程分配新号，调整课程池顺序不重编已有课号。对接校方时使用学校正式课号。

| 课程号 | 课程名称 | 课程号 | 课程名称 |
|---|---|---|---|
| MOCK_C001 | 数据结构 | MOCK_C006 | 算法设计与分析 |
| MOCK_C002 | 操作系统 | MOCK_C007 | Java 程序设计 |
| MOCK_C003 | 计算机网络 | MOCK_C008 | Python 数据分析 |
| MOCK_C004 | 数据库原理 | MOCK_C009 | 机器学习基础 |
| MOCK_C005 | 软件工程 | MOCK_C010 | 编译原理 |

### 容易导致结论错误的 6 个细节

1. **一课一号。** 先对源文件和已有目录进行双向校验。同号异名、同名异号均拒绝发布。导入时先登记课程，再写成绩、考勤和补修，三表仅保存 `course_id`，读取时联接 `school_course` 取得名称。不同学生或不同学期可以引用同一课程。成绩表对 `(batch_id, student_id, term, course_id)` 建唯一约束，来源行号只用于追溯。
2. **补修用类型区分。** 48 行补考重修按学生、学期、课程只有 44 组，加入 `record_type` 后为 48 组。次数是汇总值。多次考试按学校口径确定该学期认定成绩，逐次考试历史如需保存应另建考试明细。上游发来 `no_records` 时标记已确认无记录，不造空白课程。
3. **缺失和零分开。** 18 行考勤只覆盖 6 名学生，其余 14 人考勤未知。课程性质、学籍状态和毕业要求学分三列在各自样例中全空。旧 Mock 的 CET 分数 0 按未提供处理，证书从 `certificate_ids` 取值。SQL NULL 表示未采集，空数组表示已经确认没有项目或没有偏好。
4. **时间范围分开。** 学业截止日为 2026-11-16，鹏程和问典样例的业务基准日为 2026-05-01。张晨学海样例的 28 分是一个学期的已获学分。问典另造的累计 154 学分才可与 2022 级方案的 160 学分比较，差 6 学分，必修和毕业设计仍待核实。禁止混合两期数据。校历按现有代码规范化 `spring → 1`、`autumn → 2`，学校的跨年学期码另行映射。
5. **就业意向和毕业去向分开。** [就业表](../../data/就业.xlsx)有 95 个有名列、20 行，末尾空列忽略。按学号对齐，学校报送的行业、单位和职位类别放入 `graduate_outcome_fact`，报送代码与招聘字典分别管理。就业结果不能作为同一次推荐输入。历史案例只取毕业届别更早、申请日和去向观察日均不晚于基准日的记录。
6. **多套模拟数据隔离。** [问典样例](../../data/mock/wendian/README.md)中 2022 和 2023 级培养方案同文档不同版本；同标题个人资料按 owner 隔离。长风内置 preview 学生、学海 S001 系列、问典同名用例和主样例分别使用独立测试数据集。禁止仅按姓名合并，禁止从测试预期或旧版具名校友文件生成正式画像。

## 5. 其余业务表如何协作

| 模块 | 数据组织与关键边界 |
|---|---|
| 明鉴 | `student_private` 按敏感字段组分列，默认不采集。只有明确提交且有授权的个案补充进入 `counselor_student_note`。临时提问不写入学籍或个案表 |
| 学海与问典 | `academic_cumulative_summary` 保存累计事实。逻辑文档、版本、条款、条款关系和 `program_requirement` 分层。规则提取经人工核验后才能用作数值比较 |
| 鹏程 | `student_career_preference`、`student_experience_set` 和 `student_experience` 分别保存版本化意向、能力和明细。画像绑定同一学生的提交版本，`career_match_run` 固定匹配时间、画像、目录批次和规则版本 |
| 招聘与校友 | 沿用现有三张招聘表及[导入逻辑](../../Backend/pc/app/recruitment/seed.py)。岗位七类多值要求按每个取值一行。匿名案例的申请特征和后来去向分列。旧岗位会更新，需保留实际参与判断的条件快照，不能只存岗位 ID |
| 就业管理 | `employment_progress_event` 追加实习和签约变化。报送结果独立保存。模拟面试、活动预约和服务反馈在需求页标为后续扩展 |
| 烽火 | `rule_set_version` 保存规则集版本，`warning_record` 保存研判，`warning_decision_fact` 保存逐条命中和阈值，`warning_review` 保存人工确认。缺数据不视为未命中 |
| 心港 | `care_record` 为预留受限域。经授权的线索与随访内容单独保管。普通待办只留任务与时间，通用画像不带谈话正文 |
| 长风 | `work_task` 和 `task_followup` 跟踪人工工作。`chat_task` 仅记录调用过程。会话、轮次、涉及学生和引用分开，重复消息复用相同的会话内消息号 |

```mermaid
erDiagram
    student_enrollment ||--o{ student_profile_snapshot : "名册来源"
    student_career_preference o|--o{ student_profile_snapshot : "意向版本"
    student_experience_set ||--o{ student_experience : "项目与实习"
    student_experience_set o|--o{ student_profile_snapshot : "能力版本"
    student_profile_snapshot ||--o{ career_match_run : "共用画像"
    recruitment_company ||--o{ recruitment_job : "发布"
    recruitment_job ||--o{ recruitment_job_rule : "条件"
    knowledge_document ||--o{ knowledge_document_version : "适用版本"
    knowledge_document_version ||--o{ knowledge_clause : "原文"
    knowledge_clause ||--o{ program_requirement : "核验指标"
    warning_record ||--o{ warning_decision_fact : "逐条判定"
    warning_record ||--o| warning_review : "复核"
    warning_record o|--o{ work_task : "跟进"
    work_task ||--o{ task_followup : "回访"
    chat_session ||--o{ chat_turn : "轮次"
    chat_turn ||--o{ chat_subject : "授权复核"
    chat_turn ||--o{ chat_task : "调用"
    chat_task ||--o{ chat_evidence : "引用"
    knowledge_clause o|--o{ chat_evidence : "条款依据"
```

## 6. 接入顺序与发布条件

**第一步，导入和发布。** 只读取得学校交付物，约定名册和成绩等 7 份学业文件属于 `academic` 批次。其余 `career`、`knowledge`、`outcome` 各有业务截止日。按文件代号、源行号和稳定业务键登记回执。先导入账号、学号和校历，再装载名册及课程事实。核对清册完整、接收加拒绝加去重等于输入、关键错误为零、关联一致后置为 `ready`。

发布任务在同一事务锁定该数据集的新旧批次，检查新批次状态、基础版本与对账结果，旧版改为 `superseded`，新版改为 `active` 并设置发布时间。每一步核对受影响行数，任一步异常则整体回滚。增量先合并成完整批次。已发布快照不原地覆盖。回退只切换应用库版本，保留最新授权和撤销状态。唯一键只保证至多一个活动批次，文件完整性和原子切换需要导入服务执行。

**第二步，接入学海。** 在 [mysql_source.py](../../Backend/xh/app/data/mysql_source.py) 落实以下读取契约，并在 [dependencies.py](../../Backend/xh/app/data/dependencies.py) 选择数据源。目前该类仍未启用。真实数据模式不得回退到演示记录或合并 Mock 授权。

| 现有读取入口 | 数据库读取约定 |
|---|---|
| `resolve_student` | 在受控的当前主体范围内匹配活动名册。接口本身未传辅导员 ID，接入时应把可信主体绑定到本次请求或数据源实例 |
| `is_authorized` | 核对主体有效、角色可读、字段组匹配、学生授权有效且未撤回 |
| `get_facts` | 在一个一致性读事务中固定批次，按学生和学期读取成绩、考勤、学分、补修和摘要，保留来源及缺项 |
| `get_latest_facts` | 用校历取最近实际有事实的学期。缺指定学期不能把最近数据标成指定学期 |

**第三步，接入问典和鹏程。** 问典先过滤有效、已发布、共享或本人私有的版本，再按年级、专业和培养层次求交集。条款关系两端都要可见。版本按适用范围独立启停，`batch_id` 记录来源，不能用最新一批排除有效旧年级。鹏程使用同一个 `profile_id` 查询岗位和匿名历史案例，岗位先筛状态、发布日期和截止日期，再判断硬条件。未知必需证书归入待确认。学生、意向、经历、画像和案例采用版本追加；已有招聘表仍按原方式维护现值，批量更换目录需在事务内协调发布。

**第四步，按需迁移会话与预警。** 现有 [长风 SQLite](../../Backend/changfeng/store.py) 的 `position` 映射到 `turn_no`，保留会话内顺序和消息幂等性。过期清理时不把已结束的结果改为 SQL NULL，避免被误判为处理中。烽火的 [warnings 快照](../../Backend/xh/app/storage/warning_store.py) 拆成记录、判断和复核，规则草稿及发布历史保留各自版本。上线前核定无学生标识的请求如何去重，当前组合唯一键对含 NULL 的记录无法保证全局幂等。

### 上线前的权限边界

本方案包含权限数据结构和核对查询。**DDL 本身没有部署数据库账号、行列访问控制或加密服务。** 正式接入前应按[数仓要求](../应用数据库（数仓）设计文档.md)分离同步、发布、查询、个案维护、会话、审计和清理账号。只给业务账号授权受控视图或例程，在其中从可信连接上下文确定主体，按操作、资源、学生范围、资料归属与生效期检查。禁止业务账号直读受限底表，禁止用客户端提交的任意 actor_id 直接授权。连接归还时清理上下文。权限变更后重新校验旧会话、引用和聚合。

敏感列只是预留的密文容器，密钥管理和授权解密由经批准的服务承担。留存期限、小样本保护阈值及个人资料用途需单独核定。样例身份中的星号、学号前缀和预览令牌都不得作为正式授权。现有简历表有原文及旧学生标识，部署前单独核对访问范围、孤立学号和历史保留策略。

## 7. 验证记录

在无网络监听的 MySQL 9.6.0 临时实例中，单独执行 003 得到 18 张表，完整空库执行 001 至 004 得到 58 张表。对仓库内合成数据试装了关键字段，核对结果如下。

| 验证对象 | 结果 |
|---|---|
| 学业交付 | 7 份文件共 447 行，含 1 行批次说明、20 名学生、20 行摘要、320 行成绩、18 行考勤、20 行进度、48 行补修。10 个课号与 10 个课名一一对应，三张课程相关表全部关联成功 |
| 鹏程 | 20 份意向和画像、33 条项目及实习、90 条匿名案例、67 个标准字典条目。现有招聘导入器运行两次后仍为 12 家企业、36 个岗位、278 条条件 |
| 问典 | 3 个逻辑文档、4 个版本和 10 条条款。按固定样例授权范围查询，两位辅导员分别看到 2 名学生和 3 个制度版本 |
| 去向 | 20 条报送样例按学号关联，未把家庭及联系人原文导入测试库 |
| 负例 | 重复活动批次、同会话第二条待处理消息、跨学生绑定经历、私有文档无所有人、成绩摘要引用未知学生，5 项均被数据库拒绝 |
| 课程约束 | 另验证了同号异名、同名异号、重复认定成绩和未知课号，4 项均被拒绝 |
| 核对 SQL | Q1 至 Q7 未发现样例异常，Q8 确认 20 人中只有 6 人有考勤，Q9 和 Q10 核对样例授权过滤 |

这些检查验证表结构、选定字段及查询逻辑。未切换正在运行的服务，未实施生产数据同步，也未完成正式角色越权、撤权、备份恢复和并发验收。完整验收参照[数仓数据质量与验收标准](../数仓数据质量与验收标准.md)。

