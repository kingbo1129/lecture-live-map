"""把浏览器里要用的模型文件下载到本地（data/web-models/），上课时由本地助手直接提供给页面，不再依赖网络。

国内直连不上 huggingface.co，走 hf-mirror.com；它的速度忽快忽慢，单个连接会卡住，所以多线程 + 断点续传。
浏览器里直接从镜像下载会在中途卡住，所以用这个脚本先下好。

用法：
    .venv/bin/python tools/fetch_web_model.py            # 默认下载 Qwen3.5 2B（约 1 GB）
    .venv/bin/python tools/fetch_web_model.py Qwen3.5-4B-q4f16_1-MLC

模型文件来自 WebLLM 的预编译仓库（mlc-ai/<模型名>），网页由 app/server.py 以 /web-models/<模型名>/resolve/main/... 提供。
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MIRROR = os.environ.get("WEB_MODEL_MIRROR", "https://hf-mirror.com")
ROOT = Path(__file__).resolve().parents[1] / "data" / "web-models"
DEFAULT = "Qwen3.5-2B-q4f16_1-MLC"


def fetch(repo: str, name: str, retries: int = 15) -> int:
    out = ROOT / repo / name
    out.parent.mkdir(parents=True, exist_ok=True)
    url = f"{MIRROR}/mlc-ai/{repo}/resolve/main/{name}"
    have = 0
    for attempt in range(retries):
        have = out.stat().st_size if out.exists() else 0
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", **({"Range": f"bytes={have}-"} if have else {})})  # 镜像站拦 Python 默认的 User-Agent
        try:
            with urllib.request.urlopen(req, timeout=60) as res, out.open("ab" if have and res.status == 206 else "wb") as f:
                while True:
                    chunk = res.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
                    have += len(chunk)
            if not have:
                raise OSError("空文件")
            return out.stat().st_size
        except urllib.error.HTTPError as exc:
            if exc.code == 416:  # 已经下完了
                exc.read()
                return out.stat().st_size
            print(f"  {name}: 第 {attempt + 1} 次中断（HTTP {exc.code}），已 {have >> 20} MB，续传", flush=True)
            time.sleep(3 + attempt * 2)
        except OSError as exc:
            print(f"  {name}: 第 {attempt + 1} 次中断（{exc.__class__.__name__}），已 {have >> 20} MB，续传", flush=True)
            time.sleep(3 + attempt * 2)
    raise SystemExit(f"{name} 一直下不完")


def main() -> None:
    repo = sys.argv[1] if len(sys.argv) > 1 else DEFAULT
    workers = 6
    with urllib.request.urlopen(f"{MIRROR}/api/models/mlc-ai/{repo}", timeout=60) as res:
        names = [s["rfilename"] for s in json.load(res)["siblings"] if not s["rfilename"].startswith(".")]
    t0 = time.time()
    with ThreadPoolExecutor(workers) as pool:
        sizes = list(pool.map(lambda n: fetch(repo, n), names))
    total = sum(sizes) >> 20
    print(f"{repo}: {len(names)} 个文件，共 {total} MB，用时 {time.time() - t0:.0f} 秒，平均 {total / max(time.time() - t0, 1):.1f} MB/s")
    (ROOT / repo / "resolve").mkdir(exist_ok=True)
    link = ROOT / repo / "resolve" / "main"
    if not link.exists():
        link.symlink_to("..")  # WebLLM 会在模型地址后面自动接 /resolve/main/
    print(f"已放到 {ROOT / repo}。启动本地助手后，页面从 /web-models/ 取模型，浏览器会缓存一份。")


if __name__ == "__main__":
    main()
