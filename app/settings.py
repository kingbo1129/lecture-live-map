"""设置：识别方式、大脑方式、课程语言。存在 data/settings.json，只在本机。"""
import json
from pathlib import Path

DEFAULTS: dict = {
    "asr": {"engine": "local-whisper", "model": "small", "device": "cpu"},
    "brain": {"engine": "ollama", "url": "http://localhost:11434", "model": "", "key": ""},
    "language": "zh",
}

ALLOWED = {
    "asr.engine": ("local-whisper", "cloud", "system"),
    "asr.model": ("tiny", "base", "small", "medium", "large-v3"),
    "asr.device": ("cpu", "mps"),
    "brain.engine": ("none", "ollama", "agent", "cloud"),
    "language": ("zh", "en", "yue", "auto"),
}


def _merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def _sanitize(settings: dict) -> dict:
    """只保留认识的字段和取值，别让页面传来什么就存什么。"""
    clean = json.loads(json.dumps(DEFAULTS))
    for path, allowed in ALLOWED.items():
        parts = path.split(".")
        if len(parts) == 1:  # 顶层键，如 language
            if settings.get(parts[0]) in allowed:
                clean[parts[0]] = settings[parts[0]]
            continue
        section, key = parts
        if not isinstance(settings.get(section), dict):
            continue
        if settings[section].get(key) in allowed:
            clean[section][key] = settings[section][key]
    brain = settings.get("brain")
    brain = brain if isinstance(brain, dict) else {}
    url = str(brain.get("url", ""))
    if url.startswith("http://") or url.startswith("https://"):
        clean["brain"]["url"] = url.rstrip("/")[:120]
    model = str(brain.get("model", ""))
    if 0 < len(model) <= 80 and all(ch.isalnum() or ch in ":._-/" for ch in model):
        clean["brain"]["model"] = model
    key = str(brain.get("key", ""))
    if 0 < len(key) <= 300 and all(ch.isprintable() for ch in key) and not any(ch.isspace() for ch in key):
        clean["brain"]["key"] = key
    return clean


def public(settings: dict) -> dict:
    """给页面看的设置：密钥只告诉它有没有填，不把原文发出去。"""
    out = json.loads(json.dumps(settings))
    if out.get("brain", {}).get("key"):
        out["brain"]["key"] = ""
        out["brain"]["key_set"] = True
    return out


class Settings:
    def __init__(self, data_root: Path):
        self.path = data_root / "settings.json"
        self.data = dict(DEFAULTS)
        self.reload()

    def reload(self) -> dict:
        if self.path.exists():
            try:
                self.data = _sanitize(_merge(DEFAULTS, json.loads(self.path.read_text(encoding="utf-8"))))
            except ValueError:
                self.data = json.loads(json.dumps(DEFAULTS))
        return self.data

    def save(self, patch: dict) -> dict:
        patch = patch or {}
        # 页面看不到密钥原文，所以不传 key 表示保持原样；传空字符串表示清除
        brain = patch.get("brain") if isinstance(patch.get("brain"), dict) else None
        keep_key = self.data.get("brain", {}).get("key", "")
        if brain is not None and "key" not in brain:
            brain["key"] = keep_key
        if brain is not None and brain.get("engine") != "cloud":
            brain["key"] = ""  # 换成别的大脑，就不再留着云端密钥
        self.data = _sanitize(_merge(self.data, patch))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
        try:
            self.path.chmod(0o600)  # 里面有密钥，只让本机这个用户能读
        except OSError:
            pass
        return self.data
