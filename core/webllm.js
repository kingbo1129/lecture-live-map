// 把轻量模型装进浏览器（WebLLM）。只在使用者选“浏览器自带模型”时才会加载 6.8MB 的运行库。
import { DEFAULT_WEB_MODEL, WEB_MODELS, makeBrain } from "./brain.js";

export { DEFAULT_WEB_MODEL, WEB_MODELS };

// 模型文件去哪里拿（按顺序试）。WebLLM 会在基地址后面自动接 <模型名>/resolve/main/<文件名>。
//   1. 本地助手：课前用 tools/fetch_web_model.py 下好，上课时不依赖网络。
//   2. 国内镜像：没有本地助手时从 hf-mirror.com 下（速度不稳，huggingface.co 国内直连不通）。
//   3. 本项目在 GitHub 上的发布文件（标签名固定为 resolve/main，WebLLM 会在基地址后面接 resolve/main/<文件名>）
export const RELEASE_BASE = "https://github.com/kingbo1129/lecture-live-map/releases/download/";

export function defaultModelBases() {
  return ["web-models/", RELEASE_BASE, "https://hf-mirror.com/mlc-ai/"];
}

const absolute = (url) => new URL(url, document.baseURI).href;

export function supportsWebGPU() {
  return typeof navigator !== "undefined" && !!navigator.gpu;
}

export function webModelInfo(modelId = DEFAULT_WEB_MODEL) {
  return WEB_MODELS[modelId] || null;
}

/**
 * 装好模型，返回一个大脑（WebBrain）。装载失败会抛 Error，message 可以直接给使用者看。
 * @param {{ modelId?: string, modelBases?: string[], libBase?: string, onProgress?: (p: {text: string, progress: number}) => void }} options
 */
export async function loadWebBrain(options = {}) {
  const modelId = options.modelId || DEFAULT_WEB_MODEL;
  const info = WEB_MODELS[modelId];
  if (!info) throw new Error(`不认识的模型：${modelId}`);
  if (!supportsWebGPU()) throw new Error("这个浏览器或这台电脑不支持 WebGPU，用不了浏览器里的模型。请换新版 Chrome 或 Edge，或改用云端密钥 / 本地 Ollama。");
  const bases = options.modelBases?.length ? options.modelBases : defaultModelBases();
  const libBase = options.libBase ? absolute(options.libBase) : absolute("vendor/web-llm-libs/");
  const onProgress = options.onProgress || (() => {});
  let webllm;
  try {
    webllm = await import("../vendor/web-llm/index.js");
  } catch (exc) {
    throw new Error(`浏览器模型的运行库没加载到（${libBase || ""}vendor/web-llm/index.js）：${exc.message || exc}`);
  }
  const base = webllm.prebuiltAppConfig.model_list.find((m) => m.model_id === modelId);
  if (!base) throw new Error(`运行库里没有这个模型：${modelId}`);
  let lastError = null;
  for (let i = 0; i < bases.length; i++) {
    const entry = {
      ...base,
      model: absolute(bases[i]) + modelId,
      model_lib: libBase + info.lib,  // 原地址 raw.githubusercontent.com 国内直连不通，放到自己这边
    };
    let lastPct = -1;
    try {
      const engine = await webllm.CreateMLCEngine(modelId, {
        appConfig: { model_list: [entry] },
        initProgressCallback: (p) => {
          const pct = Math.round((p.progress || 0) * 20);
          if (pct !== lastPct) { lastPct = pct; onProgress({ text: p.text, progress: p.progress || 0 }); }
        },
        logLevel: "ERROR",
      });
      return makeBrain("web", { model: modelId }, engine);
    } catch (exc) {
      lastError = exc;
      console.warn(`模型文件从 ${bases[i]} 取失败，换下一个来源`, exc);
    }
  }
  throw new Error(`模型文件下载不下来（${modelId}，${info.download}）。可能是网络不通。有本地助手的话，先运行 tools/fetch_web_model.py 把模型下好。(${lastError && lastError.message ? lastError.message.slice(0, 120) : lastError})`);
}
