-- 只在独立的长风应用库安装，前置 001/002/003/004/006。应用启动不执行 DDL。
-- 预检查在非目标库中报错。部署工具必须遇错即停。
SET @cf_guard = IF(DATABASE() IN ('changfeng','changfeng_test') AND
    CAST(DATABASE() AS BINARY) IN ('changfeng','changfeng_test'), 'SELECT 1', 'INVALID DATABASE');
PREPARE cf_guard FROM @cf_guard;
EXECUTE cf_guard;
DEALLOCATE PREPARE cf_guard;
SET NAMES utf8mb4;

CREATE TABLE school_import_batch (
    batch_id VARCHAR(64) PRIMARY KEY, source_code VARCHAR(32) NOT NULL,
    source_cutoff DATETIME(3) NOT NULL, expires_at DATETIME(3) NOT NULL,
    input_count INT UNSIGNED NOT NULL, accepted_count INT UNSIGNED NOT NULL,
    rejected_count INT UNSIGNED NOT NULL, digest CHAR(64) NOT NULL,
    published_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    CHECK (input_count=accepted_count+rejected_count AND expires_at>source_cutoff)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE data_publish_version (
    domain VARCHAR(32) PRIMARY KEY, batch_id VARCHAR(64),
    FOREIGN KEY (batch_id) REFERENCES school_import_batch(batch_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
INSERT INTO data_publish_version(domain) VALUES ('directory');

CREATE TABLE source_identity_mapping (
    source_code VARCHAR(32) NOT NULL, source_id BIGINT UNSIGNED NOT NULL,
    person_id BIGINT UNSIGNED NOT NULL, student_number VARCHAR(32) NOT NULL,
    student_id VARCHAR(32) NOT NULL, PRIMARY KEY(source_code,source_id),
    UNIQUE (source_code,person_id), UNIQUE (source_code,student_number), UNIQUE (student_id),
    FOREIGN KEY (student_id) REFERENCES school_student(student_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE data_quality_issue (
    batch_id VARCHAR(64) NOT NULL, source_id BIGINT UNSIGNED NOT NULL,
    reason VARCHAR(48) NOT NULL, PRIMARY KEY(batch_id,source_id),
    FOREIGN KEY (batch_id) REFERENCES school_import_batch(batch_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- 候选表只供核对，不是授权来源。目录成员和本批学籍版本一一对应。
CREATE TABLE counselor_assignment_candidate (
    batch_id VARCHAR(64) NOT NULL, student_id VARCHAR(32) NOT NULL,
    effective_from DATETIME NOT NULL, match_kind VARCHAR(24) NOT NULL,
    teacher_person_id BIGINT UNSIGNED,
    PRIMARY KEY(batch_id,student_id),
    FOREIGN KEY (batch_id) REFERENCES school_import_batch(batch_id),
    FOREIGN KEY (student_id,effective_from) REFERENCES student_enrollment(student_id,effective_from)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

ALTER TABLE student_access_scope ADD COLUMN directory_batch VARCHAR(64),
    ADD FOREIGN KEY (directory_batch,student_id) REFERENCES counselor_assignment_candidate(batch_id,student_id);
ALTER TABLE chat_turn MODIFY client_message_id VARCHAR(128) NOT NULL;

ALTER TABLE student_access_scope ADD COLUMN grant_revision BIGINT UNSIGNED NOT NULL DEFAULT 0,
    DROP PRIMARY KEY, ADD PRIMARY KEY (actor_id,resource_code,student_id,valid_from,grant_revision);

ALTER TABLE app_actor ADD COLUMN revision BIGINT UNSIGNED NOT NULL DEFAULT 1,
    ADD COLUMN organization VARCHAR(128) NOT NULL DEFAULT '';
ALTER TABLE chat_task ADD COLUMN task_order INT UNSIGNED NOT NULL DEFAULT 0;
CREATE TABLE fenghuo_receipt (
    owner VARCHAR(64) NOT NULL, fingerprint CHAR(64) NOT NULL, event_id CHAR(32) UNIQUE NOT NULL,
    seen BOOLEAN NOT NULL DEFAULT FALSE, PRIMARY KEY(owner,fingerprint),
    FOREIGN KEY(owner) REFERENCES app_actor(actor_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE SQL SECURITY INVOKER VIEW cf_memory_subject AS
 SELECT session_id,request_id AS source_id,task_id AS local_id,subject_ref,mention FROM chat_task_subject;
CREATE SQL SECURITY INVOKER VIEW cf_memory_task AS
 SELECT session_id,request_id AS source_id,task_id AS local_id,task_key,intent,status,digest,resume,task_order AS rowid
 FROM chat_task WHERE session_id IS NOT NULL;

-- 只有完成安装的库才具备标记。测试身份限专用虚构数据环境。
CREATE TABLE changfeng_schema (
    version INT PRIMARY KEY, dataset ENUM('synthetic','managed') NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
INSERT INTO changfeng_schema VALUES (8,IF(DATABASE()='changfeng_test','synthetic','managed'));
