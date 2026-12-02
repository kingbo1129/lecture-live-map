"""课程包：课前从课件生成的那份文件，页面和大脑都依赖它。"""
import json
from pathlib import Path


class Course:
    def __init__(self, package: dict, data_dir: Path):
        self.id: str = package["id"]
        self.title: str = package["title"]
        self.teacher: str = package.get("teacher", "")
        self.slide_count: int = package["slide_count"]
        self.outline: list = package["outline"]
        self.nodes: dict[str, dict] = {}
        for top in self.outline:
            self._index(top, None)
        self.terms: dict[str, dict] = {t["id"]: t for t in package["glossary"]}
        self.pages: dict[int, dict] = {p["n"]: p for p in package["pages"]}
        self.data_dir = data_dir

    def _index(self, node: dict, parent: str | None) -> None:
        node = dict(node)
        node["parent"] = parent
        node["children_ids"] = [c["id"] for c in node.get("children", [])]
        self.nodes[node["id"]] = node
        for child in node.get("children", []):
            self._index(child, node["id"])

    def pages_of(self, node_id: str, extra: dict[str, dict] | None = None) -> list[int] | None:
        """节点对应的课件页码范围。

        课上新增的节点自己没有页码，顺着父节点往上找最近一个有页码的祖先。
        “课堂插话”分支一路向上都没有页码，返回 None。
        """
        nid: str | None = node_id
        seen: set[str] = set()
        while nid and nid not in seen:
            seen.add(nid)
            node = self.nodes.get(nid) or (extra or {}).get(nid)
            if node is None:
                return None
            pages = node.get("pages")
            if pages:
                return list(pages)
            nid = node.get("parent")
        return None

    def public(self) -> dict:
        """发给页面的部分：大纲打平成列表，由页面自己拼成树。"""
        flat = []
        for nid, n in self.nodes.items():
            flat.append({
                "id": nid,
                "title": n["title"],
                "parent": n["parent"],
                "pages": n.get("pages"),
                "explain": n.get("explain", ""),
            })
        return {
            "id": self.id,
            "title": self.title,
            "teacher": self.teacher,
            "slide_count": self.slide_count,
            "nodes": flat,
            "glossary": list(self.terms.values()),
            "pages": list(self.pages.values()),
        }


def load_course(data_root: Path, course_id: str) -> Course:
    data_dir = data_root / course_id
    package = json.loads((data_dir / "course_package.json").read_text(encoding="utf-8"))
    return Course(package, data_dir)
