"""Local-only mock account controls. Never expose these operations as chat tools."""

import argparse
from pathlib import Path
from tempfile import NamedTemporaryFile

from .config import Settings
from .identity import MockIdentitySource


def update_account(settings: Settings, actor_id: str, action: str) -> int:
    if settings.env != "dev" or settings.auth_mode != "mock":
        raise ValueError("仅允许管理开发环境中的 Mock 身份")
    if action not in {"disable", "enable", "revoke"}:
        raise ValueError("未知操作")
    path = settings.mock_identity_file
    directory = MockIdentitySource(path).read_directory()
    account = directory.users.get(actor_id)
    if not account:
        raise ValueError("未找到该联调账号")
    if action != "revoke":
        account.active = action == "enable"
    # Even a disable/enable between two reads must invalidate the previous logins.
    account.revision += 1
    with NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
    try:
        temporary.write_text(directory.model_dump_json(indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return account.revision


def main() -> None:
    parser = argparse.ArgumentParser(description="管理本地 Mock 账号，变更后该账号的已有登录全部失效。")
    parser.add_argument("action", choices=["revoke", "disable", "enable"])
    parser.add_argument("actor_id")
    args = parser.parse_args()
    try:
        revision = update_account(Settings(), args.actor_id, args.action)
    except (OSError, ValueError) as exc:
        parser.error(str(exc) if type(exc) is ValueError else "无法读取或更新联调身份文件")
    print(f"联调账号已更新，授权版本为 {revision}。")


if __name__ == "__main__":
    main()
