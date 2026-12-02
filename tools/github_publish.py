"""GitHub 发布脚本：建仓库、推送、开 GitHub Pages、上传浏览器模型到发布文件。

用法：
    .venv/bin/python tools/github_publish.py status            看仓库、Pages、发布文件的状态
    .venv/bin/python tools/github_publish.py create            建公开仓库（已存在就跳过）并推送 main
    .venv/bin/python tools/github_publish.py pages             把 main 里的 web/ 内容发布到 gh-pages 分支，并开 Pages
    .venv/bin/python tools/github_publish.py upload-model      把 data/web-models/<模型> 上传到发布文件（标签 resolve/main）
    .venv/bin/python tools/github_publish.py all

凭据：用 git 自己存的 GitHub 登录（钥匙串里的），脚本不会把令牌打印出来。
模型放在 GitHub 的“发布文件”（Releases）里，标签名 resolve/main，地址是 .../releases/download/resolve/main/<文件名>。
注意：网页取不到它（GitHub 的发布文件没有跨域许可头），所以在线版页面从 huggingface.co 下模型；
这里的文件只供手动下载（用浏览器或命令行），再放进本地助手的 data/web-models/。
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OWNER, REPO = "kingbo1129", "lecture-live-map"
SITE = f"https://{OWNER}.github.io/{REPO}/"
API = "https://api.github.com"
MODEL_DIR = ROOT / "data" / "web-models" / "Qwen3.5-2B-q4f16_1-MLC"
TAG = "resolve/main"


def git(*args, check=True, capture=False):
    return subprocess.run(["git", *args], cwd=ROOT, check=check, text=True, capture_output=capture)


def token():
    out = subprocess.run(["git", "credential", "fill"], cwd=ROOT, input="protocol=https\nhost=github.com\n\n",
                         text=True, capture_output=True, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    for line in out.stdout.splitlines():
        if line.startswith("password="):
            return line[len("password="):].strip()
    sys.exit("没有找到 git 保存的 GitHub 登录。先在本机 git 登录一次（或在钥匙串里存好）再运行。")


def api(method, path, body=None, raw=None, ctype="application/json", headers=None):
    req = urllib.request.Request(API + path, method=method, data=raw if raw is not None else (json.dumps(body).encode() if body is not None else None))
    req.add_header("Authorization", f"Bearer {TOKEN}")
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("User-Agent", "lecture-live-map-publish")
    if raw is not None: req.add_header("Content-Type", ctype)
    for k, v in (headers or {}).items(): req.add_header(k, v)
    def parse(data):
        try: return json.loads(data)
        except ValueError: return None
    for attempt in range(6):
        try:
            with urllib.request.urlopen(req, timeout=1800) as res:
                return res.status, parse(res.read()), dict(res.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, parse(exc.read()) or {}, dict(exc.headers)
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            # 代理偶尔会断开连接（502 Bad Gateway）：等一会儿再试
            if attempt == 5:
                return 0, {"message": f"网络错误：{exc}"}, {}
            wait = 15 * (attempt + 1)
            print(f"  网络断了（{str(exc)[:80]}），{wait} 秒后重试", flush=True)
            time.sleep(wait)


def repo():
    code, body, _ = api("GET", f"/repos/{OWNER}/{REPO}")
    return body if code == 200 else None


def step_create():
    info = repo()
    if not info:
        code, body, _ = api("POST", "/user/repos", {"name": REPO, "private": False,
            "description": "课堂实时导图：上课时实时把老师讲的内容结构化呈现（大纲树、讲解点、术语卡、关系链、字幕）"})
        if code not in (201,):
            sys.exit(f"建仓库失败（{code}）：{body.get('message')} {body.get('errors') or ''}")
        print("已建公开仓库", body["html_url"])
    else:
        print("仓库已存在", info["html_url"], "私有" if info["private"] else "公开")
    git("remote", "remove", "origin", check=False)
    git("remote", "add", "origin", f"https://github.com/{OWNER}/{REPO}.git")
    out = git("push", "-u", "origin", "main", capture=True)
    print(out.stderr.strip().splitlines()[-1] if out.stderr.strip() else "main 已推送")


def step_pages():
    """把 web/ 的内容单独作为一个分支 gh-pages 推上去（GitHub Pages 从这个分支的根目录发布）。"""
    git("fetch", "-q", "origin")
    git("branch", "-D", "site-split", check=False)
    subprocess.run(["git", "subtree", "split", "-P", "web", "-b", "site-split"], cwd=ROOT, check=True, capture_output=True)
    out = subprocess.run(["git", "log", "--oneline", "origin/gh-pages..site-split"], cwd=ROOT, capture_output=True, text=True) \
        if git("rev-parse", "-q", "--verify", "origin/gh-pages", check=False).returncode == 0 else None
    if out is not None and not out.stdout.strip():
        print("gh-pages 和 web/ 一致，不用推")
    else:
        git("push", "-f", "origin", "site-split:refs/heads/gh-pages", capture=True)
        print("gh-pages 已推送")
    git("branch", "-D", "site-split", check=False)
    code, body, _ = api("GET", f"/repos/{OWNER}/{REPO}/pages")
    if code == 404:
        code, body, _ = api("POST", f"/repos/{OWNER}/{REPO}/pages", {"source": {"branch": "gh-pages", "path": "/"}})
        print("开 Pages：", code, body.get("message") or body.get("html_url") or "")
    elif code == 200:
        want = {"branch": "gh-pages", "path": "/"}
        if body.get("source") != want:
            code, body, _ = api("PUT", f"/repos/{OWNER}/{REPO}/pages", {"source": want})
            print("Pages 改成从 gh-pages 发布：", code, body.get("message") or "")
        else:
            print("Pages 已开着，来源就是 gh-pages")
    else:
        print("查 Pages 失败：", code, body)
    print("网址：", SITE)


def curl_upload(url, path, name):
    """用 curl 上传（urllib 经代理上传时连接总被 502 断开，curl 没有这个问题）。令牌放在临时文件里给 curl 读，不进命令行。"""
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".hdr", delete=False) as fh:
        fh.write(f"Authorization: Bearer {TOKEN}\nContent-Type: application/octet-stream\nUser-Agent: lecture-live-map-publish\n")
        hdr = fh.name
    try:
        r = subprocess.run(["curl", "-s", "-m", "3600", "-X", "POST", "-H", f"@{hdr}", "--data-binary", f"@{path}", "-o", "/dev/null",
                            "-w", "%{http_code} %{time_total}", url.split("{")[0] + f"?name={name}"], capture_output=True, text=True)
        code, secs = (r.stdout.split() + ["?", "?"])[:2]
        return int(code) if code.isdigit() else 0, float(secs) if secs.replace(".", "").isdigit() else 0
    finally:
        os.unlink(hdr)


def step_upload():
    files = sorted((p for p in MODEL_DIR.iterdir() if p.is_file()), key=lambda p: p.stat().st_size)   # 小的先传
    if not files:
        sys.exit(f"没有模型文件：{MODEL_DIR}")
    code, rel, _ = api("GET", f"/repos/{OWNER}/{REPO}/releases/tags/{TAG}")
    if code != 200:
        code, rel, _ = api("POST", f"/repos/{OWNER}/{REPO}/releases", {"tag_name": TAG, "name": "浏览器自带模型 Qwen3.5-2B",
            "body": "网页版“浏览器自带模型”用的文件。标签名固定为 resolve/main，页面按这个名字拼地址，不要改。", "target_commitish": "main"})
        if code not in (200, 201):
            sys.exit(f"建发布失败（{code}）：{rel.get('message')}")
    have = {a["name"]: a for a in api("GET", f"/repos/{OWNER}/{REPO}/releases/{rel['id']}/assets?per_page=100", None)[1] or []}
    for path in files:
        if path.name in have and have[path.name].get("size") == path.stat().st_size:
            print("  已有", path.name, flush=True)
            continue
        size = path.stat().st_size
        for attempt in range(8):
            code, secs = curl_upload(rel["upload_url"], path, path.name)
            if code in (200, 201):
                print(f"  上传 {path.name}（{size / 1e6:.1f} MB）第 {attempt + 1} 次成功，用时 {secs:.0f} 秒", flush=True)
                break
            print(f"  {path.name} 第 {attempt + 1} 次失败（{code}，{secs:.0f} 秒），10 秒后重试", flush=True)
            time.sleep(10)
        else:
            sys.exit(f"{path.name} 上传失败 8 次，退出")
    print("模型文件上传完成", flush=True)


def step_status():
    info = repo()
    if not info:
        print("仓库还不存在"); return
    print("仓库", info["html_url"], "私有" if info["private"] else "公开")
    code, body, _ = api("GET", f"/repos/{OWNER}/{REPO}/pages")
    print("Pages：", "没开" if code == 404 else (body.get("html_url"), body.get("source")))
    code, rel, _ = api("GET", f"/repos/{OWNER}/{REPO}/releases/tags/{TAG}")
    if code == 200:
        assets = api("GET", f"/repos/{OWNER}/{REPO}/releases/{rel['id']}/assets?per_page=100", None)[1] or []
        print("发布文件：", len(assets), "个，共", round(sum(a["size"] for a in assets) / 1e9, 2), "GB")
    else:
        print("发布文件：还没有")


if __name__ == "__main__":
    TOKEN = token()
    steps = {"status": step_status, "create": step_create, "pages": step_pages, "upload-model": step_upload}
    names = sys.argv[1:] or ["status"]
    if names == ["all"]:
        names = ["create", "pages", "upload-model"]
    for name in names:
        print(f"== {name}")
        steps[name]()
