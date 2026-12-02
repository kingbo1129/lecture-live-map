"""端到端自动测试：把一段音频按接近实时的速度送进本地服务，检查整条链路。

用法（先启动服务：python3 run.py 8765 --no-open）：
    .venv/bin/python tools/e2e_live.py [音频.wav] [倍速] [结束后等待秒数] [识别用 cpu 或 mps]

音频用系统语音合成生成，例如：
    say -v Tingting -o /tmp/lecture-audio/t1.wav --data-format=LEI16@16000 -f 文本.txt
"""
import json
import sys
import time
import urllib.request
import wave

BASE = "http://localhost:8765"
COURSE = "cds701-lec3"
FILLERS = ("呃", "嗯", "额")


def call(path: str, body=None, ctype: str = "application/json") -> dict:
    data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data, headers={"Content-Type": ctype}, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=300) as res:
        return json.loads(res.read().decode("utf-8"))


def normalize(text: str) -> str:
    out = []
    for ch in text.lower():
        if ch in FILLERS:
            continue
        if ch.strip() and not ("，。！？、；：“”‘’（）,.!?;:\"'()~%～-".find(ch) >= 0):
            out.append(ch)
    return "".join(out)


def cer(ref: str, hyp: str) -> float:
    """字符错误率 = 编辑距离 / 参考长度。"""
    ref, hyp = list(ref), list(hyp)
    if not ref:
        return 0.0
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i]
        for j, h in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h)))
        prev = cur
    return prev[-1] / len(ref)


def main() -> None:
    audio_path = sys.argv[1] if len(sys.argv) > 1 else "/tmp/lecture-audio/t1.wav"
    speed = float(sys.argv[2]) if len(sys.argv) > 2 else 1.0
    ref_text = open("/tmp/lecture-audio/t1.txt", encoding="utf-8").read()

    device = sys.argv[4] if len(sys.argv) > 4 else "cpu"
    call("/api/settings", {"asr": {"engine": "local-whisper", "model": "small", "device": device},
                           "brain": {"engine": "ollama", "url": "http://localhost:11434", "model": "qwen3.5-9b:q5km"}})
    started = call("/api/live/start", {"course": COURSE})
    print("start:", {k: started.get(k) for k in ("ok", "session_id", "error")})

    w = wave.open(audio_path)
    pcm = w.readframes(w.getnframes())
    chunk = 4096 * 2  # 0.256 秒一块，和浏览器送来的一样大
    total = len(pcm) / 2 / 16000
    t0 = time.time()
    for i in range(0, len(pcm), chunk):
        call("/api/live/audio", pcm[i:i + chunk], "application/octet-stream")
        remaining = (time.time() - t0) * speed
        target = (i + chunk) / 2 / 16000
        if remaining < target:
            time.sleep((target - remaining) / speed)
    feed_wall = time.time() - t0
    print(f"fed {total:.1f}s of audio in {feed_wall:.1f}s wall time")
    time.sleep(float(sys.argv[3]) if len(sys.argv) > 3 else 45)

    state = call("/api/live/state?since=0")
    events = state["events"]
    summary = call("/api/live/stop", {})
    print("stop:", json.dumps({k: v for k, v in summary.items() if k != "events"}, ensure_ascii=False))

    sentences = [e for e in events if e["type"] == "sentence"]
    instructions = [e for e in events if e["type"] == "instruction"]
    errors = [e for e in events if e["type"] == "brain_error"]
    raw = "".join(s["raw"] for s in sentences)
    corrected = "".join("".join(p["t"] for p in s["parts"]) for s in sentences)
    print(f"\n句子 {len(sentences)} 条，指令 {len(instructions)} 条，大脑失败 {len(errors)} 次")
    print(f"识别字符错误率：原始 {cer(normalize(ref_text), normalize(raw)):.1%}，术语纠正后 {cer(normalize(ref_text), normalize(corrected)):.1%}")
    print(f"术语自动纠正 {sum(len(s['changes']) for s in sentences)} 处")
    asr = [s["asr_ms"] for s in sentences]
    if asr:
        print(f"每句话语识别耗时：平均 {sum(asr) / len(asr):.0f} ms，最大 {max(asr)} ms")
    bm = [i["brain_ms"] for i in instructions]
    if bm:
        print(f"大脑耗时：平均 {sum(bm) / len(bm) / 1000:.1f} s，最大 {max(bm) / 1000:.1f} s；重试后成功 {sum(1 for i in instructions if i.get('attempts') == 2)} 次")
    lags = []
    by_idx = {s["idx"]: s for s in sentences}
    for ins in instructions:
        last = by_idx.get(ins["s"][1])
        if last:
            lags.append(ins["t"] - last["t"])
    if lags:
        print(f"从这段话的最后一句出来，到结构更新：平均 {sum(lags) / len(lags):.1f} s，最大 {max(lags):.1f} s")
    slides = [i["slide"] for i in instructions if i.get("slide")]
    print(f"课件定位：{len(slides)}/{len(instructions)} 条指令有结果，其中按内容匹配 {sum(1 for s in slides if s['source'] == 'content')} 条")
    added = [n for i in instructions for n in i["instruction"]["add"]]
    targets = [i["instruction"]["at"] for i in instructions]
    print(f"大脑高亮了 {len(set(targets))} 个不同节点：{', '.join(dict.fromkeys(targets))}")
    print(f"新增节点 {len(added)} 个：{'；'.join(n['title'] for n in added) or '无'}")
    print(f"术语卡出现 {sum(1 for i in instructions if i['instruction']['terms'])} 次，关系链 {sum(len(i['instruction']['relations']) for i in instructions)} 条")
    for e in errors:
        print("  大脑失败：", e["message"][:160])
    print("\n前 12 条指令：")
    for ins in instructions[:12]:
        it = ins["instruction"]
        print(f"  句 {ins['s']}  高亮 {it['at']:14s} 新增 {len(it['add'])}  {it['point'][:46]}")
    print("\n前 8 句转写：")
    for s in sentences[:8]:
        print(f"  [{s['t_start']:6.1f}] {s['raw']}")


if __name__ == "__main__":
    main()
