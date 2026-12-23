-- 仅返回异常数量，正常情况均为 0。需先执行 006。
SELECT COUNT(*) AS out_of_order_sources FROM chat_memory_source m
JOIN chat_turn s ON s.request_id=m.source_id
JOIN chat_turn r ON r.request_id=m.recap_id
WHERE s.turn_no>=r.turn_no OR s.result_json IS NULL OR r.result_json IS NULL;

SELECT COUNT(*) AS unpublished_summaries FROM chat_memory_summary m
JOIN chat_turn t ON t.request_id=m.source_id
WHERE t.result_json IS NULL OR t.published_at IS NULL;

SELECT COUNT(*) AS invalid_resume FROM chat_task
WHERE resume IS NOT NULL AND status IN ('cancelled','superseded');

SELECT COUNT(*) AS inconsistent_tasks FROM chat_task
WHERE digest IS NOT NULL AND (
    NOT (JSON_UNQUOTE(JSON_EXTRACT(digest,'$.key')) <=> task_key)
    OR NOT (JSON_UNQUOTE(JSON_EXTRACT(digest,'$.local_id')) <=> task_id)
    OR NOT (JSON_UNQUOTE(JSON_EXTRACT(digest,'$.intent')) <=> intent)
);
