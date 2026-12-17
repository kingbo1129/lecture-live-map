#!/bin/bash
# 课堂实时导图 · 本地助手安装脚本（macOS / Linux）
#
#   bash install.sh
#
# 做三件事：建 Python 环境、装依赖、预先下载识别模型（约 460 MB）。
# 装好以后双击 start.command（或运行 .venv/bin/python run.py）就能打开页面。
# Windows 的安装步骤见 README.md 的“给同学：安装本地版”。

set -e
cd "$(dirname "$0")"

say() { printf '\n\033[1;34m== %s\033[0m\n' "$*"; }

say "1 / 3  找 Python（需要 3.10 或更新）"
PY=""
for c in python3 python3.13 python3.12 python3.11 python3.10; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
    PY=$c; break
  fi
done
if [ -z "$PY" ]; then
  echo "没有找到 3.10 或更新的 Python。请先到 https://www.python.org/downloads/ 安装（安装时勾选“加入 PATH”），再运行一次本脚本。"
  exit 1
fi
echo "用 $PY（$("$PY" -c 'import platform; print(platform.python_version())')）"

say "2 / 3  建立运行环境并安装依赖"
if [ ! -x .venv/bin/python ]; then
  "$PY" -m venv .venv
fi
if ! .venv/bin/python -m pip install -q --upgrade pip 2>/dev/null; then
  echo "（升级 pip 没有成功，不影响使用）"
fi
if ! .venv/bin/python -m pip install -q -r requirements.txt; then
  echo "默认下载源没有装上，改用国内的清华镜像再试一次……"
  .venv/bin/python -m pip install -q -r requirements.txt --index-url https://pypi.tuna.tsinghua.edu.cn/simple
fi
echo "依赖已装好"

say "3 / 3  预先下载语音识别模型（small，约 460 MB）"
if [ -z "$HF_ENDPOINT" ]; then
  if curl -s -m 8 -o /dev/null https://huggingface.co; then
    echo "从 huggingface.co 下载"
  else
    echo "连不上 huggingface.co，改用国内镜像 hf-mirror.com"
    export HF_ENDPOINT=https://hf-mirror.com
  fi
fi
.venv/bin/python - <<'EOF'
from faster_whisper import WhisperModel
WhisperModel("small", device="cpu", compute_type="int8")
print("识别模型已下载")
EOF

say "装好了"
if command -v ollama >/dev/null 2>&1; then
  echo "检测到 Ollama。整理课堂内容用的大模型可以在页面的“大脑”设置里选；"
  echo "还没有模型时先运行：  ollama pull qwen3.5:4b"
else
  echo "整理课堂内容需要一个“大脑”，两种办法任选其一："
  echo "  · 安装 Ollama（https://ollama.com），再运行：  ollama pull qwen3.5:4b"
  echo "  · 或者在页面的“大脑”设置里填自己的云端 API（OpenAI 兼容格式）"
fi
echo
echo "启动：双击 start.command，或者运行  .venv/bin/python run.py"
echo "然后会自动打开 http://localhost:8765 ，点“课件”上传课件，再点“开始上课”。"
