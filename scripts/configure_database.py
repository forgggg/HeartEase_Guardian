"""Prompt locally for database credentials. No secrets in arguments, logs or shell history."""
import configparser
import getpass
import os
import subprocess
import sys
import tempfile
from pathlib import Path

FILE = Path(__file__).resolve().parents[1] / "config/database.local.ini"


def prompt(label, hidden=False):
    if sys.platform == "darwin" and not sys.stdin.isatty():
        # Only the constant prompt is an argument. The response stays in a private pipe.
        script = (
            'set answer to display dialog "' + label + '" with title "西理长风 · 配置本机 MySQL" '
            'default answer "" buttons {"取消", "继续"} default button "继续" cancel button "取消" '
            + ('with hidden answer ' if hidden else '') + 'giving up after 300\n'
            'if gave up of answer then error number -128\nreturn text returned of answer'
        )
        result = subprocess.run(["/usr/bin/osascript", "-e", script], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=310)
        if result.returncode:
            raise KeyboardInterrupt
        return result.stdout.decode("utf-8").removesuffix("\n")
    if not sys.stdin.isatty():
        raise RuntimeError("请在本机终端执行。")
    return getpass.getpass(label + " ") if hidden else input(label + " ")


def configure(path=FILE):
    if path.is_symlink() or not path.is_file():
        raise RuntimeError("请先创建 config/database.local.ini。")
    before = path.read_bytes()
    parser = configparser.ConfigParser(interpolation=None, delimiters=("=",))
    parser.read_string(before.decode("utf-8-sig"))
    section = parser["datasource"]
    if section.get("username") and section.get("password"):
        raise RuntimeError("已填写数据库凭据，保留原配置。")
    username = prompt("请输入 MySQL 用户名。建议使用只读账号。")
    password = prompt("请输入 MySQL 密码。只保存到 config/database.local.ini，不会在此步骤联网。", True)
    for value in (username, password):
        if not value or value.strip() != value or any(c in value for c in "\r\n\0"):
            raise RuntimeError("输入为空或含首尾空白、换行，未修改配置。")
    section["username"], section["password"] = username, password
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            parser.write(file)
        if path.read_bytes() != before:
            raise RuntimeError("填写期间文件已修改，保留原配置。")
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        configure()
    except RuntimeError as error:
        sys.exit(str(error))
    except (KeyboardInterrupt, EOFError, subprocess.TimeoutExpired):
        sys.exit("本机输入已取消，配置未修改。")
    except Exception:
        sys.exit("本机配置未保存，请核对文件格式及权限。")
    print("已在本机保存数据库凭据。")
