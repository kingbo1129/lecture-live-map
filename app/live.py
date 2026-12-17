"""实时会话：声音进来 → 切成一句句话语 → 识别 → 纠正术语 → 交给大脑 → 推给页面。

每句话、每条指令都即时落盘，中途崩溃也不丢已经识别的内容。
线程分工：
    HTTP 线程    只负责收音频块（feed_audio）
    识别线程     从队列里取话语，调用识别引擎
    大脑线程     攒够一段新文字后调用大脑，把指令套用到结构上
    SSE 线程     每个打开的页面一个，把事件推给页面
"""
import bisect
import json
import re
import queue
import threading
import time
import wave
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .asr import SR, make_engine, pcm_bytes_to_float
from .brain import ASIDE_ID, UNCLEAR_ID, make_brain, normalize, validate_instruction
from .course import Course
from .segmenter import split_sentences
from .slide_locator import SlideLocator
from .term_corrector import TermCorrector

MIN_CHARS_FOR_BRAIN = 160   # 攒够这么多字就叫一次大脑（约 40 秒的话；看得多一点，判断才准）
MAX_WAIT_FOR_BRAIN = 12.0   # 或者离这一段第一句出来超过这么多秒（老师停下来不说了，就别再等）
MIN_BRAIN_CHARS = 25       # 停下来时攒下的话不到这么多字，就不打扰大脑了（太短的话它只能猜），只按内容定位课件页
MAX_UTTERANCE = 14.0        # 一句话最长这么久，到点强制切开
LONG_UTTERANCE = 7.0        # 已经说了这么久之后，短一点的停顿就可以切
MIN_SPEECH = 0.5            # 至少说了这么久才算真的在讲话
MIN_SILENCE = 0.6           # 开头阶段：静这么久算说完一句
SHORT_SILENCE = 0.35        # 说了很久以后：静这么久就切，字幕出得更快
ASIDE_TITLE = "课堂插话"
MAX_ADDS_PER_INSTRUCTION = 1  # 一段话最多记一个新节点：记得太多会把大纲撑乱，模型作答也更慢
FRAME = 320                 # 20 毫秒一格，按它算音量
NOISE_WINDOW_SEC = 8.0      # 噪声底：最近这么久里偏安静的那一成
NOISE_PERCENTILE = 10
MARGIN_DB = 9.0             # 比噪声底高这么多算人在说话
ABS_FLOOR_DB = -50.0        # 阈值最低不低于这个值，避免把数字静音当成噪声


@dataclass
class Utterance:
    samples: np.ndarray
    t_start: float


class Endpointing:
    """按音量把连续的声音切成一句句话语（按 20 毫秒的细帧判断）。

    噪声底取最近 8 秒里最安静的一成帧：教室里有人走动、翻书时它会跟着抬高，
    比噪声底高 9 dB 以上算人在说话。一句话里音量会忽高忽低，所以：
      - 开始讲话：最近 0.4 秒里有一半左右的帧有声，才算真的开口；
      - 讲完一句：要连续安静一段时间。话还短时等 0.6 秒；已经说了 7 秒以上，
        0.35 秒的换气就够，这样字幕出得更及时。
    """

    def __init__(self, sr: int = SR):
        self.sr = sr
        self.frame = max(1, round(sr * FRAME / 16000))
        self.levels: deque[float] = deque(maxlen=int(NOISE_WINDOW_SEC * sr / self.frame))
        self.sorted_levels: list[float] = []
        self.rest = np.zeros(0, np.float32)
        self.rest_t = 0.0
        self.pre_roll: deque[tuple[float, np.ndarray]] = deque(maxlen=int(0.25 * sr / self.frame))
        self.reset()

    def reset(self) -> None:
        self.in_speech = False
        self.sil_run = 0.0
        self.utt: list[tuple[float, np.ndarray]] = []
        self.utt_start = 0.0
        self.onset: list[tuple[float, np.ndarray]] = []   # 刚开始响的那一小段，够长才算开口
        self.onset_voiced = 0.0
        self.last_voiced = 0.0

    def _floor(self) -> float:
        if not self.sorted_levels:
            return ABS_FLOOR_DB - MARGIN_DB
        return self.sorted_levels[max(0, int(len(self.sorted_levels) * NOISE_PERCENTILE / 100) - 1)]

    def _push_level(self, db: float) -> None:
        if len(self.levels) == self.levels.maxlen:
            old = self.levels[0]
            idx = bisect.bisect_left(self.sorted_levels, old)
            del self.sorted_levels[idx]
        self.levels.append(db)
        bisect.insort(self.sorted_levels, db)

    def feed(self, samples: np.ndarray, t_start: float) -> list[Utterance]:
        """送进来一块声音，返回这一块里说完的话（可能没有）。"""
        out: list[Utterance] = []
        if len(self.rest):
            samples = np.concatenate([self.rest, samples])
            t_start = self.rest_t
        n = len(samples) // self.frame
        self.rest = samples[n * self.frame:]
        self.rest_t = t_start + n * self.frame / self.sr
        prev_voiced = False
        for i in range(n):
            chunk = samples[i * self.frame:(i + 1) * self.frame]
            at = t_start + i * self.frame / self.sr
            rms = float(np.sqrt(np.mean(np.square(chunk))))
            db = 20 * np.log10(rms + 1e-9)
            self._push_level(db)
            # 和前一帧一起看，单个音量低谷不会把一句话打断
            voiced = db > self._threshold()
            # 和前一帧一起看，单个音量低谷不会把一句话打断
            out.extend(self._step(at, chunk, voiced or prev_voiced, self.frame / self.sr))
            prev_voiced = voiced
        return out

    def _step(self, at: float, chunk: np.ndarray, voiced: bool, dt: float) -> list[Utterance]:
        out: list[Utterance] = []
        if not self.in_speech:
            if self.onset:
                # 开口阶段：有声没声的帧都先留着，中间的停顿不能丢
                self.onset.append((at, chunk))
                if voiced:
                    self.onset_voiced += dt
                    self.last_voiced = at
                if self.onset_voiced >= MIN_SPEECH:
                    # 累计有声够了才算开口；翻书、咳嗽这类短促响动到不了这个量
                    self.in_speech = True
                    self.utt = [c for c in self.pre_roll if c[0] < self.onset[0][0]] + self.onset
                    self.utt_start = self.utt[0][0]
                    self.sil_run = at - self.last_voiced  # 开口阶段末尾若已经安静了一会儿，接着算
                    self.pre_roll.clear()
                    self.onset, self.onset_voiced = [], 0.0
                elif not voiced and at - self.last_voiced > 0.4:
                    # 响了一小下就没了：当成杂音丢掉
                    self.onset, self.onset_voiced = [], 0.0
            elif voiced:
                self.onset, self.onset_voiced, self.last_voiced = [(at, chunk)], dt, at
            if not self.in_speech and not voiced:
                self.pre_roll.append((at, chunk))  # 开口前的一小段，留一点提前量
            return out

        self.utt.append((at, chunk))
        self.sil_run = 0.0 if voiced else self.sil_run + dt
        duration = at + dt - self.utt_start
        need = MIN_SILENCE if duration - self.sil_run < LONG_UTTERANCE else SHORT_SILENCE
        if self.sil_run >= need:
            out.append(self._emit(self.utt[:-int(round(self.sil_run / dt))]))
        elif duration >= MAX_UTTERANCE:
            out.append(self._force_cut())
        return out

    def _threshold(self) -> float:
        return max(self._floor() + MARGIN_DB, ABS_FLOOR_DB)

    def _emit(self, chunks: list[tuple[float, np.ndarray]]) -> Utterance:
        utt = Utterance(np.concatenate([c for _, c in chunks]) if chunks else np.zeros(0, np.float32),
                        chunks[0][0] if chunks else 0.0)
        self.reset()
        return utt

    def _force_cut(self) -> Utterance:
        """说个不停时，在后面 40% 里找最安静的 100 毫秒切开，剩下的留作下一句的开头。"""
        lo = int(len(self.utt) * 0.6)
        span = max(1, int(0.1 * self.sr / self.frame))
        energies = [float(np.mean(np.square(c))) for _, c in self.utt]
        smoothed = [sum(energies[i:i + span]) for i in range(len(energies) - span + 1)]
        best = min(range(lo, max(lo + 1, len(smoothed))), key=lambda i: smoothed[i]) + span // 2
        best = min(best, len(self.utt) - 1)
        head, tail = self.utt[: best + 1], self.utt[best + 1:]
        utt = Utterance(np.concatenate([c for _, c in head]), head[0][0])
        if tail:
            self.utt = tail
            self.utt_start = tail[0][0]
            self.sil_run = 0.0
        else:
            self.reset()
        return utt

    @staticmethod
    def _level(samples: np.ndarray) -> float:
        return float(np.sqrt(np.mean(np.square(samples)))) if len(samples) else 0.0

    def flush(self) -> list[Utterance]:
        if self.in_speech and self.utt:
            return [self._emit(self.utt)]
        self.reset()
        return []


class WavWriter:
    """边收边写的 WAV 文件，结束时补上文件头里的长度。"""

    def __init__(self, path: Path, sr: int = SR):
        self.sr = sr
        self.frames = 0
        self.file = open(path, "wb")
        self.file.write(b"\x00" * 44)

    def write(self, pcm: bytes) -> None:
        self.file.write(pcm)
        self.frames += len(pcm) // 2
        if self.frames % (self.sr * 10) < 16000:
            self.file.flush()

    def close(self) -> None:
        if self.file.closed:
            return
        data_size = self.frames * 2
        header = (b"RIFF" + (36 + data_size).to_bytes(4, "little") + b"WAVE"
                  + b"fmt " + (16).to_bytes(4, "little") + (1).to_bytes(2, "little")
                  + (1).to_bytes(2, "little") + self.sr.to_bytes(4, "little")
                  + (self.sr * 2).to_bytes(4, "little") + (2).to_bytes(2, "little")
                  + (16).to_bytes(2, "little") + b"data" + data_size.to_bytes(4, "little"))
        self.file.seek(0)
        self.file.write(header)
        self.file.close()


@dataclass
class LiveSentence:
    idx: int
    t_start: float
    t_end: float
    raw: str
    parts: list[dict]
    changes: list[dict]
    text: str = field(default="")


class LiveSession:
    def __init__(self, session_id: str, course: Course, settings: dict, out_dir: Path):
        self.id = session_id
        self.course = course
        self.settings = settings
        self.out_dir = out_dir
        out_dir.mkdir(parents=True, exist_ok=True)

        asr_cfg = settings["asr"]
        self.asr = make_engine(asr_cfg["engine"], asr_cfg["model"], asr_cfg["device"])
        brain_cfg = settings["brain"]
        self.brain = make_brain(brain_cfg["engine"], brain_cfg["url"], brain_cfg["model"], brain_cfg.get("key", ""))
        self.corrector = TermCorrector(list(course.terms.values()), risk_levels=("safe",))
        self.hint_corrector = TermCorrector(list(course.terms.values()), risk_levels=("context",))
        self.locator = SlideLocator(course.pages)
        self.asr_prompt = self._asr_prompt()

        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.endpoint = Endpointing()
        self.wav = WavWriter(out_dir / "recording.wav")
        self.transcript_file = open(out_dir / "transcript.jsonl", "a", encoding="utf-8")
        self.instruction_file = open(out_dir / "instructions.jsonl", "a", encoding="utf-8")

        self.audio_pos = 0.0
        self.queue: queue.Queue[Utterance] = queue.Queue()
        self.listeners: list[queue.Queue] = []
        self.events: list[dict] = []
        self.pending: list[LiveSentence] = []
        self.pending_since: float | None = None
        self.sentence_counter = 0
        self.relations: list[dict] = []
        self.prev_page: int | None = None
        self.slide_source: str | None = None   # 上一次定位是按内容（content）还是推断（inferred）
        self.status = "loading"
        self.started_wall = time.time()
        self.stats = {"utterances": 0, "asr_ms": 0, "brain_calls": 0, "brain_ok": 0, "brain_ms": 0}

        self.nodes: dict[str, dict] = {}
        for nid, n in course.nodes.items():
            self.nodes[nid] = {"title": n["title"], "parent": n.get("parent"), "source": "slide",
                               "pages": n.get("pages"), "status": "upcoming", "explain": n.get("explain", "")}
        self.current: str | None = None

        self.running = True
        self.threads = [
            threading.Thread(target=self._load_engine, name="load-engine", daemon=True),
            threading.Thread(target=self._asr_loop, name="asr", daemon=True),
            threading.Thread(target=self._brain_loop, name="brain", daemon=True),
        ]
        for t in self.threads:
            t.start()
        self.emit({"type": "status", "status": "loading", "message": "正在加载识别模型…"})

    # ---------- 给 HTTP 线程调用 ----------
    def feed_audio(self, pcm: bytes) -> None:
        samples = pcm_bytes_to_float(pcm)
        with self.lock:
            t0 = self.audio_pos
            self.audio_pos += len(samples) / SR
            self.wav.write(pcm)
            utterances = self.endpoint.feed(samples, t0)
        for utt in utterances:
            self.queue.put(utt)

    def subscribe(self, since: int) -> tuple[list[dict], queue.Queue]:
        with self.lock:
            backlog = self.events[since:]
            q: queue.Queue = queue.Queue()
            self.listeners.append(q)
        return backlog, q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self.lock:
            if q in self.listeners:
                self.listeners.remove(q)

    def emit(self, event: dict) -> None:
        event["t"] = round(time.time() - self.started_wall, 2)
        with self.lock:
            self.events.append(event)
            for q in list(self.listeners):
                q.put(event)

    def stop(self) -> dict:
        if not self.running:
            return self.snapshot()
        with self.lock:
            self.running = False
            for utt in self.endpoint.flush():
                self.queue.put(utt)
            self.cond.notify_all()
        for t in self.threads[1:]:
            t.join(timeout=30)
        self.wav.close()
        summary = self.snapshot()
        self.emit({"type": "end", "summary": summary})
        for name in ("transcript_file", "instruction_file"):
            getattr(self, name).flush()
        (self.out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
        return summary

    def snapshot(self) -> dict:
        with self.lock:
            sentences = [e for e in self.events if e["type"] == "sentence"]
            instructions = [e for e in self.events if e["type"] == "instruction"]
            return {
                "session_id": self.id,
                "running": self.running,
                "audio_seconds": round(self.audio_pos, 1),
                "sentences": len(sentences),
                "instructions": len(instructions),
                "nodes_added": sum(1 for n in self.nodes.values() if n["source"] == "speech"),
                "brain_engine": self.brain.name,
                "asr_engine": self.asr.name,
                **self.stats,
            }

    # ---------- 内部 ----------
    def _load_engine(self) -> None:
        self.asr.load()
        if self.asr.ready:
            self.status = "listening"
            self.emit({"type": "status", "status": "listening",
                       "message": f"识别模型已就绪（加载 {self.asr.load_seconds} 秒），正在听…"})
        else:
            self.status = "error"
            self.emit({"type": "status", "status": "error", "message": self.asr.error or "识别模型加载失败"})

    def _asr_prompt(self) -> str:
        names = []
        for t in list(self.course.terms.values())[:40]:
            en = t.get("en") or ""
            names.append(en if en and len(en) <= 24 else t["zh"])
        return "以下是大学课堂的普通话讲解，会夹杂英文术语，例如：" + "、".join(dict.fromkeys(names))[:220]

    def _asr_loop(self) -> None:
        while self.running or not self.queue.empty():
            try:
                utt = self.queue.get(timeout=0.3)
            except queue.Empty:
                continue
            t0 = time.time()
            try:
                found = self.asr.transcribe(utt.samples, self.settings["language"], self.asr_prompt)
            except Exception as exc:
                self.emit({"type": "status", "status": "error", "message": f"识别失败：{exc}"[:200]})
                continue
            finally:
                self.queue.task_done()
            asr_ms = round((time.time() - t0) * 1000)
            dur = len(utt.samples) / SR
            self._publish(found, utt.t_start, dur, asr_ms)

    def _publish(self, found: list[dict], t_start: float, dur: float, asr_ms: int) -> None:
        rows: list[tuple[str, float, float]] = []
        for seg in found:
            pieces = split_sentences(seg["text"])
            total = sum(len(p) for p in pieces) or 1
            cursor = t_start + seg["start"]
            span = max(0.2, seg["end"] - seg["start"])
            for p in pieces:
                rows.append((p, cursor, cursor + span * len(p) / total))
                cursor += span * len(p) / total
        if not rows:
            return
        with self.cond:
            for raw, ts, te in rows:
                text, changes = self.corrector.correct(raw)
                sent = LiveSentence(self.sentence_counter, round(ts, 2), round(te, 2), raw,
                                    self.corrector.to_parts(raw, changes),
                                    [{"from": c.wrong, "to": c.right, "term": c.term_id} for c in changes], text)
                self.sentence_counter += 1
                self.pending.append(sent)
                if self.pending_since is None:
                    self.pending_since = time.time()
                self.transcript_file.write(json.dumps({
                    "idx": sent.idx, "t_start": sent.t_start, "t_end": sent.t_end,
                    "raw": raw, "text": text, "changes": sent.changes,
                }, ensure_ascii=False) + "\n")
                self.transcript_file.flush()
                self.emit({"type": "sentence", "idx": sent.idx, "t_start": sent.t_start, "t_end": sent.t_end,
                           "raw": raw, "parts": sent.parts, "changes": sent.changes,
                           "asr_ms": asr_ms, "utterance_seconds": round(dur, 1)})
            self.stats["utterances"] += 1
            self.stats["asr_ms"] += asr_ms
            self.cond.notify_all()

    def _brain_loop(self) -> None:
        while self.running:
            with self.cond:
                ready = False
                if self.pending:
                    chars = sum(len(s.raw) for s in self.pending)
                    waited = time.time() - (self.pending_since or time.time())
                    ready = chars >= MIN_CHARS_FOR_BRAIN or waited >= MAX_WAIT_FOR_BRAIN
                if not ready:
                    if self.running:
                        self.cond.wait(0.5)
                    continue
                batch, self.pending, self.pending_since = self.pending, [], None

            if self.brain.name == "none" or sum(len(s.raw) for s in batch) < MIN_BRAIN_CHARS:
                self._locate_only(batch)
                continue

            self.status = "thinking"
            self.emit({"type": "status", "status": "thinking", "message": "大脑正在整理…"})
            context = self._context(batch)
            t0 = time.time()
            entry, stats = self.brain.think(context)
            used_ms = round((time.time() - t0) * 1000)
            with self.cond:
                self.stats["brain_calls"] += 1
                self.stats["brain_ms"] += used_ms
                if entry is None:
                    self.status = "listening"
                    self.emit({"type": "brain_error", "message": stats.get("error") or "大脑没有给出结果",
                               "ms": used_ms})
                    self.emit({"type": "status", "status": "listening", "message": "正在听…"})
                    continue
                self._apply(entry, batch, used_ms, stats)
                self.status = "listening"
                self.cond.notify_all()
            # 整理完要让页面知道“又在听了”，否则状态文字会一直停在“大脑正在整理…”
            self.emit({"type": "status", "status": "listening", "message": "正在听…"})

    def _locate_only(self, batch: list[LiveSentence]) -> None:
        text = "".join(s.text for s in batch)
        match = self.locator.locate(text, self.prev_page)
        if match:
            self.prev_page, self.slide_source = match.page, match.source
        self.emit({"type": "slide", "slide": match.as_dict() if match else None,
                   "s": [batch[0].idx, batch[-1].idx]})

    def _context(self, batch: list[LiveSentence]) -> dict:
        with self.cond:
            relations = [r["text"] for r in self.relations[-3:]]
            seen_terms = sorted({term for e in self.events if e["type"] == "instruction" for term in e["instruction"]["terms"]})
            slide = None
            # 只把“按内容匹配到”的课件页告诉大脑。推断出来的页本来就是按大脑自己的判断推出来的，
            # 再喂回去会让它越推越偏（比如一直停在第一次选中的那一章）。
            if self.prev_page and self.slide_source == "content" and self.prev_page in self.course.pages:
                page = self.course.pages[self.prev_page]
                slide = {"page": page["n"], "title": page["title"], "points": page["points"]}
            previous = {"id": self.current, "title": self.nodes[self.current]["title"]} if self.current else None
        text = "".join(s.text for s in batch)
        hints = [{"wrong": m.wrong, "可能是": m.right} for m in self.hint_corrector.correct(text)[1]]
        return build_context(
            self.course, self.nodes, previous, relations, seen_terms, slide, hints,
            [{"n": s.idx, "text": s.text} for s in batch],
        )


    def _apply(self, entry: dict, batch: list[LiveSentence], used_ms: int, stats: dict) -> None:
        instruction = normalize(entry)
        if instruction["at"] == UNCLEAR_ID:
            # 大脑判断这段话听不出内容：不猜位置、不新增节点，只告诉页面
            self.stats["brain_ok"] += 1
            self.emit({"type": "unclear", "s": [batch[0].idx, batch[-1].idx], "ms": used_ms})
            return
        uses_aside = instruction["at"] == ASIDE_ID or any(n["parent"] == ASIDE_ID for n in instruction["add"])
        if uses_aside and ASIDE_ID not in self.nodes:
            # 第一次用到“课堂插话”：先把它建出来，并放在本条指令的新增列表最前面，页面会按顺序创建
            self.nodes[ASIDE_ID] = {"title": ASIDE_TITLE, "parent": None, "source": "speech", "pages": None, "status": "new"}
            instruction["add"].insert(0, {"id": ASIDE_ID, "parent": None, "title": ASIDE_TITLE, "explain": ""})
        # 规则里说了每段最多新增 1 个，但小模型不一定听；这里兜底：多出来的丢掉，
        # 如果高亮的正好是被丢掉的那个，就改成高亮它的父节点
        kept, dropped = [], []
        for n in instruction["add"]:
            regular = [k for k in kept if k["id"] != ASIDE_ID]
            if n["id"] == ASIDE_ID or len(regular) < MAX_ADDS_PER_INSTRUCTION:
                kept.append(n)
            else:
                dropped.append(n)
        instruction["add"] = kept
        if instruction["at"] in {n["id"] for n in dropped}:
            parent = next(n["parent"] for n in dropped if n["id"] == instruction["at"])
            known = set(self.nodes) | {k["id"] for k in kept}
            instruction["at"] = parent if parent in known else (self.current or instruction["at"])
        for n in instruction["add"]:
            self.nodes[n["id"]] = {"title": n["title"], "parent": n["parent"], "source": "speech",
                                   "pages": None, "status": "new", "explain": n.get("explain", "")}
        if self.current and self.current != instruction["at"]:
            self.nodes[self.current]["status"] = "done"
        target = self.nodes.get(instruction["at"])
        if target is not None:
            target["status"] = "current"
            self.current = instruction["at"]
        self.relations.extend(instruction["relations"])

        text = "".join(s.text for s in batch)
        match = self.locator.locate(text, self.prev_page, pages_of_node(self.nodes, instruction["at"] or ""))
        if match:
            self.prev_page, self.slide_source = match.page, match.source
        self.stats["brain_ok"] += 1
        record = {"s": [batch[0].idx, batch[-1].idx], "slide": match.as_dict() if match else None,
                  "instruction": instruction, "brain_ms": used_ms, "attempts": stats.get("attempts"),
                  "audio_time": batch[-1].t_end}
        self.instruction_file.write(json.dumps(record, ensure_ascii=False) + "\n")
        self.instruction_file.flush()
        self.emit({"type": "instruction", **record})


def pages_of_node(nodes: dict, nid: str) -> list[int] | None:
    """一个节点对应的课件页：自己没有就沿父链往上找。"""
    seen: set[str] = set()
    while nid and nid not in seen:
        seen.add(nid)
        node = nodes.get(nid)
        if node is None:
            return None
        if node.get("pages"):
            return list(node["pages"])
        nid = node.get("parent")
    return None


def find_candidates(nodes: dict, pages: dict, text: str, limit: int = 6) -> list[dict]:
    """按这段话里出现的词，从课件里找出最相关的几个节点，作为给大脑的候选。

    小模型只看短标题很难判断一段话属于哪一节，但课件每页都备了关键词和口语常用词，
    直接拿它们在老师的话里找，又快又稳。候选只来自课件和这段话本身，不依赖大脑上一次的判断。
    """
    page_scores: dict[int, tuple[float, list[str]]] = {}
    for num, page in pages.items():
        hard = [kw for kw in page.get("keywords", []) if kw in text]
        soft = [kw for kw in page.get("soft", []) if kw in text and kw not in hard]
        score = sum(2.0 if len(kw) >= 3 else 1.0 for kw in hard) + len(soft)
        if score:
            page_scores[num] = (float(score), hard + soft)
    scored = []
    for nid, node in nodes.items():
        if node["source"] != "slide":
            continue
        node_pages = pages_of_node(nodes, nid)
        if not node_pages:
            continue
        best = max(range(node_pages[0], node_pages[-1] + 1), key=lambda p: page_scores.get(p, (0.0, []))[0])
        score, hits = page_scores.get(best, (0.0, []))
        # 老师直接说出这一节的标题（“课程位置与算法的地图”对“课程位置与算法地图”），是最可靠的线索
        ratio = title_overlap(node["title"], text)
        if ratio >= 0.5:
            score = score + 3.0 + ratio
            hits = hits + [f"标题：{node['title']}"]
        if score > 0:
            scored.append((score, nid, hits))
    if not scored:
        return []
    scored.sort(key=lambda x: (-x[0], x[1]))
    top = scored[0][0]
    return [{"id": nid, "title": nodes[nid]["title"], "hits": hits[:6]}
            for score, nid, hits in scored if score >= max(1.0, top * 0.5)][:limit]


def title_overlap(title: str, text: str) -> float:
    """标题里的字在老师说的话里按顺序连着出现了多少（0 到 1）。括号里的英文别名单独算，取较高的一个。"""
    def grams(part: str) -> list[str]:
        part = "".join(ch for ch in part if ch.isalnum())
        return [part[i:i + 2] for i in range(len(part) - 1)] if len(part) > 1 else [part]

    variants = [title] + [inner for inner in re.findall(r"[（(]([^）)]+)[）)]", title)]
    best = 0.0
    for variant in variants:
        g = grams(variant)
        if not g:
            continue
        hit = sum(1 for x in g if x in text)
        if hit >= 2:
            best = max(best, hit / len(g))
    return best


def build_context(course: Course, nodes: dict, previous: dict | None, recent_relations: list[str],
                  already_shown_terms: list[str], slide: dict | None, possible_mishearings: list[dict],
                  new_sentences: list[dict]) -> dict:
    """组装发给大脑的材料。

    顺序是有讲究的：整节课都不变的内容排在前面，每次都变的内容排在最后。
    本地模型会缓存已经读过的开头部分，这样每次只需要重读最后一小截，快很多。
    所以不要往前面的部分放会变的东西（比如节点状态）。
    """
    outline = [{"id": nid, "title": n["title"], "parent": n["parent"], "explain": (n.get("explain") or "")[:70]}
               for nid, n in nodes.items() if n["source"] == "slide"]
    glossary = [{"id": tid, "zh": term["zh"], "en": term.get("en", "")} for tid, term in course.terms.items()]
    text = "".join(s["text"] for s in new_sentences)
    return {
        # ---- 整节课不变 ----
        "course_title": course.title,
        "outline": outline,
        "glossary": glossary,
        # ---- 每次都会变 ----
        # 这几个列表每节课会越积越长，而它们在“每次都要重读”的那一截里，
        # 所以只留最近的一部分，保证读到下课时也不会变慢
        "nodes_added_in_class": [{"id": nid, "title": n["title"], "parent": n["parent"]}
                                 for nid, n in list(nodes.items())[-12:] if n["source"] != "slide"],
        "previous_node": previous,
        "slide": slide,
        "candidates": find_candidates(nodes, course.pages, text),
        "recent_relations": recent_relations,
        "possible_mishearings": possible_mishearings,
        "already_shown_terms": already_shown_terms,
        "new_sentences": new_sentences,
        # 这两项只用于本地校验，不会发给模型
        "known_nodes": list(nodes) + ([ASIDE_ID] if ASIDE_ID not in nodes else []),
        "titles": {nid: (n.get("parent"), str(n.get("title", ""))) for nid, n in nodes.items()},
        "known_terms": list(course.terms),
    }


def compact_context(ctx: dict) -> dict:
    """把材料压小，塞进上下文只有 4096 tokens 的小模型（配合 brain.COMPACT_SYSTEM_PROMPT 使用）。

    - 大纲只留 id、标题、父节点：对上话靠的是标题，解释去掉不影响判断。
    - 术语表只留这段话里出现的术语（含误听提示里“可能是”的）：规则本来就只允许输出这段话里出现的术语，
      没出现的术语模型无论如何都不该输出，所以这样砍不丢信息。
    其余保持不变。
    """
    out = dict(ctx)
    out["outline"] = [{"id": n["id"], "title": n["title"], "parent": n["parent"]} for n in ctx["outline"]]
    text = "".join(s["text"] for s in ctx.get("new_sentences", [])).lower()
    hints = " ".join(str(h.get("可能是", "")) for h in ctx.get("possible_mishearings", [])).lower()
    out["glossary"] = [t for t in ctx.get("glossary", [])
                       if (t.get("zh") and t["zh"] in text) or (t.get("en") and t["en"].lower() in text + " " + hints)]
    return out
