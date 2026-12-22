-- 仅在隔离的验证库中由数据管理员执行。前七项期望返回零行。
-- Q1 已发布批次的文件对账。完整清单和交付文件缺失仍需与外部交付单核对。
SELECT f.batch_id,f.file_key
FROM import_file f JOIN school_import_batch b USING(batch_id)
LEFT JOIN import_row_result r USING(batch_id,file_key)
WHERE b.status='active'
GROUP BY f.batch_id,f.file_key,f.input_rows,f.accepted_rows,f.rejected_rows,f.duplicate_rows
HAVING COUNT(r.row_ref)<>f.input_rows
    OR COUNT(CASE WHEN r.decision='accepted' THEN 1 END)<>f.accepted_rows
    OR COUNT(CASE WHEN r.decision='duplicate' THEN 1 END)<>f.duplicate_rows
    OR COUNT(CASE WHEN r.decision='rejected' THEN 1 END)<>f.rejected_rows;

-- Q2 学期学分对账，缺少进度时保留差异，不填 0。
SELECT f.batch_id,f.student_id,f.term,f.earned_credits,p.earned_credits
FROM academic_term_fact f
LEFT JOIN school_credit_progress p ON p.batch_id=f.batch_id AND p.student_id=f.student_id
 AND p.term=f.term AND p.credit_scope='term'
WHERE f.earned_credits IS NOT NULL AND NOT (p.earned_credits <=> f.earned_credits);

-- Q3 核对成绩已交付的学期，考勤和补修必须能定位到本人的课程。
WITH components AS (
 SELECT batch_id,student_id,term,course_id FROM school_attendance
 UNION SELECT batch_id,student_id,term,course_id FROM school_remedial_record
)
SELECT c.* FROM components c WHERE NOT EXISTS (
 SELECT 1 FROM school_course_result r
 WHERE r.batch_id=c.batch_id AND r.student_id=c.student_id AND r.term=c.term
 AND r.course_id=c.course_id AND r.parse_status IN ('parsed','verified')
);

-- Q4 画像的名册、学业批次或填报时间晚于匹配基准日。正式使用还需检查撤回与权限。
SELECT p.profile_id FROM student_profile_snapshot p
JOIN school_import_batch b ON b.batch_id=p.enrollment_batch_id
LEFT JOIN school_import_batch a ON a.batch_id=p.academic_batch_id
LEFT JOIN student_experience_set e ON e.set_id=p.set_id
LEFT JOIN student_career_preference c ON c.preference_id=p.preference_id
WHERE DATE(b.data_as_of)>p.data_as_of OR DATE(a.data_as_of)>p.data_as_of
   OR DATE(e.submitted_at)>p.data_as_of OR DATE(c.submitted_at)>p.data_as_of;

-- Q5 已启用版本缺少任何可引用条款。
SELECT v.version_id FROM knowledge_document_version v
WHERE v.status='active' AND NOT EXISTS (SELECT 1 FROM knowledge_clause c WHERE c.version_id=v.version_id);

-- Q6 课程字典双向唯一。导入前还要对源文件执行同样的双向检查，禁止直接覆盖已有映射。
SELECT course_id AS conflicting_key,'course_id' AS key_type
FROM school_course GROUP BY course_id HAVING COUNT(DISTINCT course_name)>1
UNION ALL
SELECT course_name,'course_name'
FROM school_course GROUP BY course_name HAVING COUNT(DISTINCT course_id)>1;

-- Q7 每个批次中，学生、学期、课程号组合唯一，且课号必须存在于目录。
SELECT r.batch_id,r.student_id,r.term,r.course_id
FROM school_course_result r LEFT JOIN school_course c ON c.course_id=r.course_id
GROUP BY r.batch_id,r.student_id,r.term,r.course_id
HAVING COUNT(*)<>1 OR COUNT(c.course_id)<>1;

-- Q8 示例数据预期 20 人中 6 人有本期考勤记录；有人有记录也不意味着完整覆盖。
SELECT f.term,COUNT(*) AS student_count,COUNT(a.student_id) AS with_attendance
FROM academic_term_fact f JOIN school_import_batch b USING(batch_id)
LEFT JOIN (SELECT DISTINCT batch_id,student_id,term FROM school_attendance) a USING(batch_id,student_id,term)
WHERE b.active_dataset='academic' GROUP BY f.term;

-- Q9 验证库专用的固定账号查询演示。实际调用必须由受控例程从可信身份解析 actor_id。
-- 只输出授权总数，不建立业务授权，不授予底表访问权。
WITH permitted AS (
 SELECT DISTINCT s.actor_id,s.student_id
 FROM student_access_scope s
 JOIN app_actor a ON a.actor_id=s.actor_id AND a.enabled=1
 JOIN actor_role ar ON ar.actor_id=s.actor_id
 JOIN access_policy p ON p.role_id=ar.role_id AND p.operation='select' AND p.resource_code=s.resource_code
 WHERE s.actor_id IN ('teacher_003','teacher_004') AND s.resource_code='academic.summary'
   AND s.revoked_at IS NULL AND s.valid_from<=CURRENT_TIMESTAMP(3)
   AND (s.valid_until IS NULL OR s.valid_until>CURRENT_TIMESTAMP(3))
)
SELECT u.actor_id,COUNT(DISTINCT f.student_id) AS permitted_students
FROM permitted u JOIN academic_term_fact f USING(student_id)
JOIN school_import_batch b ON b.batch_id=f.batch_id AND b.active_dataset='academic'
GROUP BY u.actor_id;

-- Q10 验证库按基准日核验文档范围。两人各能读两份公开版本及一份自己的资料。
-- 此处只检验可见性；问具体制度还必须过滤主题、专业、年级与其他适用条件。
SELECT a.actor_id,COUNT(DISTINCT v.version_id) AS visible_versions
FROM app_actor a JOIN knowledge_document d
 ON d.enabled=1 AND (d.visibility='school_shared' OR d.owner_id=a.actor_id)
JOIN knowledge_document_version v ON v.document_id=d.document_id
WHERE a.enabled=1 AND a.actor_id IN ('teacher_003','teacher_004') AND v.status='active'
  AND v.published_on<='2026-05-01' AND v.effective_on<='2026-05-01'
  AND (v.expires_on IS NULL OR v.expires_on>='2026-05-01')
GROUP BY a.actor_id;
