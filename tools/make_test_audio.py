"""生成测试用的“课堂音频”：把一段文字按句合成语音，句间留出老师正常会有的停顿。

用法：
    .venv/bin/python tools/make_test_audio.py 文本.txt 输出.wav [句间停顿秒数]

只用 macOS 自带的语音合成（say），不需要联网。真实录音里老师句间通常停 0.4–1 秒，
所以这里默认 0.55 秒；一口气直接合成出来的音频句间只有 0.3 秒，不像真人。
"""
import re
import subprocess
import sys
import tempfile
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

SR = 16000


def main() -> None:
    text_path, out_path = Path(sys.argv[1]), Path(sys.argv[2])
    pause = float(sys.argv[3]) if len(sys.argv) > 3 else 0.55
    text = re.sub(r"\s+", "", text_path.read_text(encoding="utf-8"))
    sentences = [s for s in re.findall(r"[^。！？]+[。！？]?", text) if s]

    def synth(args):
        i, sent = args
        target = tmp / f"s{i:03d}.wav"
        subprocess.run(["say", "-v", "Tingting", "-o", str(target), "--data-format=LEI16@16000", "-f", "-"],  # noqa: E501
                       input=sent, text=True, check=True, capture_output=True)
        with wave.open(str(target)) as w:
            return w.readframes(w.getnframes())

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        with ThreadPoolExecutor(max_workers=6) as pool:
            pieces = list(pool.map(synth, enumerate(sentences)))
    gap = b"\x00\x00" * int(pause * SR)
    head = b"\x00\x00" * int(0.3 * SR)
    body = head + gap.join(pieces) + gap
    with wave.open(str(out_path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(body)
    seconds = len(body) / 2 / SR
    print(f"{len(sentences)} 句，{seconds:.1f} 秒 → {out_path}")


if __name__ == "__main__":
    main()
