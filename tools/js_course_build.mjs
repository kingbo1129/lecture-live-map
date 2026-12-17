// 把一份课件（deck.json + 原文件）交给网页版的规则，输出课程包。给一致性对比和调试用。
//
// 用法：node tools/js_course_build.mjs <deck.json> <原文件> [输出.json]
// deck.json 的样子：{kind, title, pages: [{n, title, lines}], toc: [[层级, 标题, 起始页]], dividers: [页码]}
import { readFileSync, writeFileSync } from "node:fs";

import { buildPackage } from "../web/core/course_builder.js";

const [, , deckPath, sourcePath, outPath] = process.argv;
if (!deckPath || !sourcePath) {
  console.error("用法：node tools/js_course_build.mjs <deck.json> <原文件> [输出.json]");
  process.exit(2);
}
const raw = JSON.parse(readFileSync(deckPath, "utf8"));
const deck = { kind: raw.kind, title: raw.title, pages: raw.pages, toc: raw.toc || [], dividers: new Set(raw.dividers || []),
  bytes: new Uint8Array(readFileSync(sourcePath)), sourceName: sourcePath };
const { package: pkg, warnings } = await buildPackage(deck, { filename: raw.filename || sourcePath.split("/").pop() });
const json = JSON.stringify({ package: pkg, warnings }, null, 1);
if (outPath) writeFileSync(outPath, json + "\n");
else process.stdout.write(json + "\n");
