# 课堂实时导图（lecture-live-map）

上课时实时把老师讲的内容结构化呈现：大纲树（高亮当前位置）、当前讲解点、新术语卡、关系链、滚动字幕；课后产出笔记。

同一个页面有两种运行方式：

| | 有本地助手 | 网页版（没有本地助手） |
|---|---|---|
| 声音识别 | 本机 whisper（不联网） | 浏览器自带识别（Chrome / Edge 需连谷歌，**请开启 VPN**；Safari 用苹果的识别） |
| 大脑 | 本地 Ollama / 云端 API | 云端密钥 / 浏览器自带模型（首次约 1 GB，从 huggingface.co 下，**要开 VPN**）/ 本地 Ollama，设置页手动选 |
| 课件 | 上传 PDF / PPTX / Word 自动生成课程包 | 打开课前准备好的课程包（`course_package.json`）或填网址 |
| 回放 | 有 | 没有 |

## 在线版

<https://kingbo1129.github.io/lecture-live-map/>：打开后先开启 VPN，再“课件”里打开课程包，设置页选一档大脑，然后“开始上课”。

- 浏览器自带模型下载不动：多半是没开 VPN（Chrome 要开系统代理或 TUN 模式）。
- 在线版想用本机的 Ollama：启动 Ollama 前设 `OLLAMA_ORIGINS=https://kingbo1129.github.io`，否则浏览器会拦掉。
- 模型也可以手动下载：[Releases](https://github.com/kingbo1129/lecture-live-map/releases) 里有同一个模型的全部文件（网页取不到它，只能手动下）。

## 本地助手

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt          # 国内可加 --index-url https://pypi.tuna.tsinghua.edu.cn/simple
python run.py 8765                       # 打开 http://localhost:8765
```

课件格式：PDF、PPTX、Word（有书签或章节页的效果最好）。本地大脑需要 [Ollama](https://ollama.com)；没有的话可以在设置页填自己的云端 API（OpenAI 兼容）。

## 目录

- `web/`：页面（`core/` 是浏览器端的大脑规则、实时整理、语音识别、模型装载；与 Python 版同一套规则）
- `app/`：本地助手（识别、实时会话、课件解析、HTTP 服务）
- `tests/`、`tests-js/`：测试；`tools/`：评估与浏览器验证脚本

## 测试

```bash
node --test tests-js/brain.test.mjs tests-js/live-core.test.mjs tests-js/asr-browser.test.mjs
python tools/js_parity.py            # 指令修补：Python 与 JS 逐条一致
python tools/js_live_parity.py       # 真实课堂转写：两边整理流程逐批一致
python tools/web_mode_test.py        # 网页版页面（无本地助手）
python tools/browser_live_test.py    # 本地助手模式页面
```
