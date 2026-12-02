"""两个语言版本的大脑规则是否一致：Python 随机生成一批乱七八糟的指令，分别用 Python 和 JavaScript
版的 repair_instruction / validate_instruction 处理，逐条比对结果。

用法：.venv/bin/python tools/js_parity.py
"""
import json
import random
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.brain import repair_instruction, validate_instruction  # noqa: E402

KNOWN = {"sec-a", "sec-b", "aside", "old", "knn", "n-1", "n-2"}
TERMS = {"knn", "svm", "dt"}
TITLES = {"sec-a": (None, "A 节"), "sec-b": (None, "B 节"), "old": ("sec-a", "模型状态"), "knn": ("sec-b", "KNN"), "n-1": ("knn", "旧的要点")}
IDS = ["new-1", "new-2", "x", "y", "old", "knn", "n-1", "", "sec-a", "pt-3", "a-b", "n-1"]
PARENTS = ["sec-a", "sec-b", "aside", "old", "nope", "", None, "x", "new-1"]
TITLES_POOL = ["模型状态", "新的要点", "结论：数据越多越好", "例子：手写体", "旧的要点", "", "  带空格  ", "重复标题"]
POINTS = ["老师讲了一个例子", "", "   ", "很长的讲解点" * 40, "一句话"]
WORDS = ["knn", "svm", "dt", "经验", "probability model", "", "KNN"]


def gen(rng: random.Random) -> dict:
    def node():
        return {"id": rng.choice(IDS), "parent": rng.choice(PARENTS), "title": rng.choice(TITLES_POOL),
                "explain": rng.choice(["", "解释", None, 0]), "extra": 1}
    n = rng.choice([0, 1, 1, 2, 3, 4])
    adds = [node() for _ in range(n)]
    if rng.random() < 0.15:
        adds.append("bad")
        adds.append({"parent": "sec-a"})
    entry = {"at": rng.choice(IDS + PARENTS), "point": rng.choice(POINTS), "add": adds,
             "terms": [rng.choice(WORDS) for _ in range(rng.randint(0, 8))],
             "relations": [{"kind": rng.choice(["cause", "contrast", "step", "weird"]), "text": rng.choice(["A → B", "  ", "x", 5])}
                           for _ in range(rng.randint(0, 3))]}
    if rng.random() < 0.1:
        entry["terms"] = "不是列表"
    if rng.random() < 0.1:
        entry["relations"] = [{"kind": "cause"}]
    if rng.random() < 0.05:
        entry["add"] = {"不是": "列表"}
    if rng.random() < 0.05:
        entry["at"] = {"id": 5}
    return entry


def norm_errors(errors: list[str]) -> list[str]:
    # 两边把对象打印出来的写法不同（单引号、冒号后的空格、None），比较前抹平
    return [e.replace("'", '"').replace(": ", ":").replace("，", ",").replace("None", "null").replace("'", '"').replace(": ", ":")
            for e in errors]


def main() -> None:
    rng = random.Random(20261201)
    cases = [gen(rng) for _ in range(600)]
    py = [{"repaired": repair_instruction(json.loads(json.dumps(c)), KNOWN, TERMS, TITLES),
           "errors": norm_errors(validate_instruction(repair_instruction(json.loads(json.dumps(c)), KNOWN, TERMS, TITLES), KNOWN, TERMS))}
          for c in cases]
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump({"cases": cases, "known": sorted(KNOWN), "terms": sorted(TERMS), "titles": TITLES, "expect": py}, f, ensure_ascii=False)
        path = f.name
    out = subprocess.run(["node", "--input-type=module", "-e", f"""
        import {{ readFileSync }} from "node:fs";
        import {{ repairInstruction, validateInstruction }} from "{ROOT.as_uri()}/web/core/brain.js";
        const d = JSON.parse(readFileSync({json.dumps(path)}, "utf8"));
        const known = new Set(d.known), terms = new Set(d.terms), titles = Object.fromEntries(Object.entries(d.titles).map(([k, v]) => [k, v[0] === null ? [null, v[1]] : v]));
        const norm = (e) => e.replaceAll("'", '"').replaceAll(": ", ":").replaceAll("，", ",");
        let bad = 0;
        d.cases.forEach((c, i) => {{
          const r = repairInstruction(c, known, terms, titles);
          const errs = validateInstruction(r, known, terms).map(norm);
          if (JSON.stringify(r) !== JSON.stringify(d.expect[i].repaired) || JSON.stringify(errs) !== JSON.stringify(d.expect[i].errors)) {{
            bad++;
            if (bad <= 3) console.log("不一致", i, JSON.stringify(c), "\\n  py:", JSON.stringify(d.expect[i]), "\\n  js:", JSON.stringify([r, errs]));
          }}
        }});
        console.log(bad ? `不一致 ${{bad}} 条` : "两边一致");
        process.exit(bad ? 1 : 0);
    """], capture_output=True, text=True)
    print(out.stdout.strip()[:3000], out.stderr.strip()[:800])
    Path(path).unlink()
    raise SystemExit(out.returncode)


if __name__ == "__main__":
    main()
