"""Install Codex CLI on Linux, WSL or macOS, and optionally sign in."""

import argparse
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from ._common import add_proxy, entry, find_codex, proxy_env


INSTALLER = "https://chatgpt.com/codex/install.sh"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_proxy(parser)
    parser.add_argument("--upgrade", action="store_true", help="即使已安装，也重新运行官方安装器")
    login = parser.add_mutually_exclusive_group()
    login.add_argument("--login", action="store_true", help="用浏览器登录 ChatGPT")
    login.add_argument("--device-auth", action="store_true", help="在浏览器中输入设备登录码")
    args = parser.parse_args()
    env = proxy_env(args.proxy)
    try:
        codex = find_codex("codex")
    except ValueError:
        codex = None
    if not codex or args.upgrade:
        if sys.platform not in ("linux", "darwin"):
            parser.error("请在 WSL Ubuntu、Linux 或 macOS 中运行安装器。")
        with TemporaryDirectory(prefix="codex-installer-") as temp:
            installer = Path(temp) / "install.sh"
            subprocess.run(["curl", "-fsSL", "--connect-timeout", "20", "--max-time", "90",
                            "-o", str(installer), INSTALLER], env=env, check=True)
            # Keep the installer's optional interactive launch separate from installation.
            subprocess.run(["sh", str(installer)], stdin=subprocess.DEVNULL, env=env, check=True)
        codex = find_codex("codex")
    subprocess.run([codex, "--version"], env=env, check=True)
    if args.login or args.device_auth:
        command = [codex, "login"]
        if args.device_auth:
            command.append("--device-auth")
        subprocess.run(command, env=env, check=True)
        subprocess.run([codex, "login", "status"], env=env, check=True)
    else:
        status = subprocess.run([codex, "login", "status"], env=env, check=False).returncode
        if status:
            print("尚未登录。可再次运行本脚本并传入 --login。")
    return 0


if __name__ == "__main__":
    raise SystemExit(entry(main))
