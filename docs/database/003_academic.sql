-- 西理长风 V1 首批学业与权限表，可在空的应用测试库独立执行一次。
-- 不创建账号，不选库，不改变已有表。时间按北京时间写入。
SET NAMES utf8mb4;
SET time_zone = '+08:00';

-- 01 交付批次。一个数据集可以由多个文件组成，完整快照才可切换为 active。
CREATE TABLE school_import_batch (
    batch_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    dataset VARCHAR(48) NOT NULL COMMENT '独立发布单元，如 academic、career、outcome、knowledge',
    source_batch_key VARCHAR(128) NOT NULL COMMENT '源批号或稳定交付标识，重试复用',
    dataset_version VARCHAR(64) NOT NULL COMMENT '数据版本，不用生成时间替代截止日期',
    schema_version VARCHAR(32) NOT NULL COMMENT '输入格式版本',
    source_kind VARCHAR(32) NOT NULL COMMENT 'school、mock、manual 等',
    data_as_of DATETIME NOT NULL COMMENT '业务统计截止时间',
    generated_at DATETIME COMMENT '文件生成时间',
    applicable_term VARCHAR(32) COMMENT '多学期批次可空，明细保留实际学期',
    load_mode ENUM('full','delta') NOT NULL DEFAULT 'full',
    base_batch_id BIGINT UNSIGNED COMMENT '增量的基础版本，发布前需物化完整快照',
    status ENUM('validating','ready','active','superseded','failed','rolled_back') NOT NULL DEFAULT 'validating',
    active_dataset VARCHAR(48) GENERATED ALWAYS AS (CASE WHEN status='active' THEN dataset END) STORED,
    uploaded_by VARCHAR(64) NOT NULL COMMENT '同步服务或上传人',
    manifest JSON COMMENT '交付清册、预计行数、合成标识、说明',
    validation_summary JSON COMMENT '差异摘要和拒绝码，不写原文',
    created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    published_at DATETIME(3),
    UNIQUE KEY uq_delivery (dataset,source_batch_key),
    UNIQUE KEY uq_active_dataset (active_dataset),
    KEY ix_dataset_history (dataset,status,data_as_of),
    FOREIGN KEY (base_batch_id) REFERENCES school_import_batch(batch_id),
    CHECK (load_mode='full' OR base_batch_id IS NOT NULL),
    CHECK (status<>'active' OR published_at IS NOT NULL)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='交付、校验、发布和回退的版本单元';

CREATE TABLE import_file (
    batch_id BIGINT UNSIGNED NOT NULL,
    file_key VARCHAR(64) NOT NULL COMMENT '批内稳定文件代号',
    source_file VARCHAR(255) NOT NULL COMMENT '原文件名或源视图名',
    file_hash CHAR(64) CHARACTER SET ascii COMMENT '文件摘要，视图同步允许为空',
    input_rows INT UNSIGNED NOT NULL,
    accepted_rows INT UNSIGNED NOT NULL DEFAULT 0,
    rejected_rows INT UNSIGNED NOT NULL DEFAULT 0,
    duplicate_rows INT UNSIGNED NOT NULL DEFAULT 0,
    PRIMARY KEY (batch_id,file_key),
    FOREIGN KEY (batch_id) REFERENCES school_import_batch(batch_id),
    CHECK (accepted_rows+rejected_rows+duplicate_rows <= input_rows)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='每个交付文件一行，按原始记录对账';

CREATE TABLE import_row_result (
    batch_id BIGINT UNSIGNED NOT NULL,
    file_key VARCHAR(64) NOT NULL,
    row_ref VARCHAR(191) NOT NULL COMMENT '工作表与行号、JSON 路径或源记录键',
    decision ENUM('accepted','rejected','duplicate') NOT NULL,
    error_code VARCHAR(64) COMMENT '校验失败或去重原因',
    target_ref VARCHAR(255) COMMENT '目标业务键或被合并的源行标识，不存原始敏感值',
    PRIMARY KEY (batch_id,file_key,row_ref),
    KEY ix_import_issues (batch_id,decision,error_code),
    FOREIGN KEY (batch_id,file_key) REFERENCES import_file(batch_id,file_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='逐条导入回执，包含拒绝与重复记录';

-- 02 明鉴。单校、学号不复用。账号、学号、辅导员关系分别管理。
CREATE TABLE app_actor (
    actor_id VARCHAR(64) PRIMARY KEY COMMENT '校内统一主体或服务标识，不存令牌',
    display_name VARCHAR(128) NOT NULL,
    actor_kind ENUM('staff','student','service') NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT TRUE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='登录主体及服务身份';

CREATE TABLE access_role (
    role_id VARCHAR(32) PRIMARY KEY,
    role_name VARCHAR(80) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='业务角色字典';

CREATE TABLE actor_role (
    actor_id VARCHAR(64) NOT NULL,
    role_id VARCHAR(32) NOT NULL,
    PRIMARY KEY (actor_id,role_id),
    FOREIGN KEY (actor_id) REFERENCES app_actor(actor_id),
    FOREIGN KEY (role_id) REFERENCES access_role(role_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='一个主体可有多个角色';

CREATE TABLE access_policy (
    role_id VARCHAR(32) NOT NULL,
    resource_code VARCHAR(64) NOT NULL COMMENT '资源及字段组，如 academic.summary、care.private',
    operation ENUM('select','insert','update','delete') NOT NULL,
    PRIMARY KEY (role_id,resource_code,operation),
    FOREIGN KEY (role_id) REFERENCES access_role(role_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='正向授权清单，未登记操作默认无权';

CREATE TABLE school_student (
    student_id VARCHAR(32) PRIMARY KEY COMMENT '校内学号，保留前导零，跨批次稳定',
    actor_id VARCHAR(64) UNIQUE COMMENT '本人账号，未绑定可空',
    created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    FOREIGN KEY (actor_id) REFERENCES app_actor(actor_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='学生稳定标识，一生一行';

CREATE TABLE student_access_scope (
    actor_id VARCHAR(64) NOT NULL,
    student_id VARCHAR(32) NOT NULL,
    resource_code VARCHAR(64) NOT NULL COMMENT '须与角色获准字段组一致',
    valid_from DATETIME(3) NOT NULL,
    valid_until DATETIME(3) COMMENT '不含截止时刻',
    revoked_at DATETIME(3),
    grant_ref VARCHAR(128) NOT NULL COMMENT '校方管理关系或授权单号',
    PRIMARY KEY (actor_id,resource_code,student_id,valid_from),
    KEY ix_scope_student (student_id,actor_id),
    FOREIGN KEY (actor_id) REFERENCES app_actor(actor_id),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id),
    CHECK (valid_until IS NULL OR valid_until>valid_from)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='按人、学生、资源和时间限定授权，不接受通配符';

CREATE TABLE student_enrollment (
    batch_id BIGINT UNSIGNED NOT NULL,
    student_id VARCHAR(32) NOT NULL,
    student_name VARCHAR(128) NOT NULL COMMENT '允许重名，禁止按姓名跨表拼接',
    school_code VARCHAR(32), school_name VARCHAR(128), campus VARCHAR(100),
    college_id VARCHAR(64), college_name VARCHAR(128),
    major_id VARCHAR(64) COMMENT '标准专业代码，保留 080901 前导零',
    major_name VARCHAR(128), major_direction VARCHAR(128),
    class_name VARCHAR(128), cohort SMALLINT UNSIGNED COMMENT '入学年级',
    graduation_year SMALLINT UNSIGNED COMMENT '预计或确认毕业届别，保留源口径',
    enrolled_on DATE, graduated_on DATE,
    degree_id VARCHAR(32) COMMENT '标准学历 ID，校方代码需映射',
    degree_name VARCHAR(64), program_type VARCHAR(48) COMMENT '培养层次，如 undergraduate',
    study_years DECIMAL(4,1), training_mode VARCHAR(64), learning_mode VARCHAR(64),
    student_type VARCHAR(64), enrollment_status VARCHAR(64) COMMENT '缺失不能推断为在籍',
    counselor_id VARCHAR(64), mentor_id VARCHAR(64),
    student_roles JSON COMMENT '学生职务列表', strengths TEXT,
    source_updated_at DATETIME,
    PRIMARY KEY (batch_id,student_id),
    KEY ix_enroll_name (batch_id,student_name,cohort,class_name),
    KEY ix_enroll_group (batch_id,college_id,major_id,cohort,class_name),
    FOREIGN KEY (batch_id) REFERENCES school_import_batch(batch_id),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id),
    FOREIGN KEY (counselor_id) REFERENCES app_actor(actor_id),
    FOREIGN KEY (mentor_id) REFERENCES app_actor(actor_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='学生学籍快照，按授权名册批次读取';

CREATE TABLE data_access_audit (
    audit_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    request_id VARCHAR(64) NOT NULL, actor_id VARCHAR(64) COMMENT '身份无法确认时可空',
    service_code VARCHAR(48) NOT NULL, operation VARCHAR(40) NOT NULL,
    resource_code VARCHAR(64) NOT NULL, target_ref VARCHAR(191) COMMENT '最小化对象定位符',
    decision ENUM('allowed','denied','failed') NOT NULL,
    reason_code VARCHAR(64), data_version VARCHAR(128),
    occurred_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    KEY ix_audit_request (request_id), KEY ix_audit_actor (actor_id,occurred_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='访问及授权变更审计，仅追加，不保存问答原文';

-- 03 学海。课程号与规范课名一一对应，课程目录先于成绩、考勤和补修导入。
CREATE TABLE academic_term (
    term VARCHAR(32) PRIMARY KEY COMMENT '标准学期码，学年制代码先由校历对照',
    starts_on DATE, ends_on DATE, term_label VARCHAR(80) NOT NULL,
    CHECK (ends_on IS NULL OR starts_on IS NULL OR ends_on>=starts_on)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='校历学期，排序按校历，不按导入时间';

CREATE TABLE school_course (
    course_id VARCHAR(64) PRIMARY KEY COMMENT '全校唯一课程号',
    course_name VARCHAR(191) NOT NULL COMMENT '唯一规范课名',
    offering_unit VARCHAR(128), catalog_version VARCHAR(64) NOT NULL,
    UNIQUE KEY uq_course_name (course_name),
    CHECK (CHAR_LENGTH(TRIM(course_id))>0 AND CHAR_LENGTH(TRIM(course_name))>0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='课程目录，课程号与规范课名一一对应';

CREATE TABLE school_course_result (
    result_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    batch_id BIGINT UNSIGNED NOT NULL, student_id VARCHAR(32) NOT NULL, term VARCHAR(32) NOT NULL,
    source_row_key VARCHAR(191) NOT NULL COMMENT '源修读记录键或文件代号与行号，含考试轮次',
    course_id VARCHAR(64) NOT NULL COMMENT '课程号，课名由课程目录提供',
    course_type VARCHAR(64), course_attribute VARCHAR(64),
    assessment_mode VARCHAR(48), exam_kind VARCHAR(48) COMMENT '正常、补考或重修',
    attempt_no SMALLINT UNSIGNED, score_mark VARCHAR(64),
    score_raw VARCHAR(64) COMMENT '原始分数、等级或缺考标记',
    score DECIMAL(7,3), grade_point DECIMAL(6,3), credits DECIMAL(7,2),
    passed BOOLEAN COMMENT 'NULL 未能判定，禁止以 NULL 计不及格',
    offering_unit VARCHAR(128), teaching_college VARCHAR(128), teaching_grade VARCHAR(32),
    teaching_major VARCHAR(128), teaching_class VARCHAR(128), instructor VARCHAR(128),
    degree_name VARCHAR(64), parse_status ENUM('parsed','manual_review','verified') NOT NULL,
    data_as_of DATE NOT NULL,
    UNIQUE KEY uq_result_source (batch_id,source_row_key),
    UNIQUE KEY uq_result_course (batch_id,student_id,term,course_id),
    KEY ix_result_failure (batch_id,term,passed,student_id),
    FOREIGN KEY (batch_id) REFERENCES school_import_batch(batch_id),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id),
    FOREIGN KEY (term) REFERENCES academic_term(term),
    FOREIGN KEY (course_id) REFERENCES school_course(course_id),
    CHECK (credits IS NULL OR credits>=0),
    CHECK (passed IS NULL OR passed IN (0,1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='同批次每名学生每学期每门课一条认定成绩';

CREATE TABLE academic_term_fact (
    batch_id BIGINT UNSIGNED NOT NULL, student_id VARCHAR(32) NOT NULL, term VARCHAR(32) NOT NULL,
    average_score DECIMAL(7,3) COMMENT '源表平均分，不能默认是加权分',
    gpa DECIMAL(6,3), rank_text VARCHAR(48) COMMENT '源排名如 28/96',
    rank_position INT UNSIGNED, rank_population INT UNSIGNED, rank_scope VARCHAR(48),
    cet4 SMALLINT UNSIGNED, cet6 SMALLINT UNSIGNED,
    earned_credits DECIMAL(8,2) COMMENT '学期摘要报告值，用于与进度对账',
    remedial_state ENUM('unknown','none','present') NOT NULL DEFAULT 'unknown',
    missing_fields JSON, source_refs JSON, data_as_of DATE NOT NULL,
    PRIMARY KEY (batch_id,student_id,term),
    KEY ix_term_gpa (batch_id,term,gpa),
    FOREIGN KEY (batch_id) REFERENCES school_import_batch(batch_id),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id),
    FOREIGN KEY (term) REFERENCES academic_term(term),
    CHECK (rank_position IS NULL OR rank_population IS NULL OR rank_position<=rank_population)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='学期摘要及数据完整性，缺摘要的历史学期可只提供明细';

CREATE TABLE school_attendance (
    batch_id BIGINT UNSIGNED NOT NULL, student_id VARCHAR(32) NOT NULL, term VARCHAR(32) NOT NULL,
    course_id VARCHAR(64) NOT NULL COMMENT '课程号，课名由课程目录提供',
    absence_count INT UNSIGNED, late_count INT UNSIGNED, leave_count INT UNSIGNED,
    PRIMARY KEY (batch_id,student_id,term,course_id),
    FOREIGN KEY (course_id) REFERENCES school_course(course_id),
    FOREIGN KEY (batch_id) REFERENCES school_import_batch(batch_id),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id),
    FOREIGN KEY (term) REFERENCES academic_term(term)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='学生每学期每门课的考勤汇总，未提供不填零';

CREATE TABLE school_remedial_record (
    batch_id BIGINT UNSIGNED NOT NULL, student_id VARCHAR(32) NOT NULL, term VARCHAR(32) NOT NULL,
    course_id VARCHAR(64) NOT NULL COMMENT '课程号，课名由课程目录提供',
    record_type ENUM('remedial','retake') NOT NULL COMMENT '补考和重修分开',
    record_status VARCHAR(32), attempts SMALLINT UNSIGNED COMMENT '源表汇总次数，非轮次主键',
    PRIMARY KEY (batch_id,student_id,term,course_id,record_type),
    FOREIGN KEY (course_id) REFERENCES school_course(course_id),
    FOREIGN KEY (batch_id) REFERENCES school_import_batch(batch_id),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id),
    FOREIGN KEY (term) REFERENCES academic_term(term)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='每门课每种补修类型的状态及次数';

CREATE TABLE school_credit_progress (
    batch_id BIGINT UNSIGNED NOT NULL, student_id VARCHAR(32) NOT NULL, term VARCHAR(32) NOT NULL,
    credit_scope ENUM('term','program_cumulative','unknown') NOT NULL,
    earned_credits DECIMAL(8,2), expected_credits DECIMAL(8,2), required_credits DECIMAL(8,2),
    data_as_of DATE NOT NULL,
    PRIMARY KEY (batch_id,student_id,term,credit_scope),
    FOREIGN KEY (batch_id) REFERENCES school_import_batch(batch_id),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id),
    FOREIGN KEY (term) REFERENCES academic_term(term),
    CHECK (earned_credits>=0 AND expected_credits>=0 AND required_credits>=0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='学分进度，实获、计划应获和毕业要求分列';
