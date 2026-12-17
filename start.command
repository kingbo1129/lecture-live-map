#!/bin/bash
# macOS：双击这个文件即可启动本地助手，并自动打开浏览器。
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "还没有安装。请先在这个文件夹里运行：  bash install.sh"
  read -r -p "按回车键关闭"
  exit 1
fi
exec .venv/bin/python run.py 8765
