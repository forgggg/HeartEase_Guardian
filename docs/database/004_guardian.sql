-- 西理长风 V1 扩展。须先在同一应用库执行鹏程的 001_schema.sql、002_recruitment.sql 和 003_academic.sql。
-- 不创建账号，不选库，不改变已有表。时间按北京时间写入。
SET NAMES utf8mb4;
SET time_zone = '+08:00';

-- 明鉴受限信息与学海累计口径
CREATE TABLE student_private (
    batch_id BIGINT UNSIGNED NOT NULL, student_id VARCHAR(32) NOT NULL,
    identity_cipher BLOB COMMENT '批准后按字段清单封装证件及个人属性密文',
    contact_cipher BLOB COMMENT '联系方式密文', family_cipher BLOB COMMENT '家庭与紧急联系人密文',
    residence_cipher BLOB COMMENT '宿舍或走读信息密文',
    aid_cipher BLOB COMMENT '经批准的困难生信息密文',
    key_ref VARCHAR(128) NOT NULL COMMENT '受管密钥引用，不保存密钥',
    PRIMARY KEY (batch_id,student_id),
    FOREIGN KEY (batch_id,student_id) REFERENCES student_enrollment(batch_id,student_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='受限扩展，默认不导入，不进入通用画像';

CREATE TABLE academic_cumulative_summary (
    batch_id BIGINT UNSIGNED NOT NULL, student_id VARCHAR(32) NOT NULL,
    summary_kind ENUM('academic','failures','transcript','graduation') NOT NULL,
    data_as_of DATE NOT NULL, source_ref VARCHAR(255) NOT NULL,
    course_count INT UNSIGNED, attempted_credits DECIMAL(8,2),
    total_earned_credits DECIMAL(8,2) COMMENT '培养方案累计值，不能按学期直接相加',
    unearned_credits DECIMAL(8,2), failed_count INT UNSIGNED,
    missing_required DECIMAL(8,2), missing_college_elective DECIMAL(8,2),
    missing_school_elective DECIMAL(8,2), missing_other DECIMAL(8,2),
    earned_required DECIMAL(8,2), earned_college_elective DECIMAL(8,2),
    earned_school_elective DECIMAL(8,2), earned_practice DECIMAL(8,2),
    weighted_score DECIMAL(7,3), gpa DECIMAL(6,3), rank_text VARCHAR(48),
    cet4 SMALLINT UNSIGNED, cet6 SMALLINT UNSIGNED, teaching_college VARCHAR(128),
    required_courses_status VARCHAR(32), thesis_status VARCHAR(32),
    PRIMARY KEY (batch_id,student_id,summary_kind),
    FOREIGN KEY (batch_id) REFERENCES school_import_batch(batch_id),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='累计摘要，学业汇总、不及格统计、成绩单和毕业进度按来源分行';

-- 04 问典。可见性归属逻辑文档，标题与适用范围属于版本。
CREATE TABLE knowledge_document (
    document_id VARCHAR(96) PRIMARY KEY, visibility ENUM('school_shared','owner_private') NOT NULL,
    owner_id VARCHAR(64), enabled BOOLEAN NOT NULL DEFAULT TRUE,
    KEY ix_doc_owner (visibility,owner_id,enabled),
    FOREIGN KEY (owner_id) REFERENCES app_actor(actor_id),
    CHECK ((visibility='owner_private' AND owner_id IS NOT NULL) OR
           (visibility='school_shared' AND owner_id IS NULL))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='逻辑制度或个人资料，标题相同不合并';

CREATE TABLE knowledge_document_version (
    version_id VARCHAR(96) PRIMARY KEY, document_id VARCHAR(96) NOT NULL,
    batch_id BIGINT UNSIGNED NOT NULL, title VARCHAR(255) NOT NULL, topic VARCHAR(80) NOT NULL,
    status ENUM('draft','active','inactive','retired') NOT NULL,
    published_on DATE, effective_on DATE, expires_on DATE COMMENT '含截止日',
    major_id VARCHAR(64), cohort SMALLINT UNSIGNED, program_type VARCHAR(48),
    college_id VARCHAR(64), award_year SMALLINT UNSIGNED, award_type VARCHAR(80),
    other_conditions JSON, source_path VARCHAR(512) NOT NULL,
    KEY ix_doc_version (document_id,status),
    KEY ix_doc_match (topic,status,major_id,cohort,program_type,effective_on),
    FOREIGN KEY (document_id) REFERENCES knowledge_document(document_id),
    FOREIGN KEY (batch_id) REFERENCES school_import_batch(batch_id),
    CHECK (effective_on IS NULL OR expires_on IS NULL OR effective_on<=expires_on),
    CHECK (status<>'active' OR (published_on IS NOT NULL AND effective_on IS NOT NULL))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='版本与适用条件，不同入学年级可同时有效';

CREATE TABLE knowledge_clause (
    evidence_id VARCHAR(120) PRIMARY KEY, version_id VARCHAR(96) NOT NULL,
    locator VARCHAR(191) NOT NULL, quote_text TEXT NOT NULL, source_ref VARCHAR(512) NOT NULL,
    page_no INT UNSIGNED, UNIQUE KEY uq_clause_ref (version_id,source_ref),
    FOREIGN KEY (version_id) REFERENCES knowledge_document_version(version_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='制度原文及可复核的条款位置';

CREATE TABLE knowledge_relation (
    evidence_id VARCHAR(120) NOT NULL, relation_type VARCHAR(48) NOT NULL,
    related_evidence_id VARCHAR(120) NOT NULL,
    PRIMARY KEY (evidence_id,relation_type,related_evidence_id),
    FOREIGN KEY (evidence_id) REFERENCES knowledge_clause(evidence_id),
    FOREIGN KEY (related_evidence_id) REFERENCES knowledge_clause(evidence_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='条款引用、修订或冲突关系，读取时双端复核';

CREATE TABLE program_requirement (
    evidence_id VARCHAR(120) NOT NULL,
    metric_code VARCHAR(64) NOT NULL COMMENT 'total_credits、required_credits、practice_credits、thesis 等',
    comparator ENUM('>=','=','passed') NOT NULL, threshold_value DECIMAL(8,2),
    verified_by VARCHAR(64) NOT NULL, verified_at DATETIME(3) NOT NULL,
    PRIMARY KEY (evidence_id,metric_code),
    FOREIGN KEY (evidence_id) REFERENCES knowledge_clause(evidence_id),
    FOREIGN KEY (verified_by) REFERENCES app_actor(actor_id),
    CHECK ((comparator='passed' AND threshold_value IS NULL) OR
           (comparator<>'passed' AND threshold_value IS NOT NULL))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='人工核验后的培养指标，按条款追溯';

-- 05 鹏程。复用已有简历与招聘十表；求职时画像、真实去向与匿名案例分开。
CREATE TABLE taxonomy_entry (
    taxonomy_version VARCHAR(32) NOT NULL, category VARCHAR(48) NOT NULL,
    code VARCHAR(64) NOT NULL, display_name VARCHAR(128) NOT NULL, aliases JSON NOT NULL,
    PRIMARY KEY (taxonomy_version,category,code),
    KEY ix_taxonomy_name (category,display_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='岗位、技能、证书、城市、经历标签、专业、学历和行业';

CREATE TABLE student_career_preference (
    preference_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    student_id VARCHAR(32) NOT NULL, revision INT UNSIGNED NOT NULL,
    career_path VARCHAR(48), role_ids JSON, city_ids JSON, city_restriction BOOLEAN, industry_ids JSON,
    source_kind VARCHAR(32) NOT NULL, source_record_id VARCHAR(128) NOT NULL,
    batch_id BIGINT UNSIGNED, submitted_by VARCHAR(64), submitted_at DATETIME(3) NOT NULL,
    state ENUM('draft','effective','withdrawn') NOT NULL,
    UNIQUE KEY uq_preference_revision (student_id,revision),
    UNIQUE KEY uq_preference_student (student_id,preference_id),
    UNIQUE KEY uq_preference_source (source_kind,source_record_id,revision),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id),
    FOREIGN KEY (batch_id) REFERENCES school_import_batch(batch_id),
    FOREIGN KEY (submitted_by) REFERENCES app_actor(actor_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='意向版本，SQL NULL 未采集，空数组已确认无偏好';

CREATE TABLE student_experience_set (
    set_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    student_id VARCHAR(32) NOT NULL, revision INT UNSIGNED NOT NULL,
    skill_ids JSON, certificate_ids JSON, awards JSON,
    projects_known BOOLEAN NOT NULL, internships_known BOOLEAN NOT NULL,
    source_kind VARCHAR(32) NOT NULL, source_record_id VARCHAR(128) NOT NULL,
    batch_id BIGINT UNSIGNED, submitted_by VARCHAR(64), submitted_at DATETIME(3) NOT NULL,
    state ENUM('draft','effective','withdrawn') NOT NULL,
    UNIQUE KEY uq_set_revision (student_id,revision),
    UNIQUE KEY uq_set_student (student_id,set_id),
    UNIQUE KEY uq_set_source (source_kind,source_record_id,revision),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id),
    FOREIGN KEY (batch_id) REFERENCES school_import_batch(batch_id),
    FOREIGN KEY (submitted_by) REFERENCES app_actor(actor_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='同次提交的技能、证书、获奖及经历完整性';

CREATE TABLE student_experience (
    set_id BIGINT UNSIGNED NOT NULL, kind ENUM('project','internship') NOT NULL,
    seq SMALLINT UNSIGNED NOT NULL, title VARCHAR(191) NOT NULL, organization VARCHAR(191),
    company_id VARCHAR(64), start_month CHAR(7), end_month CHAR(7),
    tags JSON, skill_ids JSON, bullets JSON COMMENT '按顺序保存 text 及 source',
    PRIMARY KEY (set_id,kind,seq),
    FOREIGN KEY (set_id) REFERENCES student_experience_set(set_id),
    FOREIGN KEY (company_id) REFERENCES recruitment_company(company_id),
    CHECK (end_month IS NULL OR start_month IS NULL OR end_month>=start_month)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='项目与实习明细，月份保留到月';

CREATE TABLE counselor_student_note (
    note_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY, actor_id VARCHAR(64) NOT NULL,
    student_id VARCHAR(32) NOT NULL, operation_id VARCHAR(64) NOT NULL,
    revision INT UNSIGNED NOT NULL, state ENUM('effective','withdrawn') NOT NULL,
    note_cipher BLOB NOT NULL, created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    UNIQUE KEY uq_case_note (actor_id,operation_id,revision),
    FOREIGN KEY (actor_id) REFERENCES app_actor(actor_id),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='辅导员明确提交的补充记录，临时上下文不写入';

CREATE TABLE student_profile_snapshot (
    profile_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    student_id VARCHAR(32) NOT NULL, profile_version VARCHAR(64) NOT NULL,
    enrollment_batch_id BIGINT UNSIGNED NOT NULL, academic_batch_id BIGINT UNSIGNED,
    preference_id BIGINT UNSIGNED, set_id BIGINT UNSIGNED,
    data_as_of DATE NOT NULL, taxonomy_version VARCHAR(32) NOT NULL,
    gpa DECIMAL(6,3) COMMENT '求职时绩点，不能使用晚于基准日的学期成绩',
    course_snapshot JSON COMMENT '无学期的简历课程快照，含 name、credit、score',
    exam_snapshot JSON COMMENT '源排名和考试展示值，不用于推断证书',
    field_sources JSON NOT NULL, missing_fields JSON NOT NULL,
    generated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    UNIQUE KEY uq_student_profile (student_id,profile_version),
    KEY ix_profile_as_of (student_id,data_as_of,generated_at),
    FOREIGN KEY (enrollment_batch_id,student_id) REFERENCES student_enrollment(batch_id,student_id),
    FOREIGN KEY (academic_batch_id) REFERENCES school_import_batch(batch_id),
    FOREIGN KEY (student_id,preference_id) REFERENCES student_career_preference(student_id,preference_id),
    FOREIGN KEY (student_id,set_id) REFERENCES student_experience_set(student_id,set_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='可追溯画像，同一次岗位与案例匹配共用 profile_id';

CREATE TABLE alumni_case (
    case_id VARCHAR(64) PRIMARY KEY, batch_id BIGINT UNSIGNED NOT NULL,
    graduation_year SMALLINT UNSIGNED NOT NULL, school VARCHAR(128), college VARCHAR(128),
    major_id VARCHAR(64), degree_id VARCHAR(32), profile_as_of DATE NOT NULL, gpa DECIMAL(6,3),
    skill_ids JSON, certificate_ids JSON, project_tags JSON, internship_tags JSON,
    outcome_type ENUM('employment','internship','further_study') NOT NULL,
    role_id VARCHAR(64), job_title VARCHAR(191), company_id VARCHAR(64),
    organization VARCHAR(191), city_id VARCHAR(64), observed_on DATE NOT NULL,
    study_degree_id VARCHAR(32), study_field VARCHAR(128),
    source_kind VARCHAR(32) NOT NULL, source_record_id VARCHAR(128) NOT NULL,
    KEY ix_case_match (major_id,graduation_year,observed_on),
    KEY ix_case_role (role_id,graduation_year),
    FOREIGN KEY (batch_id) REFERENCES school_import_batch(batch_id),
    FOREIGN KEY (company_id) REFERENCES recruitment_company(company_id),
    CHECK (observed_on>=profile_as_of)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='脱敏历史案例，申请时信息与后来观察的去向分列，不回链学号';

CREATE TABLE graduate_outcome_fact (
    batch_id BIGINT UNSIGNED NOT NULL, student_id VARCHAR(32) NOT NULL,
    graduation_year SMALLINT UNSIGNED NOT NULL, destination_code VARCHAR(32), destination_name VARCHAR(128),
    organization_code VARCHAR(48), organization_name VARCHAR(191),
    organization_type_code VARCHAR(32), organization_type VARCHAR(128),
    industry_code VARCHAR(32), industry_name VARCHAR(128),
    location_code VARCHAR(32), location_name VARCHAR(128),
    occupation_code VARCHAR(32), occupation_name VARCHAR(128),
    study_school VARCHAR(255), study_country VARCHAR(128), study_major VARCHAR(191),
    study_major_foreign VARCHAR(255), study_degree VARCHAR(64),
    reporting_method VARCHAR(64), source_updated_at DATETIME,
    PRIMARY KEY (batch_id,student_id,graduation_year),
    KEY ix_destination (batch_id,graduation_year,destination_code,location_code),
    FOREIGN KEY (batch_id) REFERENCES school_import_batch(batch_id),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='学校毕业去向报送快照，不能直接用于预测同届学生';

CREATE TABLE employment_progress_event (
    event_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY, student_id VARCHAR(32) NOT NULL,
    actor_id VARCHAR(64) NOT NULL, operation_id VARCHAR(64) NOT NULL, stage VARCHAR(48) NOT NULL,
    occurred_at DATETIME(3) NOT NULL, evidence_ref VARCHAR(255),
    UNIQUE KEY uq_employment_event (actor_id,operation_id), KEY ix_employment_time (student_id,occurred_at),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id),
    FOREIGN KEY (actor_id) REFERENCES app_actor(actor_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='实习、签约、变更等业务事件时间线，不覆盖学校报送结果';

CREATE TABLE career_match_run (
    request_id VARCHAR(64) NOT NULL, profile_id BIGINT UNSIGNED NOT NULL,
    rule_version VARCHAR(64) NOT NULL, catalog_batch_id BIGINT UNSIGNED NOT NULL,
    as_of_date DATE NOT NULL, result_refs JSON NOT NULL COMMENT '岗位和案例标识、证据快照、分项与待确认原因',
    PRIMARY KEY (request_id,profile_id),
    FOREIGN KEY (profile_id) REFERENCES student_profile_snapshot(profile_id),
    FOREIGN KEY (catalog_batch_id) REFERENCES school_import_batch(batch_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='每次推荐按画像留存决策依据，岗位现表更新后不反推旧值';

-- 06 学海问题信号、烽火预警、心港关怀与待办
CREATE TABLE rule_set_version (
    ruleset_id VARCHAR(80) NOT NULL, version_code VARCHAR(64) NOT NULL,
    state ENUM('draft','published','retired') NOT NULL,
    effective_from DATETIME, definition_json JSON NOT NULL COMMENT '规则原始定义、阈值、权重、适用学期及制度出处',
    draft_id VARCHAR(96) UNIQUE, published_by VARCHAR(64), published_at DATETIME(3),
    PRIMARY KEY (ruleset_id,version_code),
    FOREIGN KEY (published_by) REFERENCES app_actor(actor_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='学业信号、预警、匹配或简历规则版本，发布后内容不可覆盖';

CREATE TABLE warning_record (
    record_id VARCHAR(96) PRIMARY KEY, request_id VARCHAR(64) NOT NULL,
    student_id VARCHAR(32), term VARCHAR(32), batch_id BIGINT UNSIGNED,
    warning_type VARCHAR(64) NOT NULL, checked_by VARCHAR(64) NOT NULL,
    warning_level ENUM('none','low','medium','high','critical','unknown') NOT NULL,
    status ENUM('hit','miss','insufficient_data','unavailable','skipped') NOT NULL,
    triggered BOOLEAN, reason TEXT, requires_human_review BOOLEAN NOT NULL DEFAULT TRUE,
    ruleset_id VARCHAR(80), ruleset_version VARCHAR(64),
    created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    UNIQUE KEY uq_warning_request (request_id,student_id,warning_type),
    UNIQUE KEY uq_warning_student (record_id,student_id),
    KEY ix_warning_student (student_id,created_at), KEY ix_warning_queue (status,warning_level,created_at),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id),
    FOREIGN KEY (term) REFERENCES academic_term(term),
    FOREIGN KEY (batch_id) REFERENCES school_import_batch(batch_id),
    FOREIGN KEY (ruleset_id,ruleset_version) REFERENCES rule_set_version(ruleset_id,version_code),
    CHECK ((ruleset_id IS NULL) = (ruleset_version IS NULL)),
    CHECK ((status='hit' AND triggered IS TRUE) OR (status='miss' AND triggered IS FALSE)
        OR (status IN ('insufficient_data','unavailable','skipped') AND triggered IS NULL))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='一次风险评估，保留未命中、信息不足及无法评估';

CREATE TABLE warning_decision_fact (
    record_id VARCHAR(96) NOT NULL, rule_id VARCHAR(96) NOT NULL, rule_version VARCHAR(64) NOT NULL,
    field_code VARCHAR(80) NOT NULL, comparator VARCHAR(8) NOT NULL,
    threshold_value DECIMAL(16,6) NOT NULL, actual_value DECIMAL(16,6),
    decision ENUM('hit','miss','insufficient_data') NOT NULL, evidence_refs JSON,
    PRIMARY KEY (record_id,rule_id), FOREIGN KEY (record_id) REFERENCES warning_record(record_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='一条规则一次判断，保留原始阈值和实际值';

CREATE TABLE warning_review (
    record_id VARCHAR(96) PRIMARY KEY, counselor_id VARCHAR(64) NOT NULL,
    outcome ENUM('confirmed','rejected') NOT NULL, note_cipher BLOB,
    reviewed_at DATETIME(3) NOT NULL,
    FOREIGN KEY (record_id) REFERENCES warning_record(record_id),
    FOREIGN KEY (counselor_id) REFERENCES app_actor(actor_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='人工确认结果，与自动判断分开，复核幂等';

CREATE TABLE work_task (
    task_id VARCHAR(96) PRIMARY KEY, student_id VARCHAR(32), record_id VARCHAR(96),
    assignee_id VARCHAR(64) NOT NULL, source_ref VARCHAR(191) NOT NULL, task_type VARCHAR(48) NOT NULL,
    title VARCHAR(191) NOT NULL COMMENT '仅保存非敏感待办标题',
    status ENUM('pending','in_progress','done','cancelled') NOT NULL,
    due_at DATETIME(3), created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    completed_at DATETIME(3), revision INT UNSIGNED NOT NULL DEFAULT 1,
    KEY ix_my_tasks (assignee_id,status,due_at),
    FOREIGN KEY (assignee_id) REFERENCES app_actor(actor_id),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id),
    FOREIGN KEY (record_id,student_id) REFERENCES warning_record(record_id,student_id),
    CHECK (record_id IS NULL OR student_id IS NOT NULL),
    CHECK (status<>'done' OR completed_at IS NOT NULL)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='辅导员工作待办，可独立创建或关联预警';

CREATE TABLE task_followup (
    followup_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    task_id VARCHAR(96) NOT NULL, actor_id VARCHAR(64) NOT NULL, action_code VARCHAR(48) NOT NULL,
    occurred_at DATETIME(3) NOT NULL, next_due_at DATETIME(3), outcome_code VARCHAR(48),
    evidence_ref VARCHAR(255), KEY ix_followup (task_id,occurred_at),
    FOREIGN KEY (task_id) REFERENCES work_task(task_id),
    FOREIGN KEY (actor_id) REFERENCES app_actor(actor_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='任务进展、回访与复盘时间线';

CREATE TABLE care_record (
    care_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY, student_id VARCHAR(32) NOT NULL,
    actor_id VARCHAR(64) NOT NULL, occurred_at DATETIME(3) NOT NULL,
    record_kind VARCHAR(48) NOT NULL COMMENT '线索、谈话或随访等',
    source_ref VARCHAR(191) NOT NULL, detail_cipher MEDIUMBLOB NOT NULL,
    key_ref VARCHAR(128) NOT NULL, review_state VARCHAR(32) NOT NULL, next_due_at DATETIME(3),
    KEY ix_care_student (student_id,occurred_at),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id),
    FOREIGN KEY (actor_id) REFERENCES app_actor(actor_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='心港受限记录，仅在单独获权后启用，正文不进普通画像或待办';

-- 07 长风。会话版本和单个处理中请求沿用现有 SQLite 语义。
CREATE TABLE chat_session (
    id VARCHAR(64) PRIMARY KEY, owner_id VARCHAR(64) NOT NULL,
    version INT UNSIGNED NOT NULL DEFAULT 0, state_json JSON NOT NULL,
    updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
    KEY ix_session_owner (owner_id,updated_at), FOREIGN KEY (owner_id) REFERENCES app_actor(actor_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='辅导员会话及多轮状态';

CREATE TABLE chat_turn (
    turn_no BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    session_id VARCHAR(64) NOT NULL, client_message_id VARCHAR(96) NOT NULL,
    request_id VARCHAR(64) NOT NULL UNIQUE, fingerprint VARCHAR(128) NOT NULL,
    version INT UNSIGNED NOT NULL, deadline DATETIME(3) NOT NULL,
    result_json JSON COMMENT '已审核发布结果或终止状态，SQL NULL 只表示处理中',
    published_at DATETIME(3),
    pending_session VARCHAR(64) GENERATED ALWAYS AS (IF(result_json IS NULL,session_id,NULL)) STORED,
    UNIQUE KEY uq_turn_client (session_id,client_message_id),
    UNIQUE KEY uq_pending (pending_session), KEY ix_chat_history (session_id,turn_no),
    KEY ix_chat_expiry (published_at), FOREIGN KEY (session_id) REFERENCES chat_session(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='一轮对话，消息幂等，同一会话最多一条处理中记录';

CREATE TABLE chat_subject (
    request_id VARCHAR(64) NOT NULL, student_id VARCHAR(32) NOT NULL,
    PRIMARY KEY (request_id,student_id),
    FOREIGN KEY (request_id) REFERENCES chat_turn(request_id),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='一轮可涉及多个学生，回放时逐一核验授权';

CREATE TABLE chat_task (
    request_id VARCHAR(64) NOT NULL, task_id VARCHAR(96) NOT NULL, agent VARCHAR(32) NOT NULL,
    intent VARCHAR(64) NOT NULL, status VARCHAR(32) NOT NULL, duration_ms DECIMAL(12,3),
    PRIMARY KEY (request_id,task_id), FOREIGN KEY (request_id) REFERENCES chat_turn(request_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='长风拆解出的调用任务，区别于辅导员待办';

CREATE TABLE chat_evidence (
    request_id VARCHAR(64) NOT NULL, task_id VARCHAR(96) NOT NULL, seq SMALLINT UNSIGNED NOT NULL,
    source_type VARCHAR(48) NOT NULL, source_ref VARCHAR(512) NOT NULL,
    evidence_id VARCHAR(120), batch_id BIGINT UNSIGNED, locator VARCHAR(191),
    PRIMARY KEY (request_id,task_id,seq),
    FOREIGN KEY (request_id,task_id) REFERENCES chat_task(request_id,task_id),
    FOREIGN KEY (evidence_id) REFERENCES knowledge_clause(evidence_id),
    FOREIGN KEY (batch_id) REFERENCES school_import_batch(batch_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='问答引用及其批次或条款，展示时重新校验';

CREATE TABLE metric_snapshot (
    metric_code VARCHAR(64) NOT NULL, definition_version VARCHAR(64) NOT NULL,
    batch_id BIGINT UNSIGNED NOT NULL, as_of_date DATE NOT NULL,
    group_key VARCHAR(128) NOT NULL COMMENT '已核准的统计分组标识',
    numerator DECIMAL(20,4), denominator DECIMAL(20,4), unknown_count INT UNSIGNED NOT NULL DEFAULT 0,
    definition_json JSON NOT NULL COMMENT '口径、时间范围、去重、未知项与小样本处理',
    PRIMARY KEY (metric_code,definition_version,batch_id,as_of_date,group_key),
    FOREIGN KEY (batch_id) REFERENCES school_import_batch(batch_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='统计快照，发布前按当前授权范围复核';
