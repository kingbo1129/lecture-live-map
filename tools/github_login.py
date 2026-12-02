"""在本机登录 GitHub（只需一次）：提示粘贴访问令牌（不显示、不进聊天记录），先向 GitHub 验证，
对了才交给 git 存进系统钥匙串。之后推送、开 Pages、上传模型都由 tools/github_publish.py 自动完成。

用法：
    .venv/bin/python tools/github_login.py

令牌在 https://github.com/settings/tokens 生成（Tokens (classic)，勾 repo 和 workflow）。
"""
import getpass
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    print("请粘贴 GitHub 访问令牌（输入不会显示，粘贴后直接回车）：")
    token = getpass.getpass("").strip()
    if not token:
        sys.exit("没有输入令牌。")
    if not (token.startswith("ghp_") or token.startswith("github_pat_")):
        print("提示：令牌一般以 ghp_ 或 github_pat_ 开头。你输入的开头是：" + token[:4] + "…，如果不是令牌（比如是账号密码），请重新生成令牌。")
    req = urllib.request.Request("https://api.github.com/user", headers={"Authorization": f"Bearer {token}", "User-Agent": "lecture-live-map"})
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            me = json.loads(res.read())
            scopes = res.headers.get("X-OAuth-Scopes", "")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = (json.loads(exc.read()).get("message") or "")
        except Exception:
            pass
        sys.exit(f"令牌不对（HTTP {exc.code}）：{detail or exc.reason}\n"
                 "常见原因：粘贴的是账号密码而不是令牌；令牌没复制完整；令牌已过期或被撤销。")
    print(f"令牌有效：登录为 {me['login']}，权限：{scopes or '（没有返回权限列表）'}")
    if me["login"] != "kingbo1129":
        print("注意：这个令牌属于另一个账号，推送会失败。")
    subprocess.run(["git", "credential", "approve"], cwd=ROOT,
                   input=f"protocol=https\nhost=github.com\nusername={me['login']}\npassword={token}\n\n", text=True, check=True)
    print("已存进系统钥匙串。回到 WorkBuddy 说一声“登录好了”即可。")


if __name__ == "__main__":
    main()
