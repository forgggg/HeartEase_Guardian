-- 仅用于已执行 001、003、004 的应用测试库。禁止在校方源库执行。
-- 保留原 chat_task 的调用记录。只有通过审核、建立索引的任务使用新增列。
SET NAMES utf8mb4;
ALTER TABLE chat_turn ADD UNIQUE KEY uq_memory_turn (session_id, request_id);

CREATE TABLE chat_memory_summary (
    source_id VARCHAR(64) PRIMARY KEY,
    session_id VARCHAR(64) NOT NULL,
    turn_no BIGINT UNSIGNED NOT NULL COMMENT '本会话从 1 开始的固定轮次，含失败和撤销占位',
    segment BIGINT UNSIGNED GENERATED ALWAYS AS ((turn_no - 1) DIV 6) STORED,
    UNIQUE KEY uq_summary_position (session_id,turn_no),
    UNIQUE KEY uq_summary_source (session_id,source_id),
    KEY ix_summary_segment (session_id,segment,turn_no),
    FOREIGN KEY (session_id,source_id) REFERENCES chat_turn(session_id,request_id),
    CHECK (turn_no>0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='只保存已审核任务的会话位置，不存聊天正文';

CREATE TABLE chat_memory_source (
    session_id VARCHAR(64) NOT NULL,
    source_id VARCHAR(64) NOT NULL,
    recap_id VARCHAR(64) NOT NULL,
    PRIMARY KEY (session_id,source_id,recap_id),
    KEY ix_memory_recap (session_id,recap_id,source_id),
    FOREIGN KEY (session_id,source_id) REFERENCES chat_turn(session_id,request_id),
    FOREIGN KEY (session_id,recap_id) REFERENCES chat_turn(session_id,request_id),
    CHECK (source_id<>recap_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='同会话来源与派生轮次，用于撤权和到期处理';

ALTER TABLE chat_task
    ADD COLUMN session_id VARCHAR(64) COMMENT '仅建立记忆索引的任务填写',
    ADD COLUMN task_key VARCHAR(191) COMMENT '会话内任务键，更正与撤销使用',
    ADD COLUMN digest JSON COMMENT '结构化 TaskDigest，不保存交付字段',
    ADD COLUMN resume JSON COMMENT '可重新核权的 IntentTask，禁止保存查询结果',
    ADD UNIQUE KEY uq_task_memory (session_id,request_id,task_id),
    ADD KEY ix_task_key (session_id,task_key),
    ADD KEY ix_task_topic (session_id,intent,request_id),
    ADD FOREIGN KEY (session_id,request_id) REFERENCES chat_memory_summary(session_id,source_id),
    ADD CONSTRAINT chk_memory_task CHECK (
        (session_id IS NULL AND task_key IS NULL AND digest IS NULL AND resume IS NULL) OR
        (session_id IS NOT NULL AND task_key IS NOT NULL AND digest IS NOT NULL
         AND JSON_TYPE(digest)='OBJECT' AND (resume IS NULL OR JSON_TYPE(resume)='OBJECT'))
    );

CREATE TABLE chat_task_subject (
    session_id VARCHAR(64) NOT NULL,
    request_id VARCHAR(64) NOT NULL,
    task_id VARCHAR(96) NOT NULL,
    subject_ref VARCHAR(191) NOT NULL COMMENT '已复核的内部引用，不构成访问授权',
    mention VARCHAR(128) COMMENT '仅保留本轮已核验的查询称谓',
    PRIMARY KEY (session_id,request_id,task_id,subject_ref),
    KEY ix_subject_mention (session_id,mention,subject_ref),
    KEY ix_subject_history (session_id,subject_ref,request_id),
    FOREIGN KEY (session_id,request_id,task_id) REFERENCES chat_task(session_id,request_id,task_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='同一轮各项任务与主体分开绑定';
