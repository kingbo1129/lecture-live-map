"""把 WebLLM 预编译模型的全部文件续传下载到本地（镜像速度忽快忽慢，单个连接会卡住，所以多线程 + 断点续传）。

用法：python fetch_model.py Qwen3-4B-q4f16_1-MLC [并存数]
"""
import json
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MIRROR = "https://hf-mirror.com"
ROOT = Path("/tmp/llm-web-probe/models")


def fetch(repo: str, name: str, retries: int = 12) -> int:
    out = ROOT / repo / name
    out.parent.mkdir(parents=True, exist_ok=True)
    url = f"{MIRROR}/mlc-ai/{repo}/resolve/main/{name}"
    for attempt in range(retries):
        have = out.stat().st_size if out.exists() else 0
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", **({"Range": f"bytes={have}-"} if have else {})})  # 镜像站拦 Python 默认的 User-Agent
        try:
            with urllib.request.urlopen(req, timeout=60) as res, out.open("ab" if have and res.status == 206 else "wb") as f:
                if have and res.status != 206:
                    have = 0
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
            print(f"  {name}: 第 {attempt + 1} 次中断（{exc.__class__.__name__} {exc.code}），已 {have >> 20} MB，续传", flush=True)
            time.sleep(3 + attempt * 2)
        except OSError as exc:
            print(f"  {name}: 第 {attempt + 1} 次中断（{exc.__class__.__name__}），已 {have >> 20} MB，续传", flush=True)
            time.sleep(3 + attempt * 2)
    raise SystemExit(f"{name} 一直下不完")


def main() -> None:
    repo = sys.argv[1]
    workers = int(sys.argv[2]) if len(sys.argv) > 2 else 6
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


if __name__ == "__main__":
    main()
