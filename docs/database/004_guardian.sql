-- 西理长风 V1 扩展。先执行 003_academic.sql。制度与招聘资料由外部知识库维护。
-- 不创建账号，不选库，不改变已有表。时间按北京时间写入。
SET NAMES utf8mb4;
SET time_zone = '+08:00';

-- 明鉴受限信息与学海累计口径
CREATE TABLE student_private (
    student_id VARCHAR(32) NOT NULL,
    identity_cipher BLOB COMMENT '批准后按字段清单封装证件及个人属性密文',
    contact_cipher BLOB COMMENT '联系方式密文', family_cipher BLOB COMMENT '家庭与紧急联系人密文',
    residence_cipher BLOB COMMENT '宿舍或走读信息密文',
    aid_cipher BLOB COMMENT '经批准的困难生信息密文',
    key_ref VARCHAR(128) NOT NULL COMMENT '受管密钥引用，不保存密钥',
    PRIMARY KEY (student_id),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='受限扩展，按授权保存，不进入通用画像';

CREATE TABLE academic_cumulative_summary (
    student_id VARCHAR(32) NOT NULL,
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
    PRIMARY KEY (student_id,summary_kind,data_as_of),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='每名学生按摘要类别和统计截止日保留累计值';

-- 鹏程。求职画像、毕业去向和匿名案例留在业务库，外部企业编号仅用于引用。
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
    submitted_by VARCHAR(64), submitted_at DATETIME(3) NOT NULL,
    state ENUM('draft','effective','withdrawn') NOT NULL,
    UNIQUE KEY uq_preference_revision (student_id,revision),
    UNIQUE KEY uq_preference_student (student_id,preference_id),
    UNIQUE KEY uq_preference_source (source_kind,source_record_id,revision),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id),
    FOREIGN KEY (submitted_by) REFERENCES app_actor(actor_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='意向版本，SQL NULL 未采集，空数组已确认无偏好';

CREATE TABLE student_experience_set (
    set_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    student_id VARCHAR(32) NOT NULL, revision INT UNSIGNED NOT NULL,
    skill_ids JSON, certificate_ids JSON, awards JSON,
    projects_known BOOLEAN NOT NULL, internships_known BOOLEAN NOT NULL,
    source_kind VARCHAR(32) NOT NULL, source_record_id VARCHAR(128) NOT NULL,
    submitted_by VARCHAR(64), submitted_at DATETIME(3) NOT NULL,
    state ENUM('draft','effective','withdrawn') NOT NULL,
    UNIQUE KEY uq_set_revision (student_id,revision),
    UNIQUE KEY uq_set_student (student_id,set_id),
    UNIQUE KEY uq_set_source (source_kind,source_record_id,revision),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id),
    FOREIGN KEY (submitted_by) REFERENCES app_actor(actor_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='同次提交的技能、证书、获奖及经历完整性';

CREATE TABLE student_experience (
    set_id BIGINT UNSIGNED NOT NULL, kind ENUM('project','internship') NOT NULL,
    seq SMALLINT UNSIGNED NOT NULL, title VARCHAR(191) NOT NULL, organization VARCHAR(191),
    company_id VARCHAR(64) COMMENT '知识库企业标识，可空', start_month CHAR(7), end_month CHAR(7),
    tags JSON, skill_ids JSON, bullets JSON COMMENT '按顺序保存 text 及 source',
    PRIMARY KEY (set_id,kind,seq),
    FOREIGN KEY (set_id) REFERENCES student_experience_set(set_id),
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
    enrollment_effective_from DATETIME NOT NULL COMMENT '画像采用的学籍记录生效时间',
    preference_id BIGINT UNSIGNED, set_id BIGINT UNSIGNED,
    data_as_of DATE NOT NULL, taxonomy_version VARCHAR(32) NOT NULL,
    gpa DECIMAL(6,3) COMMENT '求职时绩点，不能使用晚于基准日的学期成绩',
    course_snapshot JSON COMMENT '无学期的简历课程快照，含 name、credit、score',
    exam_snapshot JSON COMMENT '源排名和考试展示值，不用于推断证书',
    field_sources JSON NOT NULL, missing_fields JSON NOT NULL,
    generated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    UNIQUE KEY uq_student_profile (student_id,profile_version),
    KEY ix_profile_as_of (student_id,data_as_of,generated_at),
    FOREIGN KEY (student_id,enrollment_effective_from) REFERENCES student_enrollment(student_id,effective_from),
    CHECK (DATE(enrollment_effective_from)<=data_as_of),
    FOREIGN KEY (student_id,preference_id) REFERENCES student_career_preference(student_id,preference_id),
    FOREIGN KEY (student_id,set_id) REFERENCES student_experience_set(student_id,set_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='可追溯画像，同一次岗位与案例匹配共用 profile_id';

CREATE TABLE alumni_case (
    case_id VARCHAR(64) PRIMARY KEY,
    graduation_year SMALLINT UNSIGNED NOT NULL, school VARCHAR(128), college VARCHAR(128),
    major_id VARCHAR(64), degree_id VARCHAR(32), profile_as_of DATE NOT NULL, gpa DECIMAL(6,3),
    skill_ids JSON, certificate_ids JSON, project_tags JSON, internship_tags JSON,
    outcome_type ENUM('employment','internship','further_study') NOT NULL,
    role_id VARCHAR(64), job_title VARCHAR(191), company_id VARCHAR(64) COMMENT '知识库企业标识，可空',
    organization VARCHAR(191), city_id VARCHAR(64), observed_on DATE NOT NULL,
    study_degree_id VARCHAR(32), study_field VARCHAR(128),
    source_kind VARCHAR(32) NOT NULL, source_record_id VARCHAR(128) NOT NULL,
    KEY ix_case_match (major_id,graduation_year,observed_on),
    KEY ix_case_role (role_id,graduation_year),
    CHECK (observed_on>=profile_as_of)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='脱敏历史案例，申请时信息与后来观察的去向分列，不回链学号';

CREATE TABLE graduate_outcome_fact (
    student_id VARCHAR(32) NOT NULL,
    graduation_year SMALLINT UNSIGNED NOT NULL, destination_code VARCHAR(32), destination_name VARCHAR(128),
    organization_code VARCHAR(48), organization_name VARCHAR(191),
    organization_type_code VARCHAR(32), organization_type VARCHAR(128),
    industry_code VARCHAR(32), industry_name VARCHAR(128),
    location_code VARCHAR(32), location_name VARCHAR(128),
    occupation_code VARCHAR(32), occupation_name VARCHAR(128),
    study_school VARCHAR(255), study_country VARCHAR(128), study_major VARCHAR(191),
    study_major_foreign VARCHAR(255), study_degree VARCHAR(64),
    reporting_method VARCHAR(64), source_updated_at DATETIME,
    PRIMARY KEY (student_id,graduation_year),
    KEY ix_destination (graduation_year,destination_code,location_code),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='每名学生每届一条学校报送的毕业去向';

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
    rule_version VARCHAR(64) NOT NULL,
    as_of_date DATE NOT NULL, result_refs JSON NOT NULL COMMENT '知识库岗位标识与版本、案例编号、匹配依据及待确认项',
    PRIMARY KEY (request_id,profile_id),
    FOREIGN KEY (profile_id) REFERENCES student_profile_snapshot(profile_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='每次推荐按画像留存判断依据与岗位版本';

-- 学海问题信号、烽火预警、心港关怀与待办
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
    student_id VARCHAR(32), term VARCHAR(32),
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

-- 长风。会话版本和单个处理中请求沿用现有 SQLite 语义。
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
    source_type VARCHAR(48) NOT NULL,
    source_ref VARCHAR(512) NOT NULL COMMENT '业务记录引用或含资源编号及版本的知识库引用',
    evidence_id VARCHAR(120) COMMENT '知识库证据标识，可空', locator VARCHAR(191),
    PRIMARY KEY (request_id,task_id,seq),
    FOREIGN KEY (request_id,task_id) REFERENCES chat_task(request_id,task_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='问答引用的业务记录或知识库证据，展示时重新校验';

CREATE TABLE metric_snapshot (
    metric_code VARCHAR(64) NOT NULL, definition_version VARCHAR(64) NOT NULL,
    as_of_date DATE NOT NULL,
    group_key VARCHAR(128) NOT NULL COMMENT '已核准的统计分组标识',
    numerator DECIMAL(20,4), denominator DECIMAL(20,4), unknown_count INT UNSIGNED NOT NULL DEFAULT 0,
    definition_json JSON NOT NULL COMMENT '口径、时间范围、去重、未知项与小样本处理',
    PRIMARY KEY (metric_code,definition_version,as_of_date,group_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='统计快照，发布前按当前授权范围复核';
