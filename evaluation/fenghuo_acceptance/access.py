"""Black-box acceptance of the development API with temporary roles, data and audit DB."""

import json
import secrets
import sqlite3
import tempfile
from pathlib import Path
from contextlib import closing

from fastapi.testclient import TestClient
from app.config import Settings, settings
from app.main import app
from app.integrations.fenghuo import LocalFenghuoAdapter
from app.schemas.integrations import FenghuoRequest
from . import save

BASE = "/api/v1/agents/fenghuo"
INTERNAL = "/internal/v1/academic/fenghuo"
A, B, C, D, E = "T001", "T002", "teacher_004", "fenghuo_admin_001", "fenghuo_auditor_001"
SERVICE = "service"


def run(tmp):
    keys = {uid: secrets.token_urlsafe(24) for uid in (A, B, C, D, E)}
    config = Settings(
        _env_file=None,
        academic_data_mode="mock",
        academic_current_term="2026-autumn",
        var_dir=tmp / "work",
        mock_identity_file=tmp / "absent",
        academic_harness_token=secrets.token_urlsafe(24),
        fenghuo_access_tokens=keys,
    )
    data = json.loads(config.data_file.read_text())
    data["counselor_scopes"].append(dict(counselor_id=C, student_id="S004", active=True))
    config.data_file = tmp / "records.json"
    config.data_file.write_text(json.dumps(data))
    identities = json.loads(config.fenghuo_mock_identity_file.read_text())
    config.fenghuo_mock_identity_file = tmp / "accounts.json"
    config.fenghuo_mock_identity_file.write_text(json.dumps(identities))
    tokens = dict(keys, service=config.academic_harness_token.get_secret_value(), invalid=secrets.token_hex())
    app.dependency_overrides[settings] = lambda: config
    adapter = LocalFenghuoAdapter(config)

    def seed(sid, count):
        return adapter.detect(
            FenghuoRequest(
                request_id=secrets.token_hex(16),
                student_id=sid,
                term="2026-autumn",
                facts=dict(failed_course_count=count, absence_count=0),
            )
        ).record_id

    one, four, miss = seed("S001", 2), seed("S004", 3), seed("S002", 0)
    queue = "/warnings"
    p, q = [queue + "/" + rid for rid in (one, four)]
    note = "不可转发的复核说明@example.invalid"
    review = dict(outcome="confirmed", note=note)
    who = dict(counselor_id=B, request_id=secrets.token_hex(16))
    history = dict(**who, purpose="history", student_id="S001")
    screen = dict(**who, purpose="risk")
    checks = []
    with TestClient(app) as client:

        def check(title, user, path, status, body=None, verify=None, **extra):
            headers = {"Authorization": "Bearer " + tokens[user]} if user else {}
            url = path if path.startswith(("/internal", "/api/")) else BASE + path
            res = client.request("POST" if body is not None else "GET", url, headers=headers | extra, json=body)
            ok = res.status_code == status
            if ok and status >= 400:
                ok = all(key not in res.text for key in [note, one, four, "S001", "S004", *tokens.values()])
            if ok and verify:
                ok = bool(verify(res))
            checks.append(
                dict(
                    id=f"P{len(checks) + 1:02}",
                    group=group,
                    name=title,
                    expected=status,
                    actual=res.status_code,
                    passed=ok,
                )
            )
            return res

        group = "身份校验"
        check("匿名访问", None, p, 401)
        check("无效个人凭据", "invalid", p, 401)
        check("服务凭据不可读个人队列", SERVICE, queue, 401)
        check("个人凭据不可走内部查询", B, INTERNAL, 401, history)
        check("客户端不能替换账号", B, q, 403, **{"X-User-Id": A})
        check("不能用参数指定其他人", B, q + "?counselor_id=" + A, 403)
        check(
            "学海画像入口校验账号一致性",
            B,
            "/api/v1/agents/academic/profile",
            403,
            dict(counselor_id=A, student_ref="S004"),
        )
        group = "学生范围"
        check(
            "授权范围内可读明细",
            B,
            p,
            200,
            verify=lambda r: r.json()["student_id"] == "S001" and "no-store" in r.headers["cache-control"],
        )
        blocked = check("范围外明细不可读", B, q, 404)
        check(
            "不存在与不可见响应一致",
            B,
            queue + "/" + "f" * 32,
            404,
            verify=lambda r: r.json().get("detail", r.json()) == blocked.json().get("detail", blocked.json()),
        )
        check(
            "队列只含可见且命中的学生",
            B,
            queue,
            200,
            verify=lambda r: [x["record_id"] for x in r.json()["items"]] == [one] and four not in r.text,
        )
        check("范围外游标不可用", B, queue + "?before=" + four, 404)
        check("内部查询重新校验师生关系", SERVICE, INTERNAL, 404, history | dict(student_id="S004"))
        check(
            "批量只返回当前范围",
            SERVICE,
            INTERNAL + "/screen",
            200,
            screen,
            lambda r: [x["student_id"] for x in r.json()["rows"]] == ["S001"],
        )
        check("拒绝客户端扩展名单", SERVICE, INTERNAL + "/screen", 422, screen | dict(student_ids=["S004"]))
        group = "岗位隔离"
        check("只读岗可看本人学生", C, q, 200)
        check("只读岗不可复核", C, q + "/review", 403, review)
        check("发布岗可查规则", D, "/rules/active", 200)
        check("发布岗不可读名单", D, queue, 403)
        check("审计岗不可读预警详情", E, p, 403)
        check("复核岗不可查审计", A, "/audit", 403)
        check("发布岗不可查审计", D, "/audit", 403)
        check("审计岗不可查规则", E, "/rules/active", 403)
        check("复核岗不可发布规则", A, "/rules/drafts/" + ("a" * 32) + "/publish", 403, dict(confirmed=True))
        group = "复核保护"
        check("跨范围复核被拒绝", B, q + "/review", 404, review)
        check("不允许指定复核人", B, p + "/review", 422, review | dict(counselor_id=A))
        check("未触发的记录不可复核", A, queue + "/" + miss + "/review", 409, review)
        accepted = check(
            "本人复核成功", A, p + "/review", 200, review, lambda r: r.json()["review"]["note"] == note
        )
        check(
            "完全相同的重试幂等",
            A,
            p + "/review",
            200,
            review,
            lambda r: r.json()["reviewed_at"] == accepted.json()["reviewed_at"],
        )
        check("禁止更改已有结论", A, p + "/review", 409, review | dict(outcome="rejected"))
        check("其他复核人不能覆盖", B, p + "/review", 409, review)
        check(
            "共管学生的复核备注不共享",
            B,
            p,
            200,
            verify=lambda r: note not in r.text and r.json()["review"]["outcome"] == "confirmed",
        )
        check(
            "内部只取历史结论与必要证据",
            SERVICE,
            INTERNAL,
            200,
            history,
            lambda r: all(k not in r.text for k in (one, note, A, "record_id", "counselor_id"))
            and r.json()["records"][0]["review"] == "confirmed",
        )
        group = "操作审计"
        audit = "/audit?target=" + one
        check(
            "记录复核、冲突和重试且不含敏感字段",
            E,
            audit,
            200,
            verify=lambda r: all(
                x not in r.text for x in [note, "S001", "student_id", "actual_value", *tokens.values()]
            )
            and {"confirmed", "replayed", "WARNING_ALREADY_REVIEWED"}
            <= {e["outcome"] for e in r.json()["events"]}
            and any(
                e["actor"] == A
                and e["request_id"] == accepted.headers.get("x-request-id")
                and e["policy_version"] == "mock-fenghuo-v1"
                for e in r.json()["events"]
            ),
        )
        check(
            "记录被拒绝的跨范围读取",
            E,
            "/audit?target=" + four,
            200,
            verify=lambda r: any(
                e["actor"] == B and e["outcome"] == "WARNING_NOT_FOUND" for e in r.json()["events"]
            ),
        )
        check(
            "按对话请求号关联筛查与查询",
            E,
            "/audit?target=" + who["request_id"],
            200,
            verify=lambda r: {"screen.risk", "fenghuo.history"}
            <= {e["action"] for e in r.json()["events"] if e["actor"] == B},
        )
        # Disable inserts in the disposable audit DB, including those inside the review transaction.
        with closing(sqlite3.connect(config.var_dir / "audit/fenghuo.sqlite3", isolation_level=None)) as db:
            db.execute("""CREATE TRIGGER simulated_failure BEFORE INSERT ON events
                        BEGIN SELECT RAISE(ABORT, 'audit not writable'); END""")
            check("审计异常时读取不返回资料", A, q, 503)
            check("审计异常时禁止完成复核", A, q + "/review", 503, review)
            db.execute("DROP TRIGGER simulated_failure")
        check("审计恢复后未残留失败复核", A, q, 200, verify=lambda r: r.json()["review"] is None)
        group = "权限撤销"
        data["counselor_scopes"] = [row for row in data["counselor_scopes"] if row["counselor_id"] != B]
        config.data_file.write_text(json.dumps(data))
        check("撤权后本人不可重读", B, p, 404)
        check("撤权后不能查询历史", SERVICE, INTERNAL, 404, history)
        check("撤权后筛查名单清空", SERVICE, INTERNAL + "/screen", 200, screen, lambda r: not r.json()["rows"])
        check("撤权不影响其他合法人员", A, p, 200)
        identities["users"][A]["active"] = False
        config.fenghuo_mock_identity_file.write_text(json.dumps(identities))
        check("停用账号不可读", A, p, 403)
        config.app_env = "prod"
        check("生产环境拒绝开发凭据", D, "/rules/active", 404)
    return checks


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        try:
            items = run(Path(d))
        finally:
            app.dependency_overrides.pop(settings, None)
        print(len(items), "checks", [x for x in items if not x["passed"]])
        save("security.json", items)
