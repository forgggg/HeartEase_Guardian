-- 在独立的验证库中执行，前六项列出异常记录，后两项用于查看覆盖人数与授权范围。
-- Q1 学期学分对账，缺少进度时保留差异，不填 0。
SELECT f.student_id,f.term,f.earned_credits,p.earned_credits
FROM academic_term_fact f
LEFT JOIN school_credit_progress p ON p.student_id=f.student_id
 AND p.term=f.term AND p.credit_scope='term'
WHERE f.earned_credits IS NOT NULL AND NOT (p.earned_credits <=> f.earned_credits);

-- Q2 检查考勤或补修缺少对应认定成绩的情况。尚未出分的课程需单独核实。
WITH components AS (
 SELECT student_id,term,course_id FROM school_attendance
 UNION SELECT student_id,term,course_id FROM school_remedial_record
)
SELECT c.* FROM components c WHERE NOT EXISTS (
 SELECT 1 FROM school_course_result r
 WHERE r.student_id=c.student_id AND r.term=c.term
 AND r.course_id=c.course_id
);

-- Q3 画像选用的学籍在基准日已变更，或意向、经历的提交时间晚于基准日。
SELECT p.profile_id FROM student_profile_snapshot p
LEFT JOIN student_experience_set e ON e.set_id=p.set_id
LEFT JOIN student_career_preference c ON c.preference_id=p.preference_id
WHERE EXISTS (
    SELECT 1 FROM student_enrollment s
    WHERE s.student_id=p.student_id AND s.effective_from>p.enrollment_effective_from
      AND s.effective_from < p.data_as_of + INTERVAL 1 DAY
)
   OR DATE(e.submitted_at)>p.data_as_of OR DATE(c.submitted_at)>p.data_as_of;

-- Q4 已保存的引用必须有来源类型和可回查的标识。版本有效性及可见范围由知识库核验。
SELECT request_id,task_id,seq FROM chat_evidence
WHERE CHAR_LENGTH(TRIM(source_type))=0 OR CHAR_LENGTH(TRIM(source_ref))=0
   OR (evidence_id IS NOT NULL AND CHAR_LENGTH(TRIM(evidence_id))=0);

-- Q5 核对课程号和规范课名是否一一对应。
SELECT course_id AS conflicting_key,'course_id' AS key_type
FROM school_course GROUP BY course_id HAVING COUNT(DISTINCT course_name)>1
UNION ALL
SELECT course_name,'course_name'
FROM school_course GROUP BY course_name HAVING COUNT(DISTINCT course_id)>1;

-- Q6 学生、学期、课程号组合唯一，且课号必须存在于目录。
SELECT r.student_id,r.term,r.course_id
FROM school_course_result r LEFT JOIN school_course c ON c.course_id=r.course_id
GROUP BY r.student_id,r.term,r.course_id
HAVING COUNT(*)<>1 OR COUNT(c.course_id)<>1;

-- Q7 示例数据预期 20 人中 6 人有本期考勤记录。没有记录的学生考勤情况未知。
SELECT f.term,COUNT(*) AS student_count,COUNT(a.student_id) AS with_attendance
FROM academic_term_fact f
LEFT JOIN (SELECT DISTINCT student_id,term FROM school_attendance) a USING(student_id,term)
GROUP BY f.term;

-- Q8 验证库专用的固定账号查询演示。实际调用必须由受控例程从可信身份解析 actor_id。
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
GROUP BY u.actor_id;
