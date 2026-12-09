// AutoDJ 再生エンジン（Web Audio API）
// mp3 は切らない。各曲を「この秒から、この秒まで」と指定して1本のソースで鳴らし、
// つなぎ目は音量のフェードと低音カットの切り替えだけで行う（サーバの render.py と同じ考え方）。
//
// 時間の対応:
//   曲0 の start が ミックス 0秒。
//   曲i (i>=1) の in 秒が、曲i-1 の out 秒と同じミックス時刻に来るように並べる。
//   曲i は in の L 秒手前（L = 重ねる拍数 × 曲i の1拍の長さ）から鳴り始めてフェードイン。
//   曲i-1 は out の L' 秒手前からフェードアウトして out で止まる。どちらも out / in は小節頭。

const HP_ON = 180;   // 低音カット時のハイパス周波数(Hz)
const HP_OFF = 10;   // 実質スルー
const CUT = 0.012;   // カットイン: プチッと鳴らない程度の極短いフェード(秒)

// AudioContext と読み込んだ音声は、計画を作り直しても使い回す
let sharedCtx = null;
const BUFFERS = new Map();
export function audioContext() {
  if (!sharedCtx) {
    sharedCtx = new (window.AudioContext || window.webkitAudioContext)();
    const c = sharedCtx;
    c.master = c.createGain();
    c.analyser = c.createAnalyser();
    c.analyser.fftSize = 2048;
    c.analyser.smoothingTimeConstant = 0.75;
    // DJ の EQ（低・中・高）とフィルター（左に回すと高音が消え、右に回すと低音が消える）。ミックス全体にかかる
    const band = (type, freq, q) => { const f = c.createBiquadFilter(); f.type = type; f.frequency.value = freq; if (q) f.Q.value = q; return f; };
    c.eq = { low: band("lowshelf", EQ_LOW), mid: band("peaking", EQ_MID, 0.7), high: band("highshelf", EQ_HIGH) };
    c.flt = { lp: band("lowpass", 22000, 0.9), hp: band("highpass", 10, 0.9) };
    c.master.connect(c.eq.low).connect(c.eq.mid).connect(c.eq.high).connect(c.flt.hp).connect(c.flt.lp)
      .connect(c.analyser).connect(c.destination);
    // エコー（拍に合わせたディレイ）: master → 送り → ディレイ ⇄ 戻し、ディレイ → EQ の入口。送りを 0 にしても残響は残る（エコーアウト）
    c.echo = { send: c.createGain(), delay: c.createDelay(4), fb: c.createGain(), tone: band("highpass", 250) };
    c.echo.send.gain.value = 0;
    c.echo.fb.gain.value = 0;
    c.master.connect(c.echo.send).connect(c.echo.delay).connect(c.echo.tone).connect(c.echo.fb).connect(c.echo.delay);
    c.echo.tone.connect(c.eq.low);
  }
  return sharedCtx;
}

// ---- EQ・フィルター（すぐ効く。値は再生をやり直しても残る）
const EQ_LOW = 220, EQ_MID = 1000, EQ_HIGH = 3500;
export const EQ_MIN = -26, EQ_MAX = 6, KILL_DB = -40;
const eqState = { low: 0, mid: 0, high: 0, kill: { low: false, mid: false, high: false }, filter: 0 };
export function eqGet() { return JSON.parse(JSON.stringify(eqState)); }
function applyEq() {
  const c = audioContext(), t = c.currentTime;
  for (const b of ["low", "mid", "high"]) {
    c.eq[b].gain.setTargetAtTime(eqState.kill[b] ? KILL_DB : eqState[b], t, 0.015);
  }
  // フィルター: -1（低い音だけ）〜 0（そのまま）〜 +1（高い音だけ）。周波数は耳に合わせて対数で動かす
  const x = eqState.filter;
  const lp = x < 0 ? 22000 * Math.pow(250 / 22000, Math.min(1, -x)) : 22000;
  const hp = x > 0 ? 10 * Math.pow(4000 / 10, Math.min(1, x)) : 10;
  c.flt.lp.frequency.setTargetAtTime(lp, t, 0.02);
  c.flt.hp.frequency.setTargetAtTime(hp, t, 0.02);
  // 真ん中付近は共鳴を弱く（何もしていないときに音が変わらないように）
  const q = Math.abs(x) < 0.03 ? 0.7 : 0.7 + Math.abs(x) * 5;
  c.flt.lp.Q.setTargetAtTime(q, t, 0.05);
  c.flt.hp.Q.setTargetAtTime(q, t, 0.05);
}
export function eqSet(change) {
  for (const k of ["low", "mid", "high"]) if (change[k] != null) eqState[k] = Math.max(EQ_MIN, Math.min(EQ_MAX, +change[k]));
  if (change.kill) Object.assign(eqState.kill, change.kill);
  if (change.filter != null) eqState.filter = Math.max(-1, Math.min(1, +change.filter));
  applyEq();
  return eqGet();
}
// エコー: on のあいだ音を送る。beat = 1拍の秒、frac = 何拍おきに返すか（1/2・3/4・1）
const echoState = { on: false, frac: 0.75, beat: 0.5 };
export function echoGet() { return { ...echoState }; }
export function echoSet(change) {
  Object.assign(echoState, change);
  const c = audioContext(), t = c.currentTime;
  const time = Math.min(3.9, Math.max(0.05, echoState.beat * echoState.frac));
  if (Math.abs(c.echo.delay.delayTime.value - time) > 1e-3) c.echo.delay.delayTime.setTargetAtTime(time, t, 0.05);
  c.echo.send.gain.setTargetAtTime(echoState.on ? 0.7 : 0, t, 0.01);
  // 止めたあとも少し長く響かせる
  c.echo.fb.gain.setTargetAtTime(echoState.on ? 0.5 : 0.55, t, 0.02);
  return echoGet();
}

// 録音: EQ・フィルター・エコー・ループを通したあとの音（聞こえている音）をそのまま録る
let rec = null;
export function recStart() {
  const c = audioContext();
  if (rec) return;
  if (!c.recDest) { c.recDest = c.createMediaStreamDestination(); c.flt.lp.connect(c.recDest); }
  const type = ["audio/webm;codecs=opus", "audio/mp4", "audio/webm"].find((t) => window.MediaRecorder && MediaRecorder.isTypeSupported(t));
  if (!type) throw new Error("このブラウザは録音に対応していません");
  const mr = new MediaRecorder(c.recDest.stream, { mimeType: type, audioBitsPerSecond: 256000 });
  rec = { mr, chunks: [], type, started: Date.now() };
  mr.ondataavailable = (e) => { if (e.data.size) rec.chunks.push(e.data); };
  mr.start(1000);
}
export function recState() { return rec ? { on: true, sec: (Date.now() - rec.started) / 1000 } : { on: false, sec: 0 }; }
export function recStop() {
  return new Promise((resolve) => {
    if (!rec) return resolve(null);
    const r = rec;
    r.mr.onstop = () => { rec = null; resolve({ blob: new Blob(r.chunks, { type: r.type }), ext: r.type.includes("mp4") ? "m4a" : "webm" }); };
    r.mr.stop();
  });
}

export function eqReset() { return eqSet({ low: 0, mid: 0, high: 0, filter: 0, kill: { low: false, mid: false, high: false } }); }
export async function loadBuffer(id, url) {
  if (BUFFERS.has(id)) return BUFFERS.get(id);
  const p = (async () => {
    const res = await fetch(url);
    if (!res.ok) throw new Error(`音声を取得できません (${res.status})`);
    return await audioContext().decodeAudioData(await res.arrayBuffer());
  })();
  BUFFERS.set(id, p);
  p.catch(() => BUFFERS.delete(id));
  return p;
}

// BPM・キーを合わせた計画は、加工済みの音声（audio_url）とその秒数（pb_*）で鳴らす
export function toPlayback(plan) {
  const items = plan.items.map((it) => ({ ...it, start: it.pb_start ?? it.start, end: it.pb_end ?? it.end }));
  const transitions = plan.transitions.map((t) => ({ ...t, out: t.pb_out ?? t.out, in: t.pb_in ?? t.in }));
  return { ...plan, items, transitions };
}

export class MixPlayer {
  constructor(plan) {
    plan = toPlayback(plan);
    this.plan = plan;
    this.ctx = null;
    this.buffers = new Map();
    this.timer = null;
    this.nodes = [];
    this.playing = false;
    this.t0 = 0;        // 再生開始したミックス時刻
    this.ctxStart = 0;  // そのときの ctx.currentTime
    this.layout = computeLayout(plan);
  }

  get duration() { return this.layout.total; }

  get analyser() { return audioContext().analyser; }

  async load(onProgress) {
    this.ctx = audioContext();
    // 同じ曲でも、テンポ・キーを変えた音声は別物として読む（audio_url ごと）
    const urls = [...new Set(this.plan.items.map((it) => it.audio_url))];
    let done = 0;
    await Promise.all(urls.map(async (url) => {
      if (!this.buffers.has(url)) {
        const it = this.plan.items.find((x) => x.audio_url === url);
        try {
          this.buffers.set(url, await loadBuffer(url, url));
        } catch (e) {
          throw new Error(`音声を取得できません: ${it.title}`);
        }
      }
      done += 1;
      onProgress && onProgress(done / urls.length);
    }));
  }

  now() {
    if (!this.playing) return this.t0;
    if (this.loop) {        // ループ中: a〜b を回り続ける
      const { a, b, m0, ctxStart } = this.loop;
      const L = b - a;
      return a + ((((m0 - a) + (this.ctx.currentTime - ctxStart)) % L) + L) % L;
    }
    return this.t0 + (this.ctx.currentTime - this.ctxStart);
  }

  // この曲の拍の長さ（ミックスの秒。BPM を合わせた音声ならその速さ）と、拍の基準（小節頭のミックス時刻）
  beatAt(mix) {
    const { index } = this.locate(mix);
    const seg = this.layout.segments[index];
    const it = this.plan.items[index];
    return { index, seg, beat: 60 / (it.bpm || 120), origin: seg.mixAnchor };
  }

  // ループ: いまの位置の直前の拍から beats 拍ぶんを繰り返す。ループ中に呼ぶと、始まりはそのままで長さだけ変える
  setLoop(beats) {
    if (!this.playing) return null;
    const m = this.now();
    let a, beat, index;
    if (this.loop) ({ a, beat, index } = this.loop);
    else {
      const g = this.beatAt(m);
      ({ beat, index } = g);
      a = g.origin + Math.floor((m - g.origin) / beat + 1e-6) * beat;
    }
    let b = a + beats * beat;
    // 曲の終わりをはみ出すときは、拍の単位で前にずらす（はみ出した所は音が無いので）
    const seg0 = this.layout.segments[index];
    if (b > seg0.mixEnd) {
      const back = Math.ceil((b - seg0.mixEnd) / beat - 1e-6) * beat;
      a = Math.max(seg0.mixStart, a - back);
      b = a + beats * beat;
    }
    const pos = a + ((((m - a) % (b - a)) + (b - a)) % (b - a));
    this._stopNodes();
    clearTimeout(this.timer);
    const ctx = this.ctx;
    const when = ctx.currentTime + 0.02;
    // ループの範囲をまたいで鳴っている曲（ふつうは1曲。つなぎ目の途中なら2曲）を、その範囲だけ繰り返し鳴らす
    for (const seg of this.layout.segments) {
      if (seg.mixStart > a + 1e-3 || seg.mixEnd < b - 1e-3) continue;
      const src = ctx.createBufferSource();
      src.buffer = this.buffers.get(seg.audio_url);
      src.loop = true;
      src.loopStart = seg.toPos(a);
      src.loopEnd = seg.toPos(b);
      const hp = ctx.createBiquadFilter();
      hp.type = "highpass";
      hp.Q.value = 0.7;
      hp.frequency.value = seg.hpAt(pos);
      const gain = ctx.createGain();
      gain.gain.value = seg.gainAt(pos);
      src.connect(hp).connect(gain).connect(ctx.master);
      src.start(when, seg.toPos(pos));
      this.nodes.push(src);
    }
    this.loop = { a, b, beat, beats, index, m0: pos, ctxStart: when };
    this.onloop && this.onloop(this.loop);
    return this.loop;
  }

  // ループを抜けて、その位置から続ける（あとの予定はループした分だけ後ろにずれる）
  exitLoop() {
    if (!this.loop) return;
    const m = this.now();
    this.loop = null;
    this.onloop && this.onloop(null);
    if (this.playing) this.play(m);
  }

  // つなぎ目 k の前後だけ試聴する
  async preview(k, before = 8, after = 8) {
    const t = this.layout.transitionsMix[k];
    await this.play(Math.max(0, t - before), t + after);
  }

  async play(fromMix = 0, untilMix = null) {
    await this.load();
    this.stop();
    if (this.loop) { this.loop = null; this.onloop && this.onloop(null); }
    if (this.ctx.state === "suspended") await this.ctx.resume();
    const ctx = this.ctx;
    const startAt = ctx.currentTime + 0.12;
    this.t0 = Math.max(0, Math.min(fromMix, this.layout.total - 0.05));
    this.ctxStart = startAt;
    const T0 = this.t0;
    const abs = (mix) => startAt + (mix - T0);

    for (const seg of this.layout.segments) {
      if (seg.mixEnd <= T0) continue;
      const buf = this.buffers.get(seg.audio_url);
      const src = ctx.createBufferSource();
      src.buffer = buf;
      const hp = ctx.createBiquadFilter();
      hp.type = "highpass";
      hp.Q.value = 0.7;
      const gain = ctx.createGain();
      src.connect(hp).connect(gain).connect(ctx.master);

      const skip = Math.max(0, T0 - seg.mixStart);            // 途中から再生する場合
      const offset = seg.posStart + skip;
      const dur = seg.posEnd - offset;
      if (dur <= 0.01) continue;
      const when = abs(Math.max(seg.mixStart, T0));

      // 音量（等パワーのフェード）。フェードの曲線と同じ時刻に別の予約を入れると例外になるので、
      // 曲線が鳴り始めから始まるときは最初の値の予約をしない（曲線の最初の値がそのまま使われる）
      const from = Math.max(seg.mixStart, T0);
      // 短く流す曲では、入るフェードと出るフェードがくっつく・重なることがある。予約が少しでも重なると
      // ブラウザが例外にして再生が止まるので、くっつく・重なるフェードは1本の曲線にまとめる（音量は gainAt が両方を掛け合わせる）
      const fades = [];
      for (const f of [seg.fadeIn, seg.fadeOut].filter((x) => x && x.mixTo - Math.max(x.mixFrom, T0) > 0.002)
        .map((x) => ({ a: Math.max(x.mixFrom, T0), b: x.mixTo })).sort((x, y) => x.a - y.a)) {
        const last = fades[fades.length - 1];
        if (last && f.a <= last.b + 0.01) last.b = Math.max(last.b, f.b);
        else fades.push(f);
      }
      if (!fades.some((f) => f.a <= from + 1e-4)) gain.gain.setValueAtTime(seg.gainAt(from), when);
      for (const f of fades) {
        const a = f.a, b = f.b;
        const n = Math.max(2, Math.ceil((b - a) * 60));
        const curve = new Float32Array(n);
        for (let k = 0; k < n; k++) curve[k] = seg.gainAt(a + ((b - a) * k) / (n - 1));
        gain.gain.setValueCurveAtTime(curve, abs(a), b - a);
      }
      // 低音カット: 入る曲は重なりの前半、出る曲は重なりの後半
      hp.frequency.setValueAtTime(seg.hpAt(from), when);
      for (const [t, v] of seg.hpEvents) if (t > T0) hp.frequency.setValueAtTime(v, abs(t));

      src.start(when, offset, dur);
      this.nodes.push(src);
    }
    this.playing = true;
    const until = untilMix == null ? this.layout.total : Math.min(untilMix, this.layout.total);
    this.timer = setTimeout(() => { this.stop(); this.onend && this.onend(); },
                            Math.max(0, (until - T0) * 1000 + 150));
  }

  stop() {
    clearTimeout(this.timer);
    if (this.playing) this.t0 = this.now();
    this._stopNodes();
    this.playing = false;
    if (this.loop) { this.loop = null; this.onloop && this.onloop(null); }
  }

  _stopNodes() {
    for (const n of this.nodes) { try { n.stop(); } catch (e) { /* 既に停止 */ } }
    this.nodes = [];
  }

  // ミックス時刻 → (何曲目, その曲の何秒)
  locate(mix) {
    const segs = this.layout.segments;
    for (let i = segs.length - 1; i >= 0; i--) {
      // pos は元の曲の秒数（テンポを変えた音声なら倍率を戻す）
      if (mix >= segs[i].mixAnchor || i === 0) return { index: i, pos: segs[i].toPos(mix) * segs[i].rate };
    }
    return { index: 0, pos: 0 };
  }

  mixTimeOfTransition(k) { return this.layout.transitionsMix[k]; }
}

export function computeLayout(plan) {
  const { items, transitions } = plan;
  const segs = [];
  const transitionsMix = [];
  let base = 0;              // 曲i の anchor が来るミックス時刻
  for (let i = 0; i < items.length; i++) {
    const it = items[i];
    const anchor = it.start;  // 曲0: start / 曲i: in（= start）
    const b = base;           // この曲用に値を固定（base はループで書き換わる）
    const toMix = (p) => b + (p - anchor);
    const prev = i > 0 ? transitions[i - 1] : null;
    const next = i < transitions.length ? transitions[i] : null;
    const len = (t) => (!t ? 0 : t.overlap_beats > 0 ? (t.overlap_beats * 60) / it.bpm : CUT);
    const Lin = len(prev);
    const Lout = len(next);
    const posStart = Math.max(0, it.start - Lin);
    const posEnd = it.end;
    // 曲の頭（in が 0 秒付近）から入るときは、in より前に音が無いので、鳴り始め（0 秒）からフェードインする。
    // フェードの開始を鳴り始めより前にすると、音量の予約（setValueCurveAtTime）が重なって再生が止まる。
    const fadeIn = prev && it.start - posStart > 0.005 ? { mixFrom: toMix(posStart), mixTo: toMix(it.start) } : null;
    const fadeOut = next ? { mixFrom: toMix(it.end - Lout), mixTo: toMix(it.end) } : null;
    const gainAt = (m) => {
      let g = 1;
      if (fadeIn && m < fadeIn.mixTo) {
        const x = Math.min(1, Math.max(0, (m - fadeIn.mixFrom) / (fadeIn.mixTo - fadeIn.mixFrom)));
        g *= Math.sin((x * Math.PI) / 2);
      }
      if (fadeOut && m > fadeOut.mixFrom) {
        const x = Math.min(1, Math.max(0, (m - fadeOut.mixFrom) / (fadeOut.mixTo - fadeOut.mixFrom)));
        g *= Math.cos((x * Math.PI) / 2);
      }
      return g;
    };
    const hpEvents = [];
    // 低音の入れ替え（カットインのときはしない）
    const swapIn = fadeIn && prev.overlap_beats > 0;
    const swapOut = fadeOut && next.overlap_beats > 0;
    if (swapIn) hpEvents.push([(fadeIn.mixFrom + fadeIn.mixTo) / 2, HP_OFF]);
    if (swapOut) hpEvents.push([(fadeOut.mixFrom + fadeOut.mixTo) / 2, HP_ON]);
    const hpAt = (m) => {
      if (swapIn && m < (fadeIn.mixFrom + fadeIn.mixTo) / 2) return HP_ON;
      if (swapOut && m >= (fadeOut.mixFrom + fadeOut.mixTo) / 2) return HP_ON;
      return HP_OFF;
    };
    segs.push({
      index: i, track_id: it.track_id, audio_url: it.audio_url, rate: it.rate || 1, title: it.title, posStart, posEnd,
      mixStart: toMix(posStart), mixEnd: toMix(posEnd), mixAnchor: toMix(anchor),
      fadeIn, fadeOut, gainAt, hpAt, hpEvents, toPos: (m) => anchor + (m - b),
    });
    if (next) {
      transitionsMix.push(toMix(it.end));
      base = toMix(it.end);
    }
  }
  const last = segs[segs.length - 1];
  return { segments: segs, total: last ? last.mixEnd : 0, transitionsMix };
}
