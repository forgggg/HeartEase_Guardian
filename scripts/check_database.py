"""Run a separate read-only database check without starting the workbench."""
import argparse
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Backend.database.mysql import ConfigurationError, check, load_datasource  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description="通过 TLS 只读检查 MySQL，不建表，不读取业务记录")
    parser.add_argument("--schema", action="store_true", help="同时检查应用库的会话与记忆字段")
    args = parser.parse_args(argv)
    try:
        missing = check(load_datasource(), schema=args.schema)
    except ConfigurationError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except Exception as exc:
        # Driver and TLS errors may contain the endpoint or account.
        code = exc.args[0] if exc.args and type(exc.args[0]) is int else None
        print({
            1045: "登录失败，请核对账号、密码和来源授权。",
            1044: "账号没有访问目标库的权限。",
            1049: "未找到目标库，请核对库名。",
            2003: "无法连接，请核对网络、访问白名单、TLS 和可信 CA。",
            2026: "目标连接未能启用 TLS，请核对对应地址的 SSL 设置。",
        }.get(code, "只读检查失败，请核对网络、TLS、可信 CA 和数据库权限。"), file=sys.stderr)
        return 1
    print("MySQL 只读连接正常。")
    if missing:
        print("以下应用库字段缺失或不可见：" + "、".join(missing), file=sys.stderr)
        return 1
    if args.schema:
        print("会话与记忆所需字段均可见。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
