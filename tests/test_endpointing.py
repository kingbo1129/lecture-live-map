"""断句测试：用合成语音检查 (1) 讲话没有被丢 (2) 句子是在停顿处切开的 (3) 杂音不会误触发。

用法：.venv/bin/python tests/test_endpointing.py
需要先运行 tools/make_test_audio.py 生成 /tmp/lecture-audio/t1.wav（带停顿）。
"""
import sys
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.live import Endpointing, FRAME  # noqa: E402

SR = 16000


def load(path):
    with wave.open(str(path)) as w:
        raw = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
    return raw


def run(raw, chunk):
    ep = Endpointing()
    utts, pos = [], 0
    while pos < len(raw):
        for u in ep.feed(raw[pos:pos + chunk], pos / SR):
            utts.append((u.t_start, u.t_start + len(u.samples) / SR))
        pos += chunk
    for u in ep.flush():
        utts.append((u.t_start, u.t_start + len(u.samples) / SR))
    return utts


def speech_mask(raw):
    n = len(raw) // FRAME
    fr = raw[:n * FRAME].reshape(n, FRAME)
    db = 20 * np.log10(np.sqrt((fr ** 2).mean(1)) + 1e-9)
    return db > -45  # 合成语音的静音是数字静音，高于 -45 dB 的一定是讲话


def coverage(raw, utts):
    mask = speech_mask(raw)
    inside = np.zeros(len(mask), bool)
    for a, b in utts:
        inside[int(a * 1000 / 20):int(np.ceil(b * 1000 / 20))] = True
    return mask[inside].sum() / max(1, mask.sum()), (inside.sum() - mask[inside].sum()) / max(1, inside.sum())


def main():
    source = Path("/tmp/lecture-audio/t1.wav")
    if not source.exists():
        sys.exit("没有测试音频，先运行 tools/make_test_audio.py")
    raw = load(source)
    for chunk in (8000, 4096, 1600, 1024):
        utts = run(raw, chunk)
        durs = np.array([b - a for a, b in utts])
        cov, pad = coverage(raw, utts)
        print(f"块大小 {chunk:5d}：{len(utts):3d} 段，时长 中位 {np.median(durs):.1f}s 最长 {durs.max():.1f}s，"
              f"讲话保留 {cov:.1%}，段内静音占比 {pad:.1%}，阈值 {Endpointing()._threshold():.0f} dB")
        assert cov >= 0.97, "讲话内容被丢了"
        assert durs.max() <= 14.3, "有超过上限的段"
        assert len(utts) >= 15, "切得太少"
    # 只有噪声的“教室”：不应该产出任何话语
    rng = np.random.default_rng(0)
    noise = rng.normal(0, 0.0005, SR * 20).astype(np.float32)
    assert run(noise, 8000) == [], "纯噪声不该触发"
    # 一声短促的杂音（翻书、咳嗽 0.2 秒）后才是讲话：杂音不该单独成句，讲话不能丢开头
    click = np.zeros(SR * 3, np.float32)
    click[SR:SR + int(0.2 * SR)] = 0.3 * np.sin(2 * np.pi * 800 * np.arange(int(0.2 * SR)) / SR)
    mixed = np.concatenate([click, raw[: SR * 12]])
    utts = run(mixed, 8000)
    cov, _ = coverage(mixed, utts)
    assert utts and utts[0][0] >= 2.9 and cov >= 0.95, utts[:3]
    # 停顿很短（0.3 秒）、几乎不停口的讲话：靠“说久了遇到换气就切”，内容也不能丢
    dense = Path("/tmp/lecture-audio/t1-dense.wav")
    if dense.exists():
        draw = load(dense)
        utts = run(draw, 8000)
        cov, _ = coverage(draw, utts)
        durs = np.array([b - a for a, b in utts])
        print(f"几乎不停口：{len(utts)} 段，最长 {durs.max():.1f}s，讲话保留 {cov:.1%}")
        assert cov >= 0.97 and durs.max() <= 14.3, "不停口的讲话被丢了"
    print("断句测试通过")


if __name__ == "__main__":
    main()
