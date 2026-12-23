"""Offline operator commands. Never install schema, grant privileges or write to a source connection."""

import argparse
import json
import sys
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Backend.database.application import APP_CONFIG, Application
from Backend.database.directory import version
from Backend.database.mysql import CONFIG, ConfigurationError, load_datasource
from Backend.database.sync import (
    Grant,
    Student,
    Teacher,
    preview,
    publish,
    read_directory,
    replace_grants,
)


def seed(app):
    if not app.synthetic:
        raise ConfigurationError("示例只能在独立虚构库运行")
    with app.transaction() as cur:
        cur.execute("SELECT NOW() AS stamp")
        now = cur.fetchone()["stamp"]
        cur.execute("SELECT 1 FROM app_actor UNION ALL SELECT 1 FROM school_import_batch LIMIT 1")
        if cur.fetchone():
            raise ValueError("示例需要空测试库")
    cutoff, expires = now - timedelta(minutes=1), now + timedelta(days=1)
    students = [
        Student(i, 100 + i, f"{i:010}", f"{i:010}", name, 1, "示例一班", "示例专业", "示例学院", label)
        for i, (name, label) in enumerate(
            [("夏星远", "001"), ("赵晨", "老师甲"), ("赵晨", ""), ("陈清", "002")], 1
        )
    ]
    report = publish(
        app,
        students,
        [Teacher(1, "001", "老师甲"), Teacher(2, "002", "老师甲")],
        batch="sample",
        cutoff=cutoff,
        expires=expires,
        expected=4,
        expected_issues={},
        source_code="synthetic",
    )
    # Explicit demo assignment. It is independent of all instructor matches.
    with app.transaction(write=True) as cur:
        cur.execute("INSERT INTO access_role VALUES ('counselor','辅导员')")
        for key in ("student.directory", "contact.read", "academic.summary"):
            cur.execute("INSERT INTO access_policy VALUES ('counselor',%s,'select')", (key,))
        for actor in ("sample_a", "sample_b"):
            cur.execute(
                "INSERT INTO app_actor(actor_id,display_name,organization,actor_kind) "
                "VALUES (%s,'联调辅导员','虚构测试','staff')",
                (actor,),
            )
            cur.execute("INSERT INTO actor_role VALUES (%s,'counselor')", (actor,))
    for actor, rows in [("sample_a", [1, 2, 3]), ("sample_b", [4])]:
        replace_grants(
            app,
            actor=actor,
            batch="sample",
            reference="demo",
            expected_revision=1,
            grants=[
                Grant(i, key, cutoff, expires)
                for i in rows
                for key in ("student.directory", "academic.summary", "contact.read")
            ],
        )
    return asdict(report)


def manifest(path):
    if not path or not path.is_file():
        raise ValueError("缺少离线控制文件")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("控制文件格式错误")
    return data


def execute(args):
    if args.action == "preview":
        students, teachers = read_directory(load_datasource(args.source))
        return asdict(preview(students, teachers))
    app = Application.load(args.target, synthetic=not args.managed)
    app.check_schema()
    if args.action == "check":
        return {"schema": 8, "dataset": "managed" if args.managed else "synthetic"}
    if args.action == "status":
        with app.transaction() as cur:
            return version(cur)
    if args.action == "seed":
        return seed(app)
    data = manifest(args.manifest)
    if args.action == "publish":
        if not args.managed or data["source_code"] != "yiban":
            raise ConfigurationError("上游记录仅允许导入独立受管库")
        students, teachers = read_directory(load_datasource(args.source))
        result = publish(
            app,
            students,
            teachers,
            batch=data["batch"],
            source_code=data["source_code"],
            cutoff=datetime.fromisoformat(data["cutoff"]),
            expires=datetime.fromisoformat(data["expires"]),
            expected=data["expected"],
            expected_issues=data["expected_issues"],
        )
        return asdict(result)
    if args.action == "approve":
        grants = [
            Grant(
                item["source_id"],
                item["resource"],
                datetime.fromisoformat(item["starts"]),
                datetime.fromisoformat(item["ends"]),
            )
            for item in data["grants"]
        ]
        if not grants and data.get("revoke_all") is not True:
            raise ValueError("空清册必须明确撤权")
        replace_grants(
            app,
            actor=data["actor"],
            batch=data["batch"],
            reference=data["reference"],
            expected_revision=data["expected_revision"],
            grants=grants,
        )
        return {"approved": len(grants), "revision": data["expected_revision"] + 1}
    raise ValueError("未知操作")


def main(argv=None):
    parser = argparse.ArgumentParser(description="长风应用库校验、快照导入与清册管理")
    parser.add_argument("action", choices=["check", "status", "preview", "publish", "approve", "seed"])
    parser.add_argument("--target", type=Path, default=APP_CONFIG)
    parser.add_argument("--source", type=Path, default=CONFIG)
    parser.add_argument("--managed", action="store_true", help="受管长风应用库，不能用于联调登录")
    parser.add_argument("--manifest", type=Path)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(execute(args), ensure_ascii=False, default=str))
        return 0
    except ConfigurationError as error:
        print(str(error), file=sys.stderr)
    except Exception:
        print("操作未完成。请核对连接、批次、清册和授权版本，并查询当前状态。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
