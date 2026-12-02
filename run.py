"""启动课堂实时导图。

用法：
    python3 run.py                 # 默认端口 8765，并自动打开浏览器
    python3 run.py 9000            # 指定端口
    python3 run.py --no-open       # 不自动打开浏览器

如果工程里有虚拟环境（.venv），会自动改用它的解释器，因为语音识别引擎装在那里。
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
venv_python = ROOT / ".venv" / "bin" / "python"


def _reexec_into_venv() -> None:
    if not venv_python.exists():
        return
    try:
        same = Path(sys.executable).resolve() == venv_python.resolve()
    except OSError:
        same = False
    if not same:
        os.execv(str(venv_python), [str(venv_python)] + sys.argv)


if __name__ == "__main__":
    _reexec_into_venv()
    os.chdir(ROOT)
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    from app.server import serve
    serve(int(args[0]) if args and args[0].isdigit() else 8765,
          open_browser="--no-open" not in sys.argv[1:])
