"""本地语音识别引擎（Whisper 系列，经 faster-whisper 调用）。

只负责“一段音频 → 文字”，不管声音从哪里来。实时会话把切好的话语交给它。
模型第一次用时自动下载；国内网络默认走镜像，可用环境变量 HF_ENDPOINT 覆盖。
"""
import os
import re
import threading
import time

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

import numpy as np  # noqa: E402

SR = 16000  # 引擎和整条管线统一用 16 kHz 单声道


class LocalWhisper:
    name = "local-whisper"

    def __init__(self, model: str = "small", device: str = "cpu", compute_type: str = "int8"):
        self.model_name = model
        self.device = device
        self.compute_type = compute_type
        self._model = None
        self._lock = threading.Lock()
        self.load_seconds: float | None = None
        self.error: str | None = None

    def load(self) -> None:
        """加载模型。25 秒左右，只加载一次。"""
        with self._lock:
            self._load_locked()

    def _load_locked(self) -> None:
        if self._model is not None or self.error:
            return
        t0 = time.time()
        try:
            from faster_whisper import WhisperModel
            self._model = WhisperModel(self.model_name, device=self.device,
                                       compute_type=self.compute_type)
            self.load_seconds = round(time.time() - t0, 1)
        except Exception as exc:  # 下载失败、依赖缺失等都记在这里，由页面显示
            self.error = f"{type(exc).__name__}: {exc}"[:300]

    @property
    def ready(self) -> bool:
        return self._model is not None

    @property
    def loading(self) -> bool:
        return self._lock.locked() and self._model is None

    def transcribe(self, pcm: np.ndarray, language: str = "zh", prompt: str = "") -> list[dict]:
        """pcm: 16 kHz 单声道 float32，取值 -1 到 1。返回 [{"start", "end", "text"}]。"""
        with self._lock:
            self._load_locked()
            if self._model is None:
                raise RuntimeError(self.error or "识别模型没有加载")
            # 先做静音检测：教室里一直有底噪，一句话的首尾常带着好几秒没人声的杂音，
            # whisper 对着杂音会编出一串词（“请不吝点赞、订阅”这类），所以只把有人声的部分送去识别
            segments, _ = self._model.transcribe(
                pcm,
                language=None if language == "auto" else language,
                beam_size=1,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 350, "speech_pad_ms": 150},
                initial_prompt=prompt[:400] or None,
                condition_on_previous_text=False,
            )
            out = []
            for s in segments:
                text = s.text.strip()
                if text and s.avg_logprob > -1.0 and not HALLUCINATION.search(text):
                    out.append({"start": round(s.start, 2), "end": round(s.end, 2), "text": text})
            return out


# whisper 在没人声的杂音上常编出来的话（训练数据里的字幕残留），见到就丢掉
HALLUCINATION = re.compile(r"请不吝|点赞[、,，]?\s*订阅|订阅[、,，]?\s*转发|打赏|字幕由|字幕志愿者|Amara\.org|明镜与点点|Copyright\s")


class MissingEngine:
    """还没有接入的识别方式。调用时给出明确的提示，而不是报一堆错。"""

    def __init__(self, label: str):
        self.name = label
        self.label = label
        self.ready = False
        self.loading = False
        self.error = f"{label} 还没有接入，计划在第 3 步完成。现在请选“本地模型”。"

    def load(self) -> None:
        return None

    def transcribe(self, pcm, language="zh", prompt=""):
        raise RuntimeError(self.error)


ENGINES = {
    "local-whisper": LocalWhisper,
    "cloud": lambda **_: MissingEngine("云端识别"),
    "system": lambda **_: MissingEngine("系统自带识别"),
}


def make_engine(engine: str, model: str = "small", device: str = "cpu",
                compute_type: str = "int8"):
    factory = ENGINES.get(engine)
    if factory is None:
        return MissingEngine(f"未知识别方式 {engine!r}")
    return factory(model=model, device=device, compute_type=compute_type)


def pcm_bytes_to_float(data: bytes) -> np.ndarray:
    return np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
