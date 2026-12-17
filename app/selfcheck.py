"""电脑配置自检：判断这台电脑适合哪种识别方式。

只能读取公开的系统信息，不改任何设置。Windows 和 Linux 上能读到的信息少一些，
读不到的字段留空，结论相应保守。
"""
import platform
import re
import shutil
import subprocess


def _run(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _mem_gb() -> float | None:
    if platform.system() == "Darwin":
        out = _run(["sysctl", "-n", "hw.memsize"]).strip()
        if out.isdigit():
            return int(out) / 1024 ** 3
    if platform.system() == "Linux":
        try:
            mem = {l.split(":")[0]: int(l.split()[1]) for l in open("/proc/meminfo") if ":" in l}
            return mem.get("MemTotal", 0) / 1024 ** 2
        except (OSError, ValueError, IndexError):
            return None
    if platform.system() == "Windows":
        out = _run(["wmic", "computersystem", "get", "TotalPhysicalMemory"])
        nums = re.findall(r"\d{6,}", out)
        if nums:
            return int(nums[0]) / 1024 ** 3
    return None


def _chip() -> str:
    if platform.system() == "Darwin":
        return _run(["sysctl", "-n", "machdep.cpu.brand_string"]).strip()
    out = _run(["wmic", "cpu", "get", "Name"]) if platform.system() == "Windows" else ""
    lines = [l.strip() for l in out.splitlines() if l.strip() and "Name" not in l]
    return lines[0] if lines else platform.processor() or ""


def _apple_silicon(chip: str) -> bool:
    return platform.system() == "Darwin" and bool(re.search(r"\bM[1-9]\b", chip))


def _microphones() -> list[str]:
    """列出系统里的输入设备。macOS 用 system_profiler，按“默认输入设备”标记识别。"""
    if platform.system() != "Darwin":
        return []
    try:
        import json
        data = json.loads(_run(["system_profiler", "SPAudioDataType", "-json"]))
    except ValueError:
        return []
    found: list[str] = []

    def walk(obj) -> None:
        if isinstance(obj, dict):
            name = obj.get("_name", "")
            is_input = (obj.get("coreaudio_default_audio_input_device") == "spaudio_yes"
                        or "麦克风" in name or "Microphone" in name or "mic" in name.lower())
            if name and is_input and not any("_items" in k for k in obj):
                found.append(name)
            for value in obj.values():
                walk(value)
        elif isinstance(obj, list):
            for item in obj:
                walk(item)

    walk(data.get("SPAudioDataType", []))
    return list(dict.fromkeys(found))


def _disk_free_gb(path: str | None = None) -> float | None:
    try:
        usage = shutil.disk_usage(path or ".")
        return usage.free / 1024 ** 3
    except OSError:
        return None


# 各档模型的大致要求（估算值，按实测调整）
MODEL_TABLE = {
    "tiny":   {"size_mb": 80,   "ram_gb": 1.0, "label": "tiny（最快，准确率低）"},
    "base":   {"size_mb": 150,  "ram_gb": 1.3, "label": "base（快，准确率一般）"},
    "small":  {"size_mb": 480,  "ram_gb": 2.0, "label": "small（推荐起步，速度是实时的十倍以上）"},
    "medium": {"size_mb": 1500, "ram_gb": 4.0, "label": "medium（更准，吃内存）"},
    "large-v3": {"size_mb": 3000, "ram_gb": 6.0, "label": "large-v3（最准，约 3 GB，要 8 GB 以上内存；请用“图形处理器”）"},
}


def check(project_dir: str | None = None) -> dict:
    """返回自检结果，供设置页展示。"""
    chip, mem = _chip(), _mem_gb()
    mics, disk = _microphones(), _disk_free_gb(project_dir)
    apple = _apple_silicon(chip)

    if mem is None:
        level, advice = "unknown", "读不到内存大小，建议先用 small 模型试一试。"
    elif mem < 8:
        level, advice = "weak", "内存不足 8GB，不建议在本机识别，建议选云端识别。"
    elif mem < 12:
        level, advice = "ok", "内存偏紧，建议用 base 或 small 模型，不要同时运行本地大脑。"
    elif mem < 18:
        level, advice = "good", "可以用 small 模型；medium 也能跑，但同时运行本地大脑会偏紧。"
    else:
        level, advice = "strong", "small 和 medium 模型都可以，也可以同时运行本地大脑。"

    usable = [m for m, spec in MODEL_TABLE.items() if mem is None or mem >= spec["ram_gb"] + 2]
    if apple:
        advice += " 这台是 Apple 芯片，识别可以借用图形处理器。"

    return {
        "os": f"{platform.system()} {platform.release()}",
        "chip": chip or "未知",
        "apple_silicon": apple,
        "ram_gb": round(mem, 1) if mem else None,
        "disk_free_gb": round(disk, 1) if disk else None,
        "microphones": mics,
        "level": level,
        "advice": advice,
        "usable_models": usable,
        "models": MODEL_TABLE,
    }


if __name__ == "__main__":
    import json
    import sys
    print(json.dumps(check(sys.argv[1] if len(sys.argv) > 1 else None), ensure_ascii=False, indent=1))
