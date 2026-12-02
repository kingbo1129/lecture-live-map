"""设置清洗的单测：正常保存、非法值丢弃、奇怪输入不崩。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.settings import DEFAULTS, Settings, _sanitize  # noqa: E402

ok = _sanitize({"asr": {"engine": "local-whisper", "model": "small", "device": "cpu"},
                "brain": {"engine": "ollama", "url": "http://localhost:11434/", "model": "qwen3.5-9b:q5km"},
                "language": "zh"})
assert ok["asr"]["model"] == "small" and ok["brain"]["url"] == "http://localhost:11434", ok
assert ok["language"] == "zh" and ok["brain"]["model"] == "qwen3.5-9b:q5km", ok

bad = _sanitize({"asr": {"engine": "evil", "model": "huge"}, "brain": "garbage", "language": " Martian ",
                 "brain": {"engine": "rm -rf", "url": "file:///etc", "model": "a;rm"}})
assert bad["asr"]["engine"] == DEFAULTS["asr"]["engine"], bad
assert bad["asr"]["model"] == "small" and bad["brain"]["url"] == DEFAULTS["brain"]["url"], bad
assert bad["brain"]["model"] == "" and bad["language"] == "zh", bad

weird = _sanitize({"language": {"x": 1}, "asr": "text", "brain": None})
assert weird == DEFAULTS, weird

import tempfile  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    s = Settings(Path(d))
    s.save({"language": "en", "brain": {"model": "m1"}})
    assert Settings(Path(d)).data["language"] == "en", "保存后重新读取应一致"
    (Path(d) / "settings.json").write_text("{broken", encoding="utf-8")
    assert Settings(Path(d)).data == DEFAULTS, "坏文件应回退默认"
print("settings tests passed")

# 云端密钥：只在 cloud 下保存；换到别的大脑就清除；不传 key 表示保持原样
import tempfile
from app.settings import Settings, public

with tempfile.TemporaryDirectory() as d:
    st = Settings(Path(d))
    st.save({"brain": {"engine": "cloud", "url": "https://api.deepseek.com/v1", "model": "m", "key": "sk-abc"}})
    assert st.data["brain"]["key"] == "sk-abc", st.data["brain"]
    st.save({"language": "en"})  # 不带 brain：密钥还在
    assert st.data["brain"]["key"] == "sk-abc"
    st.save({"brain": {"engine": "cloud", "url": "https://api.deepseek.com/v1", "model": "m2"}})  # 没传 key：保持
    assert st.data["brain"]["key"] == "sk-abc" and st.data["brain"]["model"] == "m2", st.data["brain"]
    assert st.reload()["brain"]["key"] == "sk-abc", "重新读盘后密钥应该还在"
    shown = public(st.data)
    assert shown["brain"]["key"] == "" and shown["brain"]["key_set"] is True, shown["brain"]
    assert st.data["brain"]["key"] == "sk-abc", "public() 不能改到原数据"
    st.save({"brain": {"engine": "ollama", "url": "http://localhost:11434", "model": ""}})
    assert st.data["brain"]["key"] == "", st.data["brain"]
    st.save({"brain": {"engine": "cloud", "url": "https://x.example/v1", "model": "m", "key": "has space"}})
    assert st.data["brain"]["key"] == "", "带空格的不存"
print("settings key tests passed")
