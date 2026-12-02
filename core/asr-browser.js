// 浏览器自带的语音识别（Web Speech API）。没有本地助手时，网页版用它来听。
// 注意：Chrome / Edge 会把声音上传到谷歌的服务器识别，网络不通就报 network；Safari 走苹果的识别。
// 它给不出每句话的时间，也没有标点：这里用“这一段是从什么时候开始听的”估算时间。
// 另外它听一会儿（约一分钟，或安静几秒）就会自己停，必须自动重新开始。

const RECOGNITION = () => {
  if (typeof window === "undefined") return null;
  return window.SpeechRecognition || window.webkitSpeechRecognition || null;
};

export function speechSupported() {
  return RECOGNITION() !== null;
}

// 能从浏览器直接说清楚的原因。别的错误给一个通用说法。
const WHY = {
  "not-allowed": "浏览器没有获得麦克风权限，请在地址栏的权限设置里允许麦克风",
  "service-not-allowed": "系统没有允许这个浏览器使用麦克风（系统设置 → 隐私与安全性 → 麦克风）",
  network: "连不上语音识别服务。Chrome 的识别要经过谷歌服务器，请确认代理已经打开（系统代理或 TUN 模式）",
  "audio-capture": "找不到可用的麦克风，请检查麦克风是否插好、是否被别的程序占用",
  "language-not-supported": "这个识别服务不支持所选的语言",
};

export const DEFAULT_LANG = "zh-CN";

export class BrowserSpeech {
  /**
   * @param {{ lang?: string, onFinal?: (r: {text: string, start: number, end: number, ms: number}) => void,
   *            onPartial?: (text: string) => void, onState?: (state: string, message?: string) => void,
   *            SR?: any, now?: () => number }} options
   *   SR / now 用来测试时替换；start/end 是相对 startedAt 的秒数。
   */
  constructor(options = {}) {
    this.lang = options.lang || DEFAULT_LANG;
    this.onFinal = options.onFinal || null;
    this.onPartial = options.onPartial || null;
    this.onState = options.onState || null;
    this.SR = options.SR === undefined ? RECOGNITION() : options.SR;
    this.now = options.now || (() => Date.now());
    this.startedAt = this.now(); // 页面上“开始上课”的时刻，用 setClock 对齐
    this.running = false;
    this.rec = null;
    this.listenStart = 0;   // 这一段是从什么时候开始听的
    this.pendingStart = 0;  // 这一段里还没出最终结果的部分从哪里算
    this.restarts = 0;
    this.finalCount = 0;
    this.lastPartial = "";
    // 滚动提交：Chrome 要等一段话结束（安静下来）才给最终结果，老师连着讲几分钟就一句都出不来。
    // 所以临时结果每稳定地多出一段，就先把前面的一段当一句话交出去；最终结果来了只交剩下的尾巴。
    this.chunkChars = options.chunkChars || 20;   // 每次交出去大约多少字
    this.margin = options.margin || 6;           // 临时结果比已交的多出这么多字，才认为前面的已经稳定
    this.committed = "";                         // 这一段里已经交出去的字
  }

  /** 把时钟对齐到页面的上课时刻（毫秒时间戳）。 */
  setClock(startedAt) {
    this.startedAt = startedAt;
  }

  _state(state, message) {
    if (this.onState) this.onState(state, message);
  }

  _open() {
    const rec = new this.SR();
    rec.lang = this.lang;
    rec.continuous = true;
    rec.interimResults = true;
    rec.maxAlternatives = 1;
    rec.onstart = () => {
      this.listenStart = this.now();
      this.pendingStart = this.listenStart;
      this.committed = "";
      this._state("listening");
    };
    rec.onresult = (event) => {
      let interim = "";
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const res = event.results[i];
        const text = res[0] ? res[0].transcript.trim() : "";
        if (!text) continue;
        if (res.isFinal) this._final(text);
        else interim += text;
      }
      this.lastPartial = interim;
      // 临时结果和已交出去的对不上（识别改了口）：不交，等最终结果
      if (interim.startsWith(this.committed)) {
        while (interim.length - this.committed.length >= this.chunkChars + this.margin) {
          const piece = interim.slice(this.committed.length, this.committed.length + this.chunkChars);
          this._emit(piece);
        }
      }
      if (interim && this.onPartial) this.onPartial(interim);
    };
    rec.onerror = (event) => {
      const code = event.error || "";
      if (code === "no-speech") return;   // 安静几秒而已，onend 之后会自动重新开始
      if (code === "aborted") return;
      if (code === "network") { this.stop(code); return; }
      if (code === "not-allowed" || code === "service-not-allowed" || code === "audio-capture") { this.stop(code); return; }
      this._state("listening");
    };
    rec.onend = () => {
      // 一段结束时还有没出最终结果的临时文字：丢掉它（通常这段话会在下一段里重新出现），重新开始
      this.lastPartial = "";
      if (this.running) this._start();
    };
    return rec;
  }

  _start() {
    try {
      this.rec = this._open();
      this.restarts++;
      this.rec.start();
    } catch (exc) {
      // 紧接着上一次结束时立刻 start，Chrome 偶尔会报 InvalidStateError；稍后再试
      setTimeout(() => { if (this.running) this._start(); }, 300);
    }
  }

  _emit(text) {
    const t = this.now();
    const start = Math.max(0, (this.pendingStart - this.startedAt) / 1000);
    const end = Math.max(start + 0.3, (t - this.startedAt) / 1000);
    this.pendingStart = t;
    this.committed += text;
    if (this.onFinal) this.onFinal({ text, start, end, ms: Math.round(t - this.listenStart) });
  }

  _final(text) {
    this.finalCount++;
    let common = 0;
    while (common < text.length && common < this.committed.length && text[common] === this.committed[common]) common++;
    const rest = text.slice(common).trim();
    // 已交出去的部分不重复交；剩下不足几个字的碎片（多半是语气词）不要
    if (rest.length >= (this.committed.length ? 4 : 1)) this._emit(rest);
    this.committed = "";
  }

  /** 开始听。先要一下麦克风权限（没有权限在这里就能知道原因），再开始识别。 */
  async start() {
    if (!this.SR) {
      this._state("error", "这个浏览器没有自带语音识别，请换 Chrome、Edge 或 Safari，或者运行本地助手");
      return false;
    }
    if (this.running) return true;
    if (typeof navigator !== "undefined" && navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        for (const track of stream.getTracks()) track.stop();
      } catch (exc) {
        const name = exc && exc.name;
        this._state("error", name === "NotAllowedError" ? WHY["not-allowed"] : name === "NotFoundError" ? WHY["audio-capture"] : `打不开麦克风：${(exc && exc.message) || exc}`);
        return false;
      }
    }
    this.running = true;
    this.restarts = 0;
    this._start();
    return true;
  }

  stop(reason = "") {
    this.running = false;
    const rec = this.rec;
    this.rec = null;
    if (rec) {
      rec.onend = null;
      rec.onerror = null;
      try { rec.stop(); } catch (e) { /* 已经停了 */ }
    }
    if (reason) this._state("error", WHY[reason] || `语音识别出错：${reason}`);
    else this._state("stopped");
  }
}

// 把识别结果接到实时整理器上：最终结果 → pushUtterance（切句、纠正术语、攒批、通知页面）；临时结果 → partial 事件给字幕用。
export function connectSpeech(org, speech, onAudio = () => {}) {
  speech.setClock(org.startedAt);
  speech.onFinal = (r) => {
    org.audioSeconds = Math.round((org.audioSeconds + r.end - r.start) * 100) / 100;
    onAudio(org.audioSeconds);
    org.pushUtterance([{ text: r.text, start: r.start, end: r.end }], 0, r.end - r.start, r.ms);
  };
  speech.onPartial = (text) => org.emit({ type: "partial", text });
  speech.onState = (state, message) => {
    if (state === "listening") {
      if (org.status !== "listening" && !org.thinking) org.status = "listening";
      org.emit({ type: "status", status: "listening", message: message || "正在听…" });
    } else if (state === "error") {
      org.emit({ type: "asr_error", message: message || "语音识别出错" });
    }
  };
  return speech;
}
