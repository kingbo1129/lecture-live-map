// 课程包：课前从课件生成的那份文件（course_package.json），页面和大脑都依赖它。
// 和 app/course.py 对应。

export function makeCourse(pkg) {
  const nodes = new Map();
  const index = (node, parent) => {
    const copy = { ...node, parent, children_ids: (node.children || []).map((c) => c.id) };
    nodes.set(copy.id, copy);
    for (const child of node.children || []) index(child, copy.id);
  };
  if (pkg.outline) {
    for (const top of pkg.outline) index(top, null);
  } else {
    // 打平的形式（本地助手 /api/course 给页面的样子）：每个节点自带 parent
    for (const node of pkg.nodes || []) {
      nodes.set(node.id, { ...node, children_ids: (pkg.nodes || []).filter((c) => c.parent === node.id).map((c) => c.id) });
    }
  }
  const terms = new Map();
  for (const t of pkg.glossary) terms.set(t.id, t);
  const pages = new Map();
  for (const p of pkg.pages) pages.set(p.n, p);
  return { id: pkg.id, title: pkg.title, teacher: pkg.teacher || "", slideCount: pkg.slide_count, outline: pkg.outline, nodes, terms, pages };
}

// 节点对应的课件页码范围。课上新增的节点自己没有页码，顺着父节点往上找最近一个有页码的祖先。
// “课堂插话”分支一路向上都没有页码，返回 null。extra：课程包之外的节点（课上新增的）。
export function pagesOf(course, nodeId, extra) {
  let nid = nodeId;
  const seen = new Set();
  while (nid && !seen.has(nid)) {
    seen.add(nid);
    const node = course.nodes.get(nid) || (extra && extra.get(nid));
    if (!node) return null;
    if (node.pages && node.pages.length) return [...node.pages];
    nid = node.parent ?? null;
  }
  return null;
}

// 发给页面的部分：大纲打平成列表，由页面自己拼成树。
export function coursePublic(course) {
  const nodes = [];
  for (const [nid, n] of course.nodes) nodes.push({ id: nid, title: n.title, parent: n.parent, pages: n.pages ?? null, explain: n.explain ?? "" });
  return { id: course.id, title: course.title, teacher: course.teacher, slide_count: course.slideCount, nodes,
    glossary: [...course.terms.values()], pages: [...course.pages.values()] };
}
