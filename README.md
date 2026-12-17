# 课堂实时导图（lecture-live-map）

上课时实时把老师讲的内容结构化呈现：大纲树（高亮当前位置）、当前讲解点、新术语卡、关系链、滚动字幕；课后产出笔记。

同一个页面有两种运行方式：

| | 有本地助手 | 网页版（没有本地助手） |
|---|---|---|
| 声音识别 | 本机 whisper（不联网） | 浏览器自带识别（Chrome / Edge 需连谷歌，**请开启 VPN**；Safari 用苹果的识别） |
| 大脑 | 本地 Ollama / 云端 API | 云端密钥 / 浏览器自带模型（首次约 1 GB，从 huggingface.co 下，**要开 VPN**）/ 本地 Ollama，设置页手动选 |
| 课件 | 上传 PDF / PPTX / Word 自动生成课程包 | 上传 PDF / PPTX / Word，在浏览器里直接生成课程包（课件不会上传到任何服务器）；也可以打开 `course_package.json` 或填网址 |
| 回放 | 有 | 没有 |

## 在线版

<https://kingbo1129.github.io/lecture-live-map/>：打开后先开启 VPN，再点“课件”上传一份课件（PDF、PPTX、Word，第一次上传时会下载几 MB 的解析组件），设置页选一档大脑，然后“开始上课”。已经有的 `course_package.json` 也可以直接打开。

- 浏览器自带模型下载不动：多半是没开 VPN（Chrome 要开系统代理或 TUN 模式）。
- 网页版提示“读不到文字、没有嵌入字体”：这种 PDF（多见于部分中文课件）只在本地助手版能读全，或者用 PowerPoint / Word 重新导出一次 PDF（导出时嵌入字体）再上传。
- 在线版想用本机的 Ollama：启动 Ollama 前设 `OLLAMA_ORIGINS=https://kingbo1129.github.io`，否则浏览器会拦掉。
- 模型也可以手动下载：[Releases](https://github.com/kingbo1129/lecture-live-map/releases) 里有同一个模型的全部文件（网页取不到它，只能手动下）。

## 本地助手

不用 VPN，识别和整理都在自己的电脑上做（识别和大脑的准确度比网页版高）。

```bash
bash install.sh          # 一条命令装好：建环境、装依赖、下载识别模型（约 460 MB）
python run.py 8765       # 打开 http://localhost:8765 ；macOS 也可以直接双击 start.command
```

手工安装（或者安装脚本不行时）：

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt          # 国内可加 --index-url https://pypi.tuna.tsinghua.edu.cn/simple
python run.py 8765                       # 打开 http://localhost:8765
```

识别模型和语言在页面的“设备”里选：

| 电脑 | 识别模型 | 语言 |
|---|---|---|
| Apple 芯片、8 GB 以上内存 | large-v3，用“图形处理器”（最准，第一次要下载约 3 GB，需要能访问 huggingface.co） | 老师说粤语选“粤语”，说普通话选“中文” |
| Apple 芯片、8 GB 以下 | small，用“图形处理器” | 中文 |
| Windows / 普通 CPU | small，用“处理器” | 中文 |

small 及更小的模型识别不了粤语。离电脑远、教室回声大时，识别会变差，尽量把电脑放在靠近老师的位置。

课件格式：PDF、PPTX、Word（有书签或章节页的效果最好）。网页版也可以直接上传这三种课件。本地大脑需要 [Ollama](https://ollama.com)；没有的话可以在设置页填自己的云端 API（OpenAI 兼容）。

## 目录

- `web/`：页面（`core/` 是浏览器端的大脑规则、实时整理、语音识别、模型装载、课件解析；与 Python 版同一套规则）；`vendor/` 是浏览器端用的第三方组件（jieba-wasm 分词、pdf.js），只在第一次上传课件时加载
- `app/`：本地助手（识别、实时会话、课件解析、HTTP 服务）
- `tests/`、`tests-js/`：测试；`tools/`：评估与浏览器验证脚本

## 测试

```bash
node --test tests-js/brain.test.mjs tests-js/live-core.test.mjs tests-js/asr-browser.test.mjs
python tools/js_parity.py            # 指令修补：Python 与 JS 逐条一致
python tools/js_live_parity.py       # 真实课堂转写：两边整理流程逐批一致
python tools/web_mode_test.py        # 网页版页面（无本地助手）
python tools/web_upload_test.py      # 网页版上传课件生成课程包（真实浏览器；有中文字体的电脑上，PPTX / DOCX 和嵌入字体的 PDF 应与 Python 版一致）
python tools/js_course_parity.py     # 课件 → 课程包的规则：Python 与 JS 逐项一致
python tools/browser_live_test.py    # 本地助手模式页面
```
