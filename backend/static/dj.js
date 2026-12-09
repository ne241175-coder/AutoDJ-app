// AutoDJ 画面（Figma「DJプロジェクト」UI ページを元にした流れ）
//   ローディング → 最初の曲（画面1）→ 次の曲（画面2）→ 最後の曲 → 繋ぎ方とつなぎ目の解説（画面4）→ 再生（画面5）
// 3曲のルートはスプレッドシートの「曲リスト」（ルート曲 → 中間曲 → 曲）から作る。
// ビルド不要: React UMD + htm。API は backend/app.py、再生は engine.js（mp3 は切らずに秒数指定で鳴らす）。
import { MixPlayer, loadBuffer, audioContext, eqGet, eqSet, eqReset, echoGet, echoSet, recStart, recStop, recState, EQ_MIN, EQ_MAX } from "./engine.js";

// 同じ Wi-Fi の人が http://192.168…/ で開くと navigator.clipboard が使えない（https か localhost だけ）ので、古いやり方でコピーする
async function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text);
  const ta = document.createElement("textarea");
  ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
  document.body.appendChild(ta); ta.select();
  const ok = document.execCommand("copy");
  ta.remove();
  if (!ok) throw new Error("このブラウザではコピーできません");
}

const { useState, useEffect, useRef, useMemo, useContext, createContext } = React;
const html = htm.bind(React.createElement);

const W = 1280, H = 832;                     // Figma のフレームサイズ
const PICK = ["#00b2ff", "#00ff4d", "#ff3df2"];   // 1曲目・2曲目・3曲目の色
const STYLE = {
  fade: { label: "フェードイン", color: "#ff3df2", desc: "長めに重ねて、じわっと入れ替える" },
  cut: { label: "カットイン", color: "#2f6bff", desc: "小節の頭でスパッと切り替える" },
  auto: { label: "おまかせ", color: "#ffe600", desc: "曲に合わせて自動で（テンポが近ければ1小節かけて混ぜる）" },
};
const STYLE_ORDER = ["fade", "cut", "auto"];
const ROLE_COLOR = {
  chorus: "#ff7a59", chorus_drop: "#d98a6c", verse: "#4f7cff", prechorus: "#2fd0b8", bridge: "#b07cff",
  intro: "#6b7280", outro: "#6b7280", interlude: "#4b5160", other: "#7b8392",
};
const STEPS = [
  { title: "最初の曲を選んでね", side: "right" },
  { title: "次の曲を選んでね", side: "left" },
  { title: "最後の曲を選んでね", side: "right" },
];

const fmt = (t) => {
  if (t == null || isNaN(t)) return "-:--";
  t = Math.max(0, t);
  const m = Math.floor(t / 60), s = Math.floor(t - m * 60);
  return `${m}:${String(s).padStart(2, "0")}`;
};
const api = async (url, opts) => {
  const r = await fetch(url, opts);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || `${r.status}`);
  return j;
};
// アンケートの同点の並び順を、画面を開くたびに変える（同じ画面の中では同じ）
const SURVEY_SEED = Math.random().toString(36).slice(2, 10);
const post = (url, body) => api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const hashHue = (s) => { let h = 0; for (const c of s || "") h = (h * 31 + c.charCodeAt(0)) % 360; return h; };
const usable = (t) => t && t.analyzed && t.file_exists;
const FONT = '"Hiragino Sans", "Hiragino Kaku Gothic ProN", "Noto Sans JP", system-ui, sans-serif';
const measureCtx = document.createElement("canvas").getContext("2d");
// 文字列を 100px・太字で描いたときの幅から、maxW に収まるフォントサイズを出す（太字の英字でも溢れないように実測）
const fitFont = (text, maxW, maxSize, minSize = 18, weight = 800) => {
  measureCtx.font = `${weight} 100px ${FONT}`;
  const w = measureCtx.measureText(text || "").width / 100;
  return Math.max(minSize, Math.min(maxSize, maxW / Math.max(1, w)));
};
const pct = (x) => (x == null ? "-" : `${Math.round(x * 100)}%`);

// ---------------------------------------------------------------- データのキャッシュ
const waveCache = new Map(), detailCache = new Map();
function useCached(cache, key, url) {
  const [v, setV] = useState(key != null ? cache.get(key) || null : null);
  useEffect(() => {
    if (key == null) { setV(null); return; }
    if (cache.has(key)) { setV(cache.get(key)); return; }
    let alive = true;
    setV(null);
    api(url).then((j) => { cache.set(key, j); alive && setV(j); }).catch(() => {});
    return () => { alive = false; };
  }, [key]);
  return v;
}
const useWave = (id) => { const w = useCached(waveCache, id, `/api/tracks/${id}/wave`); return w && w.peaks; };
const useDetail = (id, auto = false) => useCached(detailCache, id == null ? null : `${id}:${auto ? 1 : 0}`,
  `/api/tracks/${id}${auto ? "?auto=1" : ""}`);
const fetchDetail = async (id, auto = false) => {
  const k = `${id}:${auto ? 1 : 0}`;
  if (!detailCache.has(k)) detailCache.set(k, await api(`/api/tracks/${id}${auto ? "?auto=1" : ""}`));
  return detailCache.get(k);
};
const fetchWave = async (id) => {
  if (!waveCache.has(id)) waveCache.set(id, await api(`/api/tracks/${id}/wave`));
  return waveCache.get(id).peaks;
};

function useScale() {
  const [s, setS] = useState(1);
  useEffect(() => {
    const f = () => setS(Math.min(window.innerWidth / W, window.innerHeight / H));
    f();
    window.addEventListener("resize", f);
    return () => window.removeEventListener("resize", f);
  }, []);
  return s;
}

function useRaf(fn, on = true) {
  const ref = useRef(fn);
  ref.current = fn;
  useEffect(() => {
    if (!on) return;
    let id;
    const loop = () => { ref.current(); id = requestAnimationFrame(loop); };
    id = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(id);
  }, [on]);
}

// ---------------------------------------------------------------- 部品
function Jacket({ track, size, round, style }) {
  const [err, setErr] = useState(false);
  useEffect(() => setErr(false), [track && track.id]);
  const st = { width: size, height: size, ...style };
  const cls = `jk${round ? " round" : ""}`;
  if (!track) return html`<div class=${cls} style=${st}></div>`;
  if (!track.jacket || err) {
    const h = hashHue(track.title);
    const small = size < 90;   // 小さいときは頭の2文字だけ（折り返さない）
    return html`<div class=${cls + " gen" + (small ? " small" : "")} style=${{ ...st, fontSize: small ? size * 0.3 : Math.max(10, size * 0.13),
      background: `linear-gradient(135deg, hsl(${h},75%,52%), hsl(${(h + 70) % 360},70%,22%))` }}>${small ? [...track.title].slice(0, 2).join("") : track.title}</div>`;
  }
  // 動画サムネイルは 16:9 の上下に黒帯があるので、拡大して正方形に切り取る
  return html`<div class=${cls} style=${st}>
    <img src=${track.jacket} draggable="false" onError=${() => setErr(true)}
      style=${track.jacket_kind === "video" ? { transform: "scale(1.34)" } : null} /></div>`;
}

function Tri({ size = 90, color = "#ff3df2", fill = "#d9d9d9", stroke = 6, flip = false }) {
  const s = size;
  return html`<span class="tri"><svg width=${s} height=${s} viewBox="0 0 100 100" style=${flip ? { transform: "scaleX(-1)" } : null}>
    <path d="M14 8 L92 50 L14 92 Z" fill=${fill} stroke=${color} stroke-width=${(stroke * 100) / s} stroke-linejoin="round" /></svg></span>`;
}

function Vinyl({ label = "#ffe600", size = 260 }) {
  const grooves = [];
  for (let r = 46; r < 98; r += 4) grooves.push(html`<circle key=${r} cx="100" cy="100" r=${r} fill="none" stroke="#2a2a2a" stroke-width="1" />`);
  return html`<svg class="vinyl" width=${size} height=${size} viewBox="0 0 200 200">
    <circle cx="100" cy="100" r="99" fill="#0b0b0b" stroke="#333" stroke-width="1.5" />
    ${grooves}
    <path d="M100 4 A96 96 0 0 1 190 70" fill="none" stroke="rgba(255,255,255,.18)" stroke-width="6" stroke-linecap="round" />
    <circle cx="100" cy="100" r="36" fill=${label} />
    <circle cx="100" cy="100" r="22" fill="none" stroke="rgba(0,0,0,.25)" stroke-width="2" />
    <circle cx="100" cy="100" r="5" fill="#000" />
  </svg>`;
}

function Loading({ text = "LOADING", sub, progress }) {
  return html`<div class="loading"><div class="wrap">
    <${Vinyl} />
    <div class="txt">${text}</div>
    ${progress != null && html`<div class="bar"><i style=${{ width: `${Math.round(progress * 100)}%` }}></i></div>`}
    <div class="sub">${sub || ""}</div>
  </div></div>`;
}

// 波形（ピークの棒グラフ）。colorAt(t) で時刻ごとの色、range の外は暗く、progress まで明るく
// ---------------------------------------------------------------- 右上のメニュー（☰）
// 画面ごとに中身が変わる。各画面は useMenu() で受け取った ref に項目を入れておく（描画のたびに上書き）。
// 項目: { label, onClick, disabled, sub }・{ head: "見出し" }・{ info: "文字" }・{ sep: true }
const MenuCtx = createContext(null);
const useMenu = () => useContext(MenuCtx);

function Menu({ itemsRef, common, open, setOpen, badge }) {
  useEffect(() => {
    if (!open) return;
    const key = (e) => { if (e.key === "Escape") { setOpen(false); e.stopImmediatePropagation(); e.preventDefault(); } };
    window.addEventListener("keydown", key, true);
    return () => window.removeEventListener("keydown", key, true);
  }, [open]);
  const items = [...(itemsRef.current || []), ...(common || [])];
  return html`<div onClick=${(e) => e.stopPropagation()}>
    <button class=${`hamb${open ? " on" : ""}`} title="メニュー" onClick=${(e) => { e.currentTarget.blur(); setOpen(!open); }}>
      <i></i><i></i><i></i>${badge ? html`<b class="hamb-badge">${badge}</b>` : null}</button>
    ${open && html`<div class="menu-veil" onClick=${() => setOpen(false)}></div>`}
    ${open && html`<div class="menu">
      ${items.map((it, i) => it.sep ? html`<hr key=${i} />`
        : it.head ? html`<div key=${i} class="m-head">${it.head}</div>`
        : it.info ? html`<div key=${i} class="m-info">${it.info}</div>`
        : html`<button key=${i} class="m-item" disabled=${it.disabled}
            onClick=${(e) => { e.currentTarget.blur(); if (!it.keepOpen) setOpen(false); it.onClick && it.onClick(); }}>
            <span>${it.label}</span>${it.sub && html`<em>${it.sub}</em>`}</button>`)}
    </div>`}
  </div>`;
}

function Wave({ peaks, width, height, duration, colorAt, range, progress, onSeek, markers = [] }) {
  const ref = useRef();
  useEffect(() => {
    const c = ref.current;
    if (!c) return;
    const dpr = 2;
    c.width = width * dpr;
    c.height = height * dpr;
    const g = c.getContext("2d");
    g.scale(dpr, dpr);
    g.clearRect(0, 0, width, height);
    if (!peaks || !peaks.length) {
      g.fillStyle = "#222";
      g.fillRect(0, height / 2 - 1, width, 2);
      return;
    }
    const n = Math.min(peaks.length, Math.floor(width / 3));
    const bw = width / n;
    for (let k = 0; k < n; k++) {
      const i = Math.floor((k / n) * peaks.length);
      const t = (k / n) * duration;
      const p = Math.max(0.04, peaks[i]);
      const h = p * (height - 4);
      const inR = !range || (t >= range[0] && t <= range[1]);
      const played = progress != null && t <= progress;
      g.globalAlpha = !inR ? 0.22 : progress == null || played ? 1 : 0.55;
      g.fillStyle = colorAt ? colorAt(t) : "#fff";
      g.fillRect(k * bw + 0.5, (height - h) / 2, Math.max(1, bw - 1.2), h);
    }
    g.globalAlpha = 1;
    for (const m of markers) {
      g.fillStyle = m.color;
      g.fillRect((m.t / duration) * width - 1, 0, 2, height);
    }
    if (progress != null) {
      g.fillStyle = "#fff";
      g.fillRect((progress / duration) * width - 1, 0, 2, height);
    }
  }, [peaks, width, height, duration, range && range[0], range && range[1], progress, markers, colorAt]);
  const click = (e) => {
    if (!onSeek) return;
    const r = e.currentTarget.getBoundingClientRect();
    onSeek(((e.clientX - r.left) / r.width) * duration);
  };
  return html`<canvas ref=${ref} class=${onSeek ? "click" : ""} style=${{ width, height, display: "block" }} onClick=${click}></canvas>`;
}

const sectionColor = (detail) => (t) => {
  if (!detail) return "#fff";
  const s = detail.sections.find((x) => t >= x.start && t < (x.end ?? Infinity));
  return s ? ROLE_COLOR[s.role] || ROLE_COLOR.other : "#888";
};
const firstChorus = (detail) => {
  const c = detail && detail.sections.find((s) => s.role === "chorus");
  return c ? c.start : detail ? Math.min(45, (detail.duration || 60) / 3) : 0;
};

// ---------------------------------------------------------------- 画面1・2: 曲を選ぶ（3段階）
const ROW_H = 170;
// 円盤（Figma の楕円 1081×1136）。left = 左に半分隠れる（画面2）、right = 右に半分隠れる（画面1）
const WHEEL = {
  left: { L: -455, T: -199, centerY: 407, jx: 511, tx: 676, tw: 380, bigX: 690, bigY: 116, big: 520, titleX: 690 },
  right: { L: 675, T: -169, centerY: 399, jx: 64, tx: 225, tw: 300, bigX: 83, bigY: 116, big: 520, titleX: 83 },
};
const RX = 540, RY = 568;

function SelectScreen({ step, options, picks, byTitle, onPick, onBack, routesOk, onAdd, onAnalyze, notes, emptyText, hint, canBackFirst, onNotice }) {
  const canBack = step > 0 || canBackFirst;
  const menu = useMenu();
  const conf = STEPS[step];
  const G = WHEEL[conf.side];
  const [focus, setFocus] = useState(0);
  useEffect(() => setFocus(0), [step, options.map((t) => t.title).join(",")]);
  const cur = options[Math.min(focus, options.length - 1)];
  const color = PICK[step];

  // 試聴（ジャケットを押すとサビから）
  const audioRef = useRef(null);
  const [previewing, setPreviewing] = useState(null);
  const [pos, setPos] = useState(null);
  const stopPreview = () => {
    if (audioRef.current) { audioRef.current.pause(); audioRef.current = null; }
    setPreviewing(null);
    setPos(null);
  };
  useEffect(() => stopPreview, []);
  useEffect(() => { stopPreview(); }, [cur && cur.id, step]);
  const detail = useDetail(usable(cur) ? cur.id : null);
  const peaks = useWave(cur && cur.file_exists ? cur.id : null);
  const preview = () => {
    if (!cur || !cur.file_exists) return;
    if (previewing === cur.id) return stopPreview();
    stopPreview();
    const a = new Audio(`/api/audio/${cur.id}`);
    a.currentTime = firstChorus(detail);
    a.volume = 0.9;
    a.play().catch(() => {});
    audioRef.current = a;
    setPreviewing(cur.id);
  };
  useRaf(() => { if (audioRef.current) setPos(audioRef.current.currentTime); }, previewing != null);
  const seek = (t) => {
    if (!cur) return;
    if (previewing !== cur.id) preview();
    setTimeout(() => { if (audioRef.current) audioRef.current.currentTime = t; }, 0);
  };
  const choose = (t) => { if (usable(t)) { stopPreview(); onPick(t); } };
  menu.current = [
    { head: `${conf.title}（STEP ${step + 1} / 3）` },
    { label: previewing ? "■ 試聴を止める" : "▶ サビから試聴", sub: "スペース", onClick: preview, disabled: !cur || !cur.file_exists },
    { label: "この曲に決定", sub: "Enter", onClick: () => choose(cur), disabled: !usable(cur) },
    ...(canBack ? [{ label: step > 0 ? "◀ ひとつ前に戻る" : "◀ アンケートに戻る", onClick: onBack }] : []),
    ...(cur && !cur.file_exists ? [{ label: "この曲の音源を追加", sub: "手元のファイル", onClick: () => onAdd({ mode: "song", title: cur.title, useRoute: false }) }] : []),
    ...(cur && cur.file_exists && !cur.analyzed ? [{ label: "この曲を解析する", sub: "20秒くらい", onClick: () => onAnalyze(cur) }] : []),
    ...(cur && cur.analyzed && !cur.has_sheet_structure ? [{ label: "構成の下書きをコピー", sub: "シートの「構成」に貼る",
      onClick: async () => {
        try {
          const j = await (await fetch(`/api/structure_draft/${cur.id}`)).json();
          if (j.error) throw new Error(j.error);
          await copyText(j.tsv);
          onNotice && onNotice(`「${cur.title}」の構成の下書き（${j.rows} 行）をコピーしました。シートの「構成」タブの一番下に貼り、聞いて直したらメモの「下書き」を消してください`);
        } catch (e) { onNotice && onNotice(`コピーできませんでした: ${e.message}`, false); }
      } }] : []),
    { info: "曲の一覧はスクロールか ↑↓ キーで回せます" },
  ];

  const acc = useRef(0);
  const onWheel = (e) => {
    acc.current += e.deltaY;
    const stepPx = 70;
    if (Math.abs(acc.current) >= stepPx) {
      const d = Math.trunc(acc.current / stepPx);
      acc.current -= d * stepPx;
      setFocus((f) => Math.max(0, Math.min(options.length - 1, f + d)));
    }
  };
  useEffect(() => {
    const key = (e) => {
      if (e.key === "ArrowDown") { setFocus((f) => Math.min(options.length - 1, f + 1)); e.preventDefault(); }
      else if (e.key === "ArrowUp") { setFocus((f) => Math.max(0, f - 1)); e.preventDefault(); }
      else if (e.key === "Enter" || e.key === "ArrowRight") { if (cur) choose(cur); }
      else if (e.key === " ") { preview(); e.preventDefault(); }
      else if ((e.key === "Backspace" || e.key === "ArrowLeft" || e.key === "Escape") && canBack) onBack();
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  });

  const sgn = conf.side === "left" ? -1 : 1;   // 円盤のふちに沿う向き
  const rows = options.map((t, i) => {
    const dy = (i - focus) * ROW_H;
    if (Math.abs(i - focus) > 3) return null;
    const bend = (1 - Math.sqrt(Math.max(0, 1 - (dy / RY) ** 2))) * RX;
    const arc = bend * 0.55;
    const isCur = i === focus;
    // 円盤のふちは行が上下に離れるほど内側に来る（行は 0.55 ぶんしか寄らない）ので、そのぶん文字を小さくして収める
    const fs = isCur ? fitFont(t.title, G.tw, 60) : fitFont(t.title, G.tw - 40 - bend * 0.45, 44);
    return html`<div key=${t.id} class=${`row click${usable(t) ? "" : " off"}`}
      style=${{ top: G.centerY - G.T - ROW_H / 2, transform: `translate(${sgn * arc}px, ${dy}px)` }}
      onClick=${() => (isCur ? choose(t) : setFocus(i))}>
      <div class="sep"></div>
      <div class="jkw" style=${{ left: G.jx, boxShadow: isCur ? `0 0 0 5px ${color}, 0 0 0 10px ${color}80` : null }}>
        <${Jacket} track=${t} size=${122} />
      </div>
      <div class="ttl" style=${{ left: G.tx, fontSize: fs, fontWeight: isCur ? 700 : 500, top: (ROW_H - fs * 1.25) / 2, maxWidth: G.tw }}>${t.title}</div>
      ${!usable(t) && html`<div class="sub" style=${{ left: G.tx + 2, top: 122 }}>${!t.file_exists ? "音源なし" : "未解析"}</div>`}
      ${usable(t) && notes && notes.get(t.id) && html`<div class="sub note" style=${{ left: G.tx + 2, top: 120, maxWidth: G.tw - 6 }}>
        ${notes.get(t.id).badge && html`<b style=${{ background: color }}>${notes.get(t.id).badge}</b>`}<span class="why-t">${notes.get(t.id).line}</span></div>`}
      ${isCur && usable(t) && notes && notes.get(t.id) && notes.get(t.id).line2 && html`<div class="sub note2" style=${{ left: G.tx + 2, top: 143 }}>${notes.get(t.id).line2}</div>`}
    </div>`;
  });

  // ここまでに選んだ曲（パンくず）
  const crumbs = [0, 1, 2].map((k) => {
    const t = k < picks.length ? picks[k] : k === step ? cur : null;
    return html`<div key=${k} class="crumb">
      ${k > 0 && html`<${Tri} size=${22} color=${PICK[k % PICK.length]} stroke=${3} />`}
      <div class="cj2" style=${{ opacity: k > step ? 0.25 : k === step ? 0.85 : 1 }}>
        ${t ? html`<${Jacket} track=${t} size=${52} style=${{ boxShadow: `0 0 0 3px ${PICK[k % PICK.length]}` }} />`
            : html`<div class="empty-jk" style=${{ borderColor: PICK[k % PICK.length] }}>${k + 1}</div>`}
      </div>
    </div>`;
  });

  return html`<div class="screen" onWheel=${onWheel}>
    <div class="wheel" style=${{ left: G.L, top: G.T }}>${rows}
      ${!options.length && html`<div style=${{ position: "absolute", left: conf.side === "left" ? 560 : 120, top: 560, fontSize: 22, color: "#555" }}>
        ${emptyText || (routesOk ? "この先のルートがありません" : "ルートが読み込めません（sheet-sync を実行してください）")}</div>`}
    </div>
    <div class="knob" style=${conf.side === "left" ? { left: -61, top: G.centerY - 61 } : { left: W - 61, top: G.centerY - 61 }}></div>

    <div class="h1" style=${{ left: G.titleX, top: 32, fontSize: 38 }}>${conf.title}</div>
    <div class="stepno" style=${{ left: G.titleX, top: 84, color }}>STEP ${step + 1} / 3${hint && html`<span class="hint">${hint}</span>`}</div>

    ${cur && html`
      <div class="bigjk click" style=${{ left: G.bigX, top: G.bigY + 14 }} onClick=${preview} title="サビから試聴（スペースキー）">
        <${Jacket} track=${cur} size=${G.big - 30} />
        <div class=${`play${previewing === cur.id ? " on" : ""}`}>
          <svg viewBox="0 0 100 100">${previewing === cur.id
            ? html`<g fill="#fff"><rect x="28" y="22" width="15" height="56" rx="3" /><rect x="57" y="22" width="15" height="56" rx="3" /></g>`
            : html`<path d="M30 18 L82 50 L30 82 Z" fill="#fff" />`}</svg>
        </div>
      </div>
      <div class="info" style=${{ left: G.bigX, top: G.bigY + G.big - 4, width: G.big - 30 }}>
        <b>${cur.title}</b>${[cur.bpm && `${Math.round(cur.bpm)} BPM${cur.feel_bpm ? `（体感 ${cur.feel_bpm}）` : ""}`, cur.key, cur.camelot].filter(Boolean).join("　")}</div>
      <div class="abs" style=${{ left: G.bigX, top: G.bigY + G.big + 22 }}>
        <${Wave} peaks=${peaks} width=${G.big - 30} height=${44} duration=${(detail && detail.duration) || cur.duration || 1}
          colorAt=${detail ? sectionColor(detail) : null} progress=${previewing === cur.id ? pos : null} onSeek=${seek} />
      </div>`}

    <div class="crumbs" style=${{ left: G.bigX, top: 742 }}>${crumbs}</div>
    ${canBack && html`<button class="back" style=${{ left: G.bigX + 270, top: 756 }} onClick=${onBack}>◀ 戻る</button>`}
    <button class="next" style=${{ left: G.bigX + (canBack ? 370 : 300), top: 754 }} disabled=${!usable(cur)} onClick=${() => choose(cur)}>
      決定 <${Tri} size=${44} color=${color} stroke=${4} /></button>
  </div>`;
}

// ---------------------------------------------------------------- 画面4: 繋ぎ方とつなぎ目
// サーバの mixplan.apply_styles と同じ決め方（試聴をすぐ鳴らすため画面側でも計算する）
function withStyles(plan, styles) {
  const p = JSON.parse(JSON.stringify(plan));
  p.transitions.forEach((t, k) => {
    const st = STYLE[styles[k]] ? styles[k] : "auto";
    const a = p.items[k], b = p.items[k + 1];
    t.style = st;
    if (st === "cut") t.overlap_beats = 0;
    else if (st === "fade") {
      const room = Math.min((t.in * b.bpm) / 60, (((a.end - a.start) / 3) * a.bpm) / 60);
      t.overlap_beats = Math.floor(Math.max(1, Math.min(t.tempo_gap <= 0.06 ? 16 : 8, room)));
    } else t.overlap_beats = t.tempo_gap <= 0.06 ? 4 : 1;
  });
  return p;
}

function mixColorAt(layout) {
  return (m) => {
    const segs = layout.segments;
    let k = 0;
    for (let i = 0; i < segs.length; i++) if (m >= segs[i].mixAnchor) k = i;
    return PICK[k % PICK.length];
  };
}

function useMixPeaks(plan, layout, n = 900) {
  const [peaks, setPeaks] = useState(null);
  useEffect(() => {
    if (!plan || !layout) return;
    let alive = true;
    (async () => {
      const ids = [...new Set(plan.items.map((x) => x.track_id))];
      const waves = new Map(), durs = new Map();
      await Promise.all(ids.map(async (id) => {
        try { waves.set(id, await fetchWave(id)); durs.set(id, (await fetchDetail(id)).duration); } catch (e) { /* なし */ }
      }));
      const out = new Array(n).fill(0);
      for (let x = 0; x < n; x++) {
        const m = (x / n) * layout.total;
        let v = 0;
        for (const s of layout.segments) {
          if (m < s.mixStart || m > s.mixEnd) continue;
          const w = waves.get(s.track_id), d = durs.get(s.track_id);
          if (!w || !d) continue;
          const pos = s.toPos(m) * s.rate;   // 元の曲の秒数
          v = Math.max(v, w[Math.min(w.length - 1, Math.floor((pos / d) * w.length))] * s.gainAt(m));
        }
        out[x] = v;
      }
      alive && setPeaks(out);
    })();
    return () => { alive = false; };
  }, [plan, layout]);
  return peaks;
}

// 1曲ぶんの帯（区間の色・名前・流す範囲・つなぎ位置）
function SongStrip({ track, item, auto, width, mark, markColor, markLabel, side }) {
  const detail = useDetail(track && track.id, auto);
  const peaks = useWave(track && track.id);
  const dur = (detail && detail.duration) || 1;
  const x = (t) => (t / dur) * width;
  return html`<div class="strip" style=${{ width }}>
    <div class="strip-head"><span class="dot" style=${{ background: markColor }}></span><b>${track ? track.title : ""}</b>
      <span>${item ? `${fmt(item.start)} 〜 ${fmt(item.end)} を流す` : ""}</span></div>
    <div class="bands">
      ${detail && detail.sections.map((s, i) => html`<div key=${i} class="band"
        style=${{ left: x(s.start), width: Math.max(1, x((s.end ?? dur)) - x(s.start)), background: ROLE_COLOR[s.role] || ROLE_COLOR.other }}>
        <span>${s.label}</span></div>`)}
      ${item && html`<div class="dimL" style=${{ width: x(item.start) }}></div><div class="dimR" style=${{ left: x(item.end) }}></div>`}
    </div>
    <div class="wv"><${Wave} peaks=${peaks} width=${width} height=${30} duration=${dur} colorAt=${detail ? sectionColor(detail) : null}
      range=${item ? [item.start, item.end] : null} /></div>
    ${mark != null && html`<div class=${`pin ${side}`} style=${{ left: x(mark) }}>
      <i style=${{ background: markColor }}></i><span style=${{ color: markColor }}>${markLabel} ${fmt(mark)}</span></div>`}
  </div>`;
}

// キーの相性の言葉（合わせた後のキーどうしで）
function keyWord(t, mark = false) {
  const d = t.matched ? t.matched.key_distance_after : (t.explain && t.explain.key ? t.explain.key.distance : null);
  const w = d === 0 ? "同じキー" : d === 1 ? "隣どうし" : d === 2 ? "2つ隣" : "遠い";
  return mark ? `${d <= 1 ? "◎" : d === 2 ? "○" : "△"} ${w}` : w;
}

function Explain({ tracksById, plan, k, auto, styles, onUseAlt, onPreview, previewing, onReset }) {
  const t = plan.transitions[k];
  const a = plan.items[k], b = plan.items[k + 1];
  const ta = tracksById.get(a.track_id), tb = tracksById.get(b.track_id);
  const ex = t.explain || {};
  const WD = 760;
  const da = useDetail(a.track_id, auto), db = useDetail(b.track_id, auto);
  const xa = da ? (t.out / da.duration) * WD : 0, xb = db ? (t.in / db.duration) * WD : 0;
  const tempo = ex.tempo || {}, key = ex.key || {};
  const tempoMark = tempo.gap <= 0.03 ? "◎" : tempo.gap <= 0.06 ? "○" : "△";
  const keyMark = key.distance === 0 ? "◎ 同じキー" : key.distance === 1 ? "◎ 隣どうし" : key.distance === 2 ? "○ 2つ隣" : "△ 遠い";
  const st = STYLE[styles[k] || "auto"];
  const h = t.human;
  // 「サビ終わり→サビ頭」を左右に分ける（シートのメモなど「→」が無いときは区間名か「指定の位置」）
  const parts = t.kind.includes("→") ? t.kind.split("→")
    : [ex.out_section ? `${ex.out_section.label}終わり` : "指定の位置", ex.in_section ? `${ex.in_section.label}頭` : "指定の位置"];
  const nAlt = (h && h.nearest ? 2 : 4) - (t.explored ? 1 : 0);
  return html`<div class="explain">
    <div class="ex-head">
      <span class="badge" style=${{ background: auto ? "#ffe600" : "#7be0a4" }}>${auto ? "自動検知" : "シートの手入力を使用"}</span>
      ${t.explored && html`<span class="trytag big" title="学習のため、点数が1位に近い候補を試しています">お試し</span>`}
      <span class="ex-title">つなぎ目 ${k + 1}：<b style=${{ color: PICK[k % PICK.length] }}>${a.title}</b> の <b>${parts[0]}</b>（${fmt(t.out)}）
        → <b style=${{ color: PICK[(k + 1) % PICK.length] }}>${b.title}</b> の <b>${parts[1]}</b>（${fmt(t.in)}）${t.manual ? ((t.reasons || []).includes("ブリッジとして登録") ? "　※登録した橋の位置" : "　※シートのメモ／選び直した位置") : ""}</span>
    </div>
    <div class="ex-body">
      <div class="ex-left">
        <${SongStrip} track=${ta} item=${a} auto=${auto} width=${WD} mark=${t.out} markColor=${PICK[k % PICK.length]} markLabel="ここで出る" side="down" />
        <svg class="link" width=${WD} height="46" viewBox=${`0 0 ${WD} 46`}>
          <defs><linearGradient id=${`lg${k}`} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" stop-color=${PICK[k % PICK.length]} /><stop offset="1" stop-color=${PICK[(k + 1) % PICK.length]} /></linearGradient></defs>
          <path d=${`M ${xa} 0 C ${xa} 28, ${xb} 18, ${xb} 46`} fill="none" stroke=${`url(#lg${k})`} stroke-width="4" stroke-dasharray=${t.manual ? "6 5" : null} />
          <text x=${(xa + xb) / 2 + 8} y="28" fill=${st.color} font-size="13" font-weight="700">${st.label}</text>
        </svg>
        <${SongStrip} track=${tb} item=${b} auto=${auto} width=${WD} mark=${t.in} markColor=${PICK[(k + 1) % PICK.length]} markLabel="ここから入る" side="up" />
      </div>
      <div class="ex-right">
        <div class="why"><span>テンポ</span><b>${a.bpm.toFixed(1)} → ${(b.orig_bpm ?? b.bpm).toFixed(1)} BPM</b>
          <em>${b.rate !== 1 ? html`<span class="ok">合わせて ${b.bpm.toFixed(1)}（×${b.rate.toFixed(3)}、音程そのまま）</span>`
            : (b.match_note || []).some((x) => x.startsWith("テンポ")) ? "△ 差が大きいので合わせない"
            : `${tempoMark} 差 ${(tempo.gap * 100).toFixed(1)}%`}</em></div>
        <div class="why"><span>キー</span><b>${a.camelot} → ${b.orig_camelot ?? b.camelot}</b>
          <em>${b.semitones ? html`<span class="ok">${b.semitones > 0 ? "+" : ""}${b.semitones}半音 移調して ${b.camelot}（${keyWord(t)}）</span>`
            : keyWord(t, true)}</em></div>
        ${ex.energy && ex.energy.out != null && html`<div class="why"><span>音の勢い</span>
          <b>${pct(ex.energy.out)} → ${pct(ex.energy.in)}</b><em>${ex.energy.fit >= 0.8 ? "◎" : ex.energy.fit >= 0.5 ? "○" : "△"} つながり ${pct(ex.energy.fit)}</em></div>`}
        ${auto && html`<div class="why"><span>区切りの確かさ</span><b>出 ${pct(ex.confidence && ex.confidence.out)} / 入 ${pct(ex.confidence && ex.confidence.in)}</b>
          </div>`}
        ${h && html`<div class="why human"><span>人のメモ</span><b>${fmt(h.out)} → ${fmt(h.in)}</b>
          <em>${h.nearest ? `自動の候補で一番近いもの: 差 ${Math.abs(h.nearest.diff_out).toFixed(1)}秒 / ${Math.abs(h.nearest.diff_in).toFixed(1)}秒` : ""}</em></div>`}
        ${t.explored && t.rival && html`<div class="why"><span>本来の1位</span><b>${fmt(t.rival.out)} → ${fmt(t.rival.in)}</b>
          <em>${t.rival.kind}<button class="reset" onClick=${() => onUseAlt(k, { out: t.rival.out, in: t.rival.in, kind: t.rival.kind })}>1位に戻す</button></em></div>`}
        <button class="listen-btn" onClick=${() => onPreview(k)}>${previewing ? "■ 止める" : "▶ このつなぎを試聴"}</button>
        <div class="alts-h">ほかの候補（押すと切り替え）${t.manual && onReset && html`<button class="reset" onClick=${onReset}>自動の1位に戻す</button>`}</div>
        ${(t.alternatives || []).slice(0, nAlt).map((c, i) => html`<button key=${i} class="alt" onClick=${() => onUseAlt(k, c)}>
          <span>${c.kind}</span><b>${fmt(c.out)} → ${fmt(c.in)}</b><em>${c.score.toFixed(2)}</em></button>`)}
        ${h && h.nearest && html`<button class="alt human" onClick=${() => onUseAlt(k, { out: h.nearest.out, in: h.nearest.in, kind: h.nearest.kind })}>
          <span>人のメモに近い候補</span><b>${fmt(h.nearest.out)} → ${fmt(h.nearest.in)}</b><em></em></button>`}
      </div>
    </div>
  </div>`;
}

function ConnectScreen({ fromSet, tracks, selected, styles, setStyles, minSec, setMinSec, auto, setAuto, match, setMatch, explore, setExplore,
                         onBack, onStart, onError }) {
  const menu = useMenu();
  const byId = useMemo(() => new Map(tracks.map((t) => [t.id, t])), [tracks]);
  const [base, setBase] = useState(null);
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(null);       // 繋ぎ方のポップアップ
  const [sel, setSel] = useState(0);            // 解説を出しているつなぎ目
  const [links, setLinks] = useState({});       // 候補の選び直し
  const [hover, setHover] = useState(null);
  const previewer = useRef(null);
  const hoverTimer = useRef(null);
  const autoPick = useRef({});                  // 選び直す前の、自動で選ばれたつなぎ目（評価の材料）

  useEffect(() => { setLinks({}); autoPick.current = {}; }, [selected.join(","), auto]);
  useEffect(() => {
    if (!base) return;
    base.transitions.forEach((t, k) => { if (!links[k]) autoPick.current[k] = { features: t.features, kind: t.kind }; });
  }, [base]);
  // 画面で候補を選び直した = 「自動の1位より、こっちが良い」という評価として送る
  const picksForFeedback = () => Object.keys(links).map((k) => {
    const a = autoPick.current[k], t = plan && plan.transitions[k];
    return a && t && a.features && t.features ? { k: +k, chosen: a.features, kind: a.kind, better: t.features, better_kind: t.kind } : null;
  }).filter(Boolean);
  useEffect(() => {
    let alive = true;
    setBusy(true);
    const tm = setTimeout(() => {
      post("/api/plan", { songs: selected, min_sec: minSec, chorus_grace: 15, styles, use_sheet: !auto, links,
                          match_bpm: match.bpm, match_key: match.key, explore })
        .then((p) => { alive && setBase(p); })
        .catch((e) => alive && onError(e.message))
        .finally(() => alive && setBusy(false));
    }, 200);
    return () => { alive = false; clearTimeout(tm); };
  }, [selected.join(","), minSec, auto, JSON.stringify(links), match.bpm, match.key, explore]);
  // 音声は先に読み込んでおく（テンポ・キーを合わせた音声はサーバが作るので少し待つ）
  useEffect(() => {
    if (!base) return;
    audioContext();
    base.items.forEach((it) => loadBuffer(it.audio_url, it.audio_url).catch(() => {}));
  }, [base && base.items.map((it) => it.audio_url).join(",")]);

  const plan = useMemo(() => (base ? withStyles(base, styles) : null), [base, styles.join(",")]);
  const layout = useMemo(() => (plan ? new MixPlayer(plan).layout : null), [plan]);

  const stopPreview = () => {
    clearTimeout(hoverTimer.current);
    if (previewer.current) previewer.current.stop();
    previewer.current = null;
    setHover(null);
  };
  useEffect(() => stopPreview, []);
  const playPreview = async (k, st) => {
    if (!base) return;
    if (previewer.current) previewer.current.stop();
    const s2 = [...styles];
    if (st) s2[k] = st;
    const pl = new MixPlayer(withStyles(base, s2));
    previewer.current = pl;
    setHover({ k, style: s2[k] || "auto", loading: true });
    try {
      await audioContext().resume();
      await pl.load();
      if (previewer.current !== pl) return;
      setHover({ k, style: s2[k] || "auto" });
      pl.onend = () => previewer.current === pl && setHover(null);
      await pl.preview(k, 8, 10);
    } catch (e) { onError(e.message); }
  };
  const tryStyle = (k, st) => {
    clearTimeout(hoverTimer.current);
    hoverTimer.current = setTimeout(() => playPreview(k, st), 280);
  };
  const choose = (k, st) => {
    const s2 = [...styles];
    s2[k] = st;
    setStyles(s2);
    setOpen(null);
    stopPreview();
  };

  // お試しで選ばれた候補も「選んだ位置」として固定して送る（評価で重みが変わっても、聞いたものと同じ mp3 にする）
  const frozen = { ...links };
  if (plan) plan.transitions.forEach((t, k) => { if (t.explored && !frozen[k]) frozen[k] = { out: t.out, in: t.in, kind: t.kind }; });
  const req = { songs: selected, min_sec: minSec, chorus_grace: 15, styles, use_sheet: !auto, links: frozen,
                match_bpm: match.bpm, match_key: match.key };
  const ex = plan && plan.explore;
  const [saveMp3, saving] = useMp3Download(plan ? req : null, onError);
  const nLinks = Object.keys(links).length;
  menu.current = [
    { head: "このミックス" },
    { label: saving ? "書き出し中…" : "⬇ MP3で保存", sub: "聞かずに書き出す", onClick: saveMp3, disabled: !plan || busy || saving },
    { label: "候補を自動の1位に戻す", onClick: () => setLinks({}), disabled: nLinks === 0, sub: nLinks ? `${nLinks}件 選び直し中` : "" },
    { head: "曲の構成" },
    { label: `${auto ? "● " : "○ "}自動検知`, onClick: () => setAuto(true) },
    { label: `${!auto ? "● " : "○ "}シートの手入力`, onClick: () => setAuto(false) },
    { head: "学習" },
    { label: `お試しモード：${explore ? "ON" : "OFF"}`, onClick: () => setExplore(!explore),
      sub: ex && ex.on ? `いま ${Math.round(ex.rate * 100)}% の確率` : "時々2位でつなぐ" },
    { info: "ON のとき、点数が1位に近い2位・3位の候補で時々つなぎます。評価すると「1位と2位のどちらが良いか」を学べます。評価が集まるほど試す回数は減ります。" },
    { info: plan && plan.model ? `点数の重み：${plan.model.source === "learned"
      ? `評価から学習（${plan.model.n_feedback}回分）` : plan.model.source === "bundled"
      ? `同梱の学習済み${plan.model.n_feedback ? `（あなたの評価 ${plan.model.n_feedback}回分）` : ""}`
      : `手で決めた値${plan.model.n_feedback ? `（評価 ${plan.model.n_feedback}回分）` : ""}`}` : "" },
    { sep: true },
    { label: fromSet ? "◀ セットに戻る" : "◀ 3曲目を選び直す", onClick: onBack },
  ];

  // 3曲は大きく。セット（4曲以上）は横一列に収まるように小さくする
  const n = selected.length, compact = n > 3;
  const S = compact ? Math.max(56, Math.floor(1180 / (n + (n - 1) * 0.6))) : 166;
  const gap = compact ? Math.floor(S * 0.6) : 230, x0 = (W - (n * S + (n - 1) * gap)) / 2;
  const triSize = compact ? Math.min(60, Math.floor(gap * 0.8)) : 84;
  const xOf = (i) => x0 + i * (S + gap);
  const Y = 88;

  return html`<div class="screen" onClick=${() => { setOpen(null); }}>
    <div class="h1" style=${{ left: 55, top: 22, fontSize: 38 }}>繋ぎ方を選んでね</div>
    <div class="modes" onClick=${(e) => e.stopPropagation()}>
      <button class=${auto ? "on" : ""} onClick=${() => setAuto(true)}>自動検知</button>
      <button class=${!auto ? "on" : ""} onClick=${() => setAuto(false)}>シートの手入力</button>
    </div>

    ${selected.map((id, i) => {
      const t = byId.get(id);
      const it = plan && plan.items[i];
      return html`<div key=${id} class=${`cj${compact ? " small" : ""}`} style=${{ left: xOf(i), top: Y, width: S }}>
        <${Jacket} track=${t} size=${S} style=${{ boxShadow: `0 0 0 ${compact ? 3 : 4}px ${PICK[i % PICK.length]}` }} />
        <div class="t">${t ? t.title : id}</div>
        <div class="r">${it ? `${fmt(it.start)} → ${fmt(it.end)}（${Math.round(it.end - it.start)}秒）` : busy ? "計算中…" : ""}</div>
        ${it && html`<div class="r fx">${Math.round(it.bpm)} BPM${it.rate !== 1 ? html` <b>×${it.rate.toFixed(3)}</b>` : ""}
          ・${it.camelot}${it.semitones ? html` <b>(${it.semitones > 0 ? "+" : ""}${it.semitones})</b>` : ""}</div>`}
      </div>`;
    })}
    ${selected.slice(1).map((_, k) => {
      const st = styles[k] || "auto";
      const cx = xOf(k) + S + gap / 2;
      const aw = compact ? gap + 24 : 180;
      return html`<div key=${k} class=${`arrow${sel === k ? " sel" : ""}${compact ? " small" : ""}`} style=${{ left: cx - aw / 2, width: aw, top: Y + (compact ? Math.max(0, S / 2 - triSize / 2 - 6) : 20) }}>
        <button title="繋ぎ方を選ぶ" onClick=${(e) => { e.stopPropagation(); setSel(k); setOpen(open === k ? null : k); }}>
          <${Tri} size=${triSize} color=${STYLE[st].color} /></button>
        <div class="lab" style=${{ color: STYLE[st].color }}>${STYLE[st].label}${plan && plan.transitions[k] && plan.transitions[k].explored
          ? html`<span class="trytag">お試し</span>` : ""}</div>
        <button class="seebtn" onClick=${(e) => { e.stopPropagation(); setSel(k); }}>${sel === k ? (compact ? "▼" : "▼ 解説中") : compact ? "見る" : "つなぎ目を見る"}</button>
      </div>`;
    })}

    ${open != null && (() => {
      const st = styles[open] || "auto";
      const cx = xOf(open) + S + gap / 2;
      const hv = hover && hover.k === open ? hover : null;
      return html`<div class="pop" style=${{ left: Math.max(20, Math.min(W - 355, cx - 168)), top: Y + (compact ? S + 70 : 160), borderColor: STYLE[st].color }}
        onClick=${(e) => e.stopPropagation()} onMouseLeave=${stopPreview}>
        <h3>繋ぎ方を選択してね</h3>
        ${STYLE_ORDER.map((s) => html`<button key=${s} class=${`opt${s === st ? " on" : ""}`}
            onMouseEnter=${() => tryStyle(open, s)} onClick=${() => choose(open, s)}>
            <span class="dot" style=${{ background: STYLE[s].color }}></span>・${STYLE[s].label}</button>`)}
        <div class="desc">${hv ? STYLE[hv.style].desc : "カーソルを合わせると、そのつなぎ方で試聴できます"}</div>
        <div class="listen">${hv ? (hv.loading ? "♪ 読み込み中…" : `♪ 試聴中（${STYLE[hv.style].label}）`) : ""}</div>
      </div>`;
    })()}

    ${plan && html`<div class="abs" style=${{ left: 40, top: 360 }} onClick=${(e) => e.stopPropagation()}>
      <${Explain} tracksById=${byId} plan=${plan} k=${sel} auto=${auto} styles=${styles}
        previewing=${hover && hover.k === sel && open == null}
        onPreview=${(k) => (hover && hover.k === k ? stopPreview() : playPreview(k))}
        onUseAlt=${(k, c) => setLinks({ ...links, [k]: { out: c.out, in: c.in, kind: c.kind } })}
        onReset=${links[sel] ? () => { const l = { ...links }; delete l[sel]; setLinks(l); } : null} />
    </div>`}

    <div class="ctl" style=${{ top: 776, left: 250 }} onClick=${(e) => e.stopPropagation()}>
      <span>1曲を最低 <b>${minSec}</b> 秒流す <input type="range" min="45" max="180" step="5" value=${minSec}
        onInput=${(e) => setMinSec(+e.target.value)} /></span>
      <label><input type="checkbox" checked=${match.bpm} onChange=${(e) => setMatch({ ...match, bpm: e.target.checked })} />BPMを合わせる</label>
      <label><input type="checkbox" checked=${match.key} onChange=${(e) => setMatch({ ...match, key: e.target.checked })} />キーを合わせる</label>
      <span>全体 <b>${layout ? fmt(layout.total) : "-:--"}</b></span>
    </div>
    ${plan && (plan.warnings || []).length > 0 && html`<div class="planwarn" title=${plan.warnings.join("\n")}>
      ⚠ ${plan.warnings[0]}${plan.warnings.length > 1 ? `（ほか ${plan.warnings.length - 1} 件）` : ""}</div>`}
    <button class="back" style=${{ left: 40, top: 772 }} onClick=${onBack}>${fromSet ? "◀ セットに戻る" : "◀ 曲を選び直す"}</button>
    <button class="next" style=${{ left: 1060, top: 760 }} disabled=${!plan || busy}
      onClick=${(e) => { e.stopPropagation(); stopPreview(); onStart(plan, { picks: picksForFeedback(), auto, songs: selected, req }); }}>スタート <${Tri} size=${48} color="#ff3df2" stroke=${4} /></button>
  </div>`;
}

// ---------------------------------------------------------------- 画面5: 再生中
function RingViz({ player, color }) {
  const ref = useRef();
  const data = useRef(null);
  useRaf(() => {
    const c = ref.current;
    if (!c) return;
    const S = 760, dpr = 2;
    if (c.width !== S * dpr) { c.width = S * dpr; c.height = S * dpr; }
    const g = c.getContext("2d");
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, S, S);
    const an = player.analyser;
    if (!data.current || data.current.length !== an.frequencyBinCount) data.current = new Uint8Array(an.frequencyBinCount);
    an.getByteFrequencyData(data.current);
    const N = 120, R0 = 304, L = 34;
    g.lineCap = "round";
    g.strokeStyle = color;
    g.lineWidth = 3.2;
    for (let i = 0; i < N; i++) {
      const j = i < N / 2 ? i : N - 1 - i;
      const bin = Math.floor(2 + (j / (N / 2)) ** 1.7 * 300);
      const v = data.current[bin] / 255;
      const len = 3 + v * v * L;
      const a = (i / N) * Math.PI * 2 - Math.PI / 2;
      g.globalAlpha = 0.35 + v * 0.65;
      g.beginPath();
      g.moveTo(S / 2 + Math.cos(a) * R0, S / 2 + Math.sin(a) * R0);
      g.lineTo(S / 2 + Math.cos(a) * (R0 + len), S / 2 + Math.sin(a) * (R0 + len));
      g.stroke();
    }
  }, true);
  return html`<canvas ref=${ref} class="ringviz"></canvas>`;
}

// ---------------------------------------------------------------- できたミックスを mp3 で保存
// 画面で聞いたのと同じ指定（曲・つなぎ位置・繋ぎ方・BPM/キー合わせ）をサーバに送り、書き出した mp3 を受け取る
function useMp3Download(req, onError) {
  const [busy, setBusy] = useState(false);
  const save = async () => {
    if (!req || busy) return;
    setBusy(true);
    try {
      const r = await fetch("/api/render", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(req) });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `${r.status}`);
      const cd = r.headers.get("Content-Disposition") || "";
      const m = cd.match(/filename\*=UTF-8''([^;]+)/i) || cd.match(/filename="?([^";]+)"?/i);
      const name = m ? decodeURIComponent(m[1]) : "AutoDJ_mix.mp3";
      const url = URL.createObjectURL(await r.blob());
      const a = document.createElement("a");
      a.href = url; a.download = name; document.body.appendChild(a); a.click();
      setTimeout(() => a.remove(), 1000);
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (e) { onError && onError(`mp3 を書き出せませんでした: ${e.message}`); }
    setBusy(false);
  };
  return [save, busy];
}

// ---------------------------------------------------------------- 「微妙」の理由（backend/linkmodel.py の REASONS と同じキー）
// 拍・区切りのずれ・つなぎ方は「位置の選び方」の評価には使わず、解析を見直す手がかりにする
const REASONS = [
  ["beat", "拍がずれた"], ["section", "区切りがずれてる"], ["out", "出るところが変"], ["in", "入るところが変"],
  ["key", "キーが合わない"], ["tempo", "テンポの差"], ["energy", "勢いがちぐはぐ"], ["pair", "曲どうしが合わない"],
  ["style", "つなぎ方が変"],
];
function ReasonChips({ value = [], onChange, small, songs, onFix }) {
  const toggle = (k) => onChange(value.includes(k) ? value.filter((x) => x !== k) : [...value, k]);
  // 「拍がずれた」「区切りがずれてる」なら、その曲を直す画面へ（直したものは正解として学習に使う）
  const focus = value.includes("beat") ? "beat" : value.includes("section") ? "section" : null;
  return html`<div class=${`reasons${small ? " small" : ""}`}>
    ${REASONS.map(([k, label]) => html`<button key=${k} class=${`rsn${value.includes(k) ? " on" : ""}`} onClick=${() => toggle(k)}>${label}</button>`)}
    ${focus && onFix && songs && html`<span class="fixbar"><span>${focus === "beat" ? "拍" : "区切り"}を直す →</span>
      ${songs.filter((x) => x && x.track_id != null).map((x) => html`<button key=${x.track_id} class="rsn fix"
        title="聞きながら直して保存すると、正解として学習に使います" onClick=${() => onFix(x.track_id, focus)}>${x.title}</button>`)}</span>`}
  </div>`;
}
const linkInfo = (t) => ({ out: t.out, in: t.in, style: t.style || "auto" });

// ---------------------------------------------------------------- 再生後の評価（つなぎ目ごと）
// 「良い／微妙」と、微妙なら「こっちの方が良さそう」を選んでもらい、/api/feedback へ送る。
// サーバはそれを貯めて、つなぎ目の点数の重みを学び直す（backend/linkmodel.py）。
function RatePanel({ plan, player, meta, done = {}, onClose, onSave, saving, onFix }) {
  const isDone = (k) => done[k] === "good" || done[k] === "bad";
  const [r, setR] = useState({});        // k → { rating, better }
  const [sent, setSent] = useState(null);
  const [busy, setBusy] = useState(false);
  const layout = player.layout;
  const set = (k, v) => setR({ ...r, [k]: { ...(r[k] || {}), ...v } });
  const listen = (k) => player.play(Math.max(0, layout.transitionsMix[k] - 8));
  const n = Object.values(r).filter((x) => x.rating).length + (meta.picks || []).length;
  const submit = async () => {
    setBusy(true);
    const links = plan.transitions.map((t, k) => {
      const x = r[k] || {};
      if (!x.rating || isDone(k)) return null;
      const alts = (t.alternatives || []).filter((c) => c.features);
      const b = x.better != null ? alts[x.better] : null;
      return { k, rating: x.rating, chosen: t.features, kind: t.kind, others: alts.slice(0, 4).map((c) => c.features),
               rival: t.explored && t.rival ? t.rival.features : null, reasons: x.rating === "bad" ? x.reasons || [] : [],
               ...linkInfo(t), better: b ? b.features : null, better_kind: b ? b.kind : null };
    }).filter(Boolean).concat(meta.picks || []);
    try {
      const res = await post("/api/feedback", { songs: meta.songs, auto: meta.auto, links });
      setSent(res);
    } catch (e) { setSent({ error: e.message }); }
    setBusy(false);
  };
  return html`<div class="rate" onClick=${(e) => e.stopPropagation()}>
    <h3>つなぎ目はどうだった？</h3>
    <div class="rate-sub">評価すると、次から点数のつけ方（重み）が少しずつ学習されます</div>
    ${plan.transitions.map((t, k) => {
      const x = r[k] || {};
      const alts = (t.alternatives || []).filter((c) => c.features).slice(0, 3);
      return html`<div key=${k} class="rate-row">
        <div class="rate-t"><b style=${{ color: PICK[k % PICK.length] }}>${plan.items[k].title}</b> → <b style=${{ color: PICK[(k + 1) % PICK.length] }}>${plan.items[k + 1].title}</b>
          <span>${t.kind}（${fmt(t.out)} → ${fmt(t.in)}）</span>
          ${t.explored && html`<span class="trytag" title="本来の1位と比べて学習します">お試し</span>`}</div>
        ${isDone(k) ? html`<div class="rate-b"><span class="rate-done">${done[k] === "good" ? "👍 良い" : "👎 微妙"}（再生中に評価済み）</span></div>` : html`<div class="rate-b">
          <button class="mini" onClick=${() => listen(k)}>▶ もう一度聞く</button>
          <button class=${`rb good${x.rating === "good" ? " on" : ""}`} onClick=${() => set(k, { rating: "good", better: null })}>良い</button>
          <button class=${`rb bad${x.rating === "bad" ? " on" : ""}`} onClick=${() => set(k, { rating: "bad" })}>微妙</button>
        </div>`}
        ${!isDone(k) && x.rating === "bad" && html`<div class="rate-why"><span>どこが微妙？（いくつでも・任意）</span>
          <${ReasonChips} value=${x.reasons || []} onChange=${(v) => set(k, { reasons: v })}
            songs=${[plan.items[k], plan.items[k + 1]]} onFix=${onFix} /></div>`}
        ${!isDone(k) && x.rating === "bad" && alts.length > 0 && html`<div class="rate-alt"><span>こっちの方が良さそう？（任意）</span>
          ${alts.map((c, i) => html`<button key=${i} class=${`alt${x.better === i ? " on" : ""}`}
            onClick=${() => set(k, { better: x.better === i ? null : i })}><span>${c.kind}</span><b>${fmt(c.out)} → ${fmt(c.in)}</b><em></em></button>`)}
        </div>`}
      </div>`;
    })}
    ${(meta.picks || []).length > 0 && html`<div class="rate-sub">画面で選び直した候補 ${meta.picks.length} 件も「こっちが良い」として送ります</div>`}
    <div class="rate-foot">
      ${sent ? (sent.error ? html`<span class="ng">送れませんでした: ${sent.error}</span>`
        : html`<span class="ok">ありがとう！ ${sent.model.source === "learned"
            ? `評価 ${sent.model.n_feedback}回分から重みを学び直しました` : `評価 ${sent.model.n_feedback}回分（もう少し集まると学習します）`}</span>`)
        : html`<button class="send" disabled=${busy || n === 0} onClick=${submit}>${busy ? "送信中…" : "評価を送る"}</button>`}
      ${onSave && html`<button class="mini" disabled=${saving} onClick=${onSave}>${saving ? "書き出し中…" : "⬇ MP3で保存"}</button>`}
      <button class="mini" onClick=${onClose}>${sent ? "閉じる" : "あとで"}</button>
    </div>
  </div>`;
}

// ---------------------------------------------------------------- DJ パネル（EQ・フィルター・ループ）
const LOOP_SIZES = [1, 2, 4, 8, 16, 32];
const EQ_BANDS = [["low", "LOW", "Z"], ["mid", "MID", "X"], ["high", "HIGH", "C"]];
function useDjControls(player) {
  const [eq, setEq] = useState(eqGet);
  const [echo, setEchoS] = useState(echoGet);
  const beatNow = () => player.beatAt(player.now()).beat;
  const setEcho = (c) => setEchoS(echoSet({ ...c, beat: beatNow() }));
  // 曲が変わったら（BPM が変わったら）エコーの間隔も合わせる
  const beatSec = player.beatAt(player.now()).beat;
  useEffect(() => { if (Math.abs(echoGet().beat - beatSec) > 1e-3) setEchoS(echoSet({ beat: beatSec })); }, [beatSec]);
  useEffect(() => () => { echoSet({ on: false }); }, []);
  const loop = player.loop;
  const set = (c) => setEq(eqSet(c));
  const toggleKill = (b) => set({ kill: { [b]: !eq.kill[b] } });
  const loopTo = (n) => { if (loop && loop.beats === n) player.exitLoop(); else player.setLoop(n); };
  const loopScale = (f) => { if (loop) { const n = loop.beats * f; if (n >= 0.25 && n <= 64) player.setLoop(n); } };
  // キー: Z X C = 低・中・高を消す / 1〜6 = ループ（1・2・4・8・16・32拍）/ 0 = ループ解除 / [ ] = ループを半分・倍 / R = EQ を戻す
  useEffect(() => {
    const key = (e) => {
      if (e.target && (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA")) return;
      const k = e.key.toLowerCase();
      const band = EQ_BANDS.find((x) => x[2].toLowerCase() === k);
      if (band) toggleKill(band[0]);
      else if (k >= "1" && k <= "6") loopTo(LOOP_SIZES[+k - 1]);
      else if (k === "0") player.exitLoop();
      else if (k === "[") loopScale(0.5);
      else if (k === "]") loopScale(2);
      else if (k === "r") setEq(eqReset());
      else if (k === "e") setEcho({ on: !echo.on });
      else return;
      e.preventDefault();
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  });
  return { eq, set, toggleKill, loop, loopTo, loopScale, echo, setEcho, reset: () => setEq(eqReset()) };
}

// いまの曲の区間の頭（キュー）: 元の曲の秒 → ミックスの時刻。この曲が鳴っている範囲だけ飛べる
function cuePoints(player, index, detail) {
  if (!detail || !detail.sections) return [];
  const seg = player.layout.segments[index];
  const it = player.plan.items[index];
  if (!seg || it.track_id !== detail.id) return [];
  const zero = seg.toPos(0);                      // ミックス 0 秒のときの、加工した音声の秒
  return detail.sections.map((sc) => {
    const mix = sc.start / (seg.rate || 1) - zero;
    return { label: sc.label, role: sc.role, mix, ok: mix >= seg.mixStart - 0.01 && mix < seg.mixEnd - 2 };
  });
}

async function saveRecording(onError) {
  const r = await recStop();
  if (!r || !r.blob.size) return;
  const a = document.createElement("a");
  const d = new Date(), z = (n) => String(n).padStart(2, "0");
  a.href = URL.createObjectURL(r.blob);
  a.download = `AutoDJ-live-${d.getFullYear()}${z(d.getMonth() + 1)}${z(d.getDate())}-${z(d.getHours())}${z(d.getMinutes())}.${r.ext}`;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 60000);
}

function RecButton({ onError }) {
  const st = recState();
  const toggle = async () => {
    if (st.on) await saveRecording(onError);
    else { try { recStart(); } catch (e) { onError && onError(e.message); } }
  };
  useEffect(() => () => { if (recState().on) saveRecording(onError); }, []);   // 画面を出るときは保存する
  return html`<button class=${`djp-rec${st.on ? " on" : ""}`} onClick=${toggle}
    title="聞こえている音（EQ・エコー・ループ込み）を録る。もう一度押すと保存">${st.on ? `■ ${fmt(st.sec)}` : "● REC"}</button>`;
}

function DjPanel({ dj, playing, cues, onCue, now, onError }) {
  const { eq, set, toggleKill, loop, loopTo, loopScale, reset, echo, setEcho } = dj;
  cues = cues.filter((c) => c.ok);                // ミックスで鳴らす範囲の区間だけ
  const curCue = cues.reduce((k, c, i) => (c.mix <= now + 0.05 ? i : k), -1);
  const changed = eq.low || eq.mid || eq.high || eq.filter || Object.values(eq.kill).some(Boolean);
  const fl = eq.filter;
  return html`<div class="djp" onClick=${(e) => e.stopPropagation()}
      title="キー: 1〜6 ループ / 0 抜ける / [ ] 半分・倍 / Z X C 低・中・高を消す / E エコー / R 戻す">
    <div class="djp-row">
      ${EQ_BANDS.map(([b, label, key]) => html`<div key=${b} class=${`djp-band${eq.kill[b] ? " killed" : ""}`}>
        <span class="djp-l">${label}</span>
        <input type="range" class="djp-v" min=${EQ_MIN} max=${EQ_MAX} step="0.5" value=${eq[b]}
          onInput=${(e) => set({ [b]: +e.target.value })} onDblClick=${() => set({ [b]: 0 })} title="ダブルクリックで 0 dB" />
        <span class="djp-db">${eq.kill[b] ? "KILL" : `${eq[b] > 0 ? "+" : ""}${eq[b].toFixed(eq[b] % 1 ? 1 : 0)}`}</span>
        <button class=${`djp-kill${eq.kill[b] ? " on" : ""}`} onClick=${() => toggleKill(b)} title=${`${label} を消す（${key}）`}>${key}</button>
      </div>`)}
      <div class="djp-fx">
        <span class="djp-l">FILTER <em>${Math.abs(fl) < 0.03 ? "" : fl < 0 ? "LPF" : "HPF"}</em></span>
        <input type="range" class="djp-h" min="-1" max="1" step="0.01" value=${fl}
          onInput=${(e) => { const v = +e.target.value; set({ filter: Math.abs(v) < 0.04 ? 0 : v }); }}
          onDblClick=${() => set({ filter: 0 })} title="左: 高い音を消す / 右: 低い音を消す（ダブルクリックで戻す）" />
        <div class="djp-fl"><span>こもる</span><span>うすく</span></div>
        <div class="djp-fxb"><button class="mini" disabled=${!changed} onClick=${reset} title="EQ とフィルターを戻す（R）">リセット</button>
          <${RecButton} onError=${onError} /></div>
      </div>
    </div>
    <div class="djp-loop">
      <span class="djp-l">LOOP</span>
      ${LOOP_SIZES.map((n, i) => html`<button key=${n} disabled=${!playing} class=${`djp-lb${loop && loop.beats === n ? " on" : ""}`}
        onClick=${() => loopTo(n)} title=${`${n}拍ループ（${i + 1}キー）`}>${n}</button>`)}
      <button class="djp-lb sm" disabled=${!loop} onClick=${() => loopScale(0.5)} title="半分（[）">½</button>
      <button class="djp-lb sm" disabled=${!loop} onClick=${() => loopScale(2)} title="倍（]）">×2</button>
    </div>
    <div class="djp-loop">
      <span class="djp-l">ECHO</span>
      <button class=${`djp-lb djp-echo${echo.on ? " on" : ""}`} onClick=${() => setEcho({ on: !echo.on })}
        title="押しているあいだ拍に合わせて音がこだまする。切ると残響だけが残る（E）">${echo.on ? "ON" : "OFF"}</button>
      ${[[0.5, "½"], [0.75, "¾"], [1, "1"]].map(([f, l]) => html`<button key=${f} class=${`djp-lb sm${echo.frac === f ? " sel" : ""}`}
        onClick=${() => setEcho({ frac: f })} title=${`${l} 拍おきに返す`}>${l}</button>`)}
      <span class="djp-hint">拍</span>
    </div>
    ${cues.length > 0 && html`<div class="djp-cue">
      <span class="djp-l">CUE</span>
      <div class="djp-cues">${cues.map((c, i) => html`<button key=${i} disabled=${!c.ok} class=${`djp-cb${i === curCue ? " on" : ""}${c.role && c.role.startsWith("chorus") ? " ch" : ""}`}
        onClick=${() => onCue(c.mix)} title=${`${c.label} の頭へ`}>${c.label}</button>`)}</div>
    </div>`}
    ${loop && html`<div class="djp-st"><b>🔁 ${loop.beats < 1 ? `1/${1 / loop.beats}` : loop.beats} 拍ループ中</b>・0 キーで抜ける</div>`}
  </div>`;
}

// ---------------------------------------------------------------- VJ 画面へ、再生の様子を送る（/vj。別の窓・別の画面で開く）
// 30 回/秒: いまの位置（曲ごとの元の秒数と音量）・次の曲・ループ・EQ・音の帯域（32 本）
const VJ_BANDS = 32;
function useVjBroadcast(player, plan) {
  const ch = useMemo(() => ("BroadcastChannel" in window ? new BroadcastChannel("autodj-vj") : null), []);
  useEffect(() => () => { if (ch) { ch.postMessage({ type: "stop" }); ch.close(); } }, []);
  const last = useRef(0), buf = useRef(null);
  useRaf(() => {
    if (!ch) return;
    const t = performance.now();
    if (t - last.current < 30) return;
    last.current = t;
    const an = player.analyser;
    if (!buf.current || buf.current.length !== an.frequencyBinCount) buf.current = new Uint8Array(an.frequencyBinCount);
    an.getByteFrequencyData(buf.current);
    const nyq = audioContext().sampleRate / 2, N = buf.current.length, bands = [];
    for (let i = 0; i < VJ_BANDS; i++) {
      const f0 = 30 * Math.pow(16000 / 30, i / VJ_BANDS), f1 = 30 * Math.pow(16000 / 30, (i + 1) / VJ_BANDS);
      const a = Math.floor((f0 / nyq) * N), b = Math.max(a + 1, Math.floor((f1 / nyq) * N));
      let m = 0;
      for (let k = a; k < b && k < N; k++) m = Math.max(m, buf.current[k]);
      bands.push(Math.round((m / 255) * 1000) / 1000);
    }
    const now = player.now(), L = player.layout;
    const layers = L.segments.filter((sg) => now >= sg.mixStart && now <= sg.mixEnd)
      .map((sg) => ({ track_id: sg.track_id, index: sg.index, pos: sg.toPos(now) * sg.rate, rate: sg.rate, gain: sg.gainAt(now) }));
    const { index } = player.locate(now);
    const nextT = L.transitionsMix[index];
    const nx = plan.items[index + 1];
    ch.postMessage({ type: "state", playing: player.playing, now, total: L.total, index, layers, bands,
      nextIn: nextT != null ? nextT - now : null, next: nx ? { track_id: nx.track_id, title: nx.title } : null,
      style: plan.transitions[index] ? plan.transitions[index].style || "auto" : null,
      loop: player.loop ? { beats: player.loop.beats } : null, eq: eqGet(), echo: echoGet().on,
      rates: plan.items.map((x) => x.rate || 1) });
  }, true);
}

function PlayScreen({ tracks, plan, player, meta, onBack, onError, onFix }) {
  const menu = useMenu();
  const [saveMp3, saving] = useMp3Download(meta && meta.req, onError);
  const byId = useMemo(() => new Map(tracks.map((t) => [t.id, t])), [tracks]);
  const [now, setNow] = useState(0);
  const [playing, setPlaying] = useState(player.playing);
  useRaf(() => { setNow(player.now()); setPlaying(player.playing); });
  const dj = useDjControls(player);
  const curDetail = useDetail(plan.items[player.locate(now).index].track_id);
  const cues = cuePoints(player, player.locate(now).index, curDetail);
  useVjBroadcast(player, plan);
  const [djOpen, setDjOpenS] = useState(() => { try { return localStorage.getItem("autodj.djpanel") !== "0"; } catch (e) { return true; } });
  const setDjOpen = (v) => { setDjOpenS(v); try { localStorage.setItem("autodj.djpanel", v ? "1" : "0"); } catch (e) { /* なし */ } };
  const layout = player.layout;
  const { index } = player.locate(now);
  const it = plan.items[index];
  const tr = plan.transitions[index];
  const nextT = layout.transitionsMix[index];
  const mixPeaks = useMixPeaks(plan, layout);
  const ended = !playing && now >= layout.total - 0.2;
  // つないだ直後にワンタップで評価（k → "sending" | "good" | "bad"）。すぐ /api/feedback へ送って学習に使う
  const [quick, setQuick] = useState({});
  const [quickN, setQuickN] = useState(null);
  const [quickId, setQuickId] = useState({});      // k → 送った評価の id（あとから理由を足す）
  const [quickWhy, setQuickWhy] = useState({});    // k → 理由
  const setWhy = async (k, reasons) => {
    setQuickWhy((w) => ({ ...w, [k]: reasons }));
    if (!quickId[k]) return;
    try { await post(`/api/feedback/${quickId[k]}/reasons`, { k, reasons }); }
    catch (e) { onError && onError(`理由を送れませんでした: ${e.message}`); }
  };
  const rateQuick = async (k, rating) => {
    const t = plan.transitions[k];
    if (quick[k] || !t || !t.features) return;
    setQuick((q) => ({ ...q, [k]: "sending" }));
    const alts = (t.alternatives || []).filter((c) => c.features);
    try {
      const res = await post("/api/feedback", {
        songs: (meta && meta.songs) || plan.items.map((x) => x.title), auto: meta ? meta.auto : true, source: "quick",
        links: [{ k, rating, chosen: t.features, kind: t.kind, others: alts.slice(0, 4).map((c) => c.features),
                  rival: t.explored && t.rival ? t.rival.features : null, ...linkInfo(t) }] });
      setQuick((q) => ({ ...q, [k]: rating }));
      setQuickId((m) => ({ ...m, [k]: res.id }));
      setQuickN(res.model && res.model.n_feedback);
    } catch (e) {
      setQuick((q) => ({ ...q, [k]: undefined }));
      onError && onError(`評価を送れませんでした: ${e.message}`);
    }
  };
  // つなぎ目の前後は、どこでつないでいるかを表示する（評価できるつなぎ目は、つないだあと少し長く出して押せるようにする）
  const nearK = layout.transitionsMix.findIndex((t, k) => now >= t - 10 && now <= t + (plan.transitions[k].features ? 15 : 5));
  const nearT = nearK >= 0 ? plan.transitions[nearK] : null;
  const [rating, setRating] = useState(false);
  const [asked, setAsked] = useState(false);
  // 最後まで聞いたら評価パネルを出す（再生中に全部のつなぎ目を評価済みなら出さない）
  const allQuick = plan.transitions.every((_, k) => quick[k] === "good" || quick[k] === "bad");
  useEffect(() => { if (ended && !asked) { if (!allQuick) setRating(true); setAsked(true); } }, [ended]);

  const toggle = () => (player.playing ? player.stop() : player.play(ended ? 0 : player.now()));
  const skip = () => { if (nextT != null) player.play(Math.max(player.now(), nextT - 10)); };
  const seekSong = (i) => player.play(Math.max(0, layout.segments[i].mixAnchor - (i ? 10 : 0)));
  menu.current = [
    { head: "このミックス" },
    { label: "★ つなぎ目を評価する", onClick: () => setRating(true) },
    { label: saving ? "書き出し中…" : "⬇ MP3で保存", onClick: saveMp3, disabled: !(meta && meta.req) || saving },
    { head: "再生" },
    { label: playing ? "❚❚ 一時停止" : "▶ 再生", sub: "スペース", onClick: toggle },
    { label: "次のつなぎ目の手前へ", sub: "→", onClick: skip, disabled: nextT == null || ended },
    { label: "この曲の頭へ", sub: "←", onClick: () => seekSong(index) },
    { head: "DJ" },
    { label: `${djOpen ? "● " : "○ "}DJ パネル（EQ・ループ）`, onClick: () => setDjOpen(!djOpen) },
    { label: "EQ・フィルターを戻す", sub: "R", onClick: dj.reset },
    { label: "📺 VJ 画面を開く", sub: "別の窓。F で全画面", onClick: () => window.open("/vj", "autodj-vj", "width=1280,height=720") },
    { sep: true },
    { label: "◀ 繋ぎ方へ戻る", sub: "Esc", onClick: onBack },
  ];
  useEffect(() => {
    const key = (e) => {
      if (e.key === " ") { toggle(); e.preventDefault(); }
      else if (e.key === "ArrowRight") skip();
      else if (e.key === "ArrowLeft") seekSong(index);
      else if ((e.key === "ArrowUp" || e.key === "ArrowDown") && nearK >= 0 && now >= layout.transitionsMix[nearK]) {
        rateQuick(nearK, e.key === "ArrowUp" ? "good" : "bad"); e.preventDefault();
      }
      else if (e.key === "Escape") onBack();
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  });

  const layers = layout.segments
    .map((s, i) => ({ i, g: now >= s.mixStart && now <= s.mixEnd ? s.gainAt(now) : 0 }))
    .filter((x) => x.g > 0.01);
  if (!layers.length) layers.push({ i: index, g: 1 });
  const color = PICK[index % PICK.length];

  return html`<div class=${`screen${djOpen ? " dj-open" : ""}`}>
    <button class="back" style=${{ left: 36, top: 20 }} onClick=${onBack}>◀ 繋ぎ方へ</button>
    <div class="queue">
      ${plan.items.map((x, i) => html`<div key=${i} class=${`q click${i === index ? " on" : ""}`} onClick=${() => seekSong(i)}
          ref=${i === index ? (el) => { if (el && el.parentNode && el.parentNode.scrollHeight > el.parentNode.clientHeight) el.scrollIntoView({ block: "nearest", behavior: "smooth" }); } : null}>
        <${Jacket} track=${byId.get(x.track_id)} size=${56} style=${{ boxShadow: i === index ? `0 0 0 3px ${PICK[i % PICK.length]}` : null }} />
        <div style=${{ minWidth: 0 }}><div class="t">${x.title}</div>
          <div class="s">${fmt(x.start)} → ${fmt(x.end)}</div>
          ${i < plan.transitions.length && html`<div class="s">↓ ${plan.transitions[i].kind}・${STYLE[plan.transitions[i].style || "auto"].label}${plan.transitions[i].explored ? "・お試し" : ""}</div>`}</div>
      </div>`)}
    </div>

    <${RingViz} player=${player} color=${color} />
    <div class=${`disc click${playing ? "" : " paused"}`} onClick=${toggle} title="クリックで一時停止／再生（スペースキー）">
      ${layers.map((l) => html`<div key=${l.i} class="layer" style=${{ opacity: layers.length > 1 ? Math.sqrt(l.g) : 1 }}>
        <${Jacket} track=${byId.get(plan.items[l.i].track_id)} size=${589} round=${true} /></div>`)}
      <div class="grooves"></div>
      <div class="hole"></div>
      <div class="pausemark"><svg width="110" height="110" viewBox="0 0 100 100"><circle cx="50" cy="50" r="48" fill="rgba(0,0,0,.55)" />
        <path d="M38 28 L76 50 L38 72 Z" fill="#fff" /></svg></div>
    </div>
    <div class="nowtitle" style=${{ fontSize: fitFont(it.title, 900, 46) }}>${ended ? "おしまい" : it.title}</div>
    <div class="nowsub">${ended ? "ディスクを押すと最初から" : `${fmt(player.locate(now).pos)} / この曲は ${fmt(it.end)} まで`}${dj.loop ? "・🔁 ループ中" : ""}</div>
    ${!ended && onFix && html`<button class="fixbtn" onClick=${() => onFix(it.track_id, "self")}
      title="サビの位置や区切りがずれていたら、聞きながら直せます。直したものは学習に使われます">🛠 この曲の構成が変？ 直す</button>`}
    ${djOpen && html`<${DjPanel} dj=${dj} playing=${playing} now=${now} cues=${cues} onCue=${(t) => player.play(t)} onError=${onError} />`}

    ${nearT && !ended && html`<div class="joinbox" style=${{ borderColor: STYLE[nearT.style || "auto"].color }}>
      <div class="jb-top"><span><span class="badge" style=${{ background: nearT.manual ? "#7be0a4" : "#ffe600" }}>${nearT.manual ? (nearT.kind === "シートのつなぎメモ" ? "人が決めたつなぎ" : "選び直した位置") : nearT.explain && nearT.explain.source === "auto" ? "自動検知" : "シート"}</span>
        ${nearT.explored && html`<span class="trytag">お試し</span>`}</span>
        ${now < layout.transitionsMix[nearK] ? html`<em>あと ${Math.ceil(layout.transitionsMix[nearK] - now)} 秒</em>` : html`<em>つないだ！</em>`}</div>
      <div class="jb-line"><b style=${{ color: PICK[nearK % 3] }}>${plan.items[nearK].title}</b> の ${nearT.kind.includes("→") ? nearT.kind.split("→")[0] : nearT.manual ? "メモの位置" : "指定の位置"}（${fmt(nearT.out)}）</div>
      <div class="jb-arrow">↓ ${STYLE[nearT.style || "auto"].label}</div>
      <div class="jb-line"><b style=${{ color: PICK[(nearK + 1) % 3] }}>${plan.items[nearK + 1].title}</b> の ${nearT.kind.includes("→") ? nearT.kind.split("→")[1] : nearT.manual ? "メモの位置" : "指定の位置"}（${fmt(nearT.in)}）</div>
      ${now >= layout.transitionsMix[nearK] && nearT.features && html`<div class="jb-rate">
        ${quick[nearK] === "good" || quick[nearK] === "bad"
          ? html`<span class="thanks">${quick[nearK] === "good" ? "👍" : "👎"} ありがとう！${quickN ? `（評価 ${quickN}回分で学習）` : ""}</span>
            ${quick[nearK] === "bad" && html`<span class="why-h">どこが微妙？（押すだけで送ります）</span>
              <${ReasonChips} small=${true} value=${quickWhy[nearK] || []} onChange=${(v) => setWhy(nearK, v)}
                songs=${[plan.items[nearK], plan.items[nearK + 1]]} onFix=${onFix} />`}`
          : html`<span>今のつなぎ目は？</span>
            <button class="qr good" disabled=${quick[nearK] === "sending"} onClick=${() => rateQuick(nearK, "good")} title="↑キー">👍 良い</button>
            <button class="qr bad" disabled=${quick[nearK] === "sending"} onClick=${() => rateQuick(nearK, "bad")} title="↓キー">👎 微妙</button>`}
      </div>`}
    </div>`}

    ${tr && !ended && html`<button class="skip" onClick=${skip} title="次のつなぎ目の手前へ（→キー）">
      <${Tri} size=${50} color=${STYLE[tr.style || "auto"].color} /><${Tri} size=${50} color=${STYLE[tr.style || "auto"].color} /><${Tri} size=${50} color=${STYLE[tr.style || "auto"].color} />
    </button>`}
    ${tr && !ended && !nearT && html`<div class="upnext">
      <span>次（あと ${fmt(nextT - now)}）</span><b>${plan.items[index + 1].title}</b>
      <span style=${{ color: STYLE[tr.style || "auto"].color, fontWeight: 700 }}>${STYLE[tr.style || "auto"].label}</span>・${tr.kind}
    </div>`}

    <div class="times"><span>${fmt(now)}</span><span>${fmt(layout.total)}</span></div>
    <div class="timeline"><${Wave} peaks=${mixPeaks} width=${1200} height=${34} duration=${layout.total} colorAt=${mixColorAt(layout)}
      progress=${now} onSeek=${(t) => player.play(t)}
      markers=${[...layout.transitionsMix.map((t, k) => ({ t, color: STYLE[plan.transitions[k].style || "auto"].color })),
        ...(dj.loop ? [{ t: dj.loop.a, color: "#00ff4d" }, { t: dj.loop.b, color: "#00ff4d" }] : [])]} /></div>
    ${rating && html`<${RatePanel} plan=${plan} player=${player} meta=${meta || {}} done=${quick} onClose=${() => setRating(false)}
      onSave=${meta && meta.req ? saveMp3 : null} saving=${saving} onFix=${onFix} />`}
  </div>`;
}


// ---------------------------------------------------------------- アンケート（最初の曲を選ぶ前）
// 質問に答えるたびに、合う曲の数と候補（右の円盤）が変わる。最後まで答えると 3〜5 曲が「最初の曲」の候補になる
const CHOICE_COLOR = ["#00b2ff", "#00ff4d", "#ff3df2", "#ffe600"];
function agoText(t) {
  const s = Math.max(0, Date.now() / 1000 - t);
  return s < 60 ? "いま" : s < 3600 ? `${Math.floor(s / 60)} 分前` : `${Math.floor(s / 3600)} 時間前`;
}

function SurveyScreen({ survey, answers, setAnswers, live, byId, onDone, onSkip }) {
  const menu = useMenu();
  const qs = survey.questions;
  const [qi, setQi] = useState(() => Math.min(qs.length - 1, qs.findIndex((q) => !(q.id in answers)) < 0 ? qs.length - 1 : qs.findIndex((q) => !(q.id in answers))));
  const q = qs[qi];
  const answer = (cid) => {
    const a = { ...answers, [q.id]: cid };
    setAnswers(a);
    if (qi < qs.length - 1) setTimeout(() => setQi(qi + 1), 180);
    else setTimeout(() => onDone(a), 350);
  };
  const back = () => { if (qi > 0) setQi(qi - 1); };
  const choices = [...q.choices, { id: "any", label: "どれでもいい", desc: "" }];
  menu.current = [
    { head: `アンケート（${qi + 1} / ${qs.length}）` },
    ...(qi > 0 ? [{ label: "◀ ひとつ前の質問", onClick: back }] : []),
    { label: "答えなおす（最初から）", onClick: () => { setAnswers({}); setQi(0); } },
    { label: "アンケートをとばす", sub: "全曲から選ぶ", onClick: onSkip },
    { info: "数字キー 1〜4 でも答えられます" },
  ];
  useEffect(() => {
    const key = (e) => {
      const n = parseInt(e.key, 10);
      if (n >= 1 && n <= choices.length) { answer(choices[n - 1].id); e.preventDefault(); }
      else if ((e.key === "Backspace" || e.key === "ArrowLeft") && qi > 0) { back(); e.preventDefault(); }
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  });
  const roots = (live && live.roots) || [];
  return html`<div class="screen survey">
    <div class="wheel" style=${{ left: 675, top: -169 }}></div>
    <div class="knob" style=${{ left: W - 61, top: 399 - 61 }}></div>
    <div class="h1" style=${{ left: 83, top: 32, fontSize: 38 }}>${q.q}</div>
    <div class="stepno" style=${{ left: 83, top: 84, color: CHOICE_COLOR[qi % 4] }}>アンケート ${qi + 1} / ${qs.length}
      <span class="hint">答えると、最初の曲の候補を ${3}〜${5} 曲にしぼります</span></div>
    <div class="sv-choices">
      ${choices.map((c, i) => {
        const on = answers[q.id] === c.id, any = c.id === "any";
        const counts = ((live && live.counts) || survey.counts)[q.id] || {};
        const n = any ? (counts.any != null ? counts.any : survey.n_songs) : counts[c.id];
        const zero = !any && n === 0;
        const col = any ? "#888" : CHOICE_COLOR[i % 4];
        return html`<button key=${c.id} class=${`sv-c${any ? " any" : ""}${on ? " on" : ""}${zero ? " zero" : ""}`}
          title=${zero ? "ぴったり合う曲はありません（近い曲が候補に出ます）" : null}
          style=${{ borderColor: on ? col : null, boxShadow: on ? `0 0 0 3px ${col}55` : null }} onClick=${() => answer(c.id)}>
          <span class="k" style=${{ background: col }}>${i + 1}</span>
          <span class="l">${c.label}${c.desc && html`<em>${c.desc}</em>`}</span>
          ${n != null && html`<span class="n">${zero ? "該当なし" : `${n}曲`}</span>`}
        </button>`;
      })}
    </div>
    <div class="sv-foot">
      <div class="dots">${qs.map((x, i) => html`<i key=${x.id} class=${i === qi ? "on" : x.id in answers ? "done" : ""}
        style=${{ background: i === qi || x.id in answers ? CHOICE_COLOR[i % 4] : null }} onClick=${() => setQi(i)}></i>`)}</div>
      ${qi > 0 && html`<button class="back" style=${{ position: "static" }} onClick=${back}>◀ 戻る</button>`}
      <button class="sv-skip" onClick=${onSkip}>とばして全曲から選ぶ</button>
    </div>
    <div class="sv-live">
      <div class="sv-n">${live ? html`<b>${live.n_exact}</b> 曲がぴったり` : html`<b>${survey.n_songs}</b> 曲から選びます`}</div>
      <div class="sv-sub">${!Object.keys(answers).length ? "質問に答えると、ここに候補が出ます"
        : live && live.n_exact === 0 ? "ぴったりの曲はないので、近い順に出しています" : "いまの候補（合う順）"}</div>
      ${!Object.keys(answers).length && html`<div class="sv-mosaic">${[...byId.values()].filter((t) => t.file_exists).slice(0, 16).map((t, i) =>
        html`<div key=${t.id} style=${{ animationDelay: `${i * 40}ms` }}><${Jacket} track=${t} size=${92} /></div>`)}</div>`}
      ${roots.map((r, i) => {
        const t = byId.get(r.id);
        return html`<div key=${r.id} class="sv-r" style=${{ animationDelay: `${i * 60}ms` }}>
          ${t && html`<${Jacket} track=${t} size=${58} />`}
          <div><b>${r.title}</b><em>${r.tags.join("・")}</em></div>
        </div>`;
      })}
    </div>
  </div>`;
}

// ---------------------------------------------------------------- 曲を追加（YouTube）・ルートを追加
// 曲: 手元の音源ファイルを選ぶ（埋め込みの曲名・アーティストを読む）。設定で「リンクからの追加」を有効にしたときだけ、
//     URL（YouTube / Spotify / Apple Music の曲のリンク）を貼る → 曲名を推測（Spotify / Apple Music はそちらの曲名）→ YouTube の同じ音源 → 追加すると裏で ダウンロード → DB登録 → 解析。終わると曲選びに出る
// ルート: 「1曲目 → 2曲目 → 3曲目」を DB に足す（スプレッドシートの曲リストと合わせて曲選びに出る）
const NEW = "@new";
const STAGE_JA = { queued: "順番待ち", import: "読み込み", search: "YouTube で検索", download: "ダウンロード", register: "DB に登録", analyze: "解析中", done: "完了", error: "失敗" };
const LINK_OK = /(youtu\.?be|open\.spotify\.com\/|^spotify:|music\.apple\.com\/|^[A-Za-z0-9_-]{11}$)/;
const jobActive = (j) => j.stage !== "done" && j.stage !== "error";
const jobLine = (j) => j.stage === "done" ? `✓ ${j.title}: ${j.message}`
  : j.stage === "error" ? `× ${j.title}: ${j.error}`
  : `… ${j.title}: ${STAGE_JA[j.stage] || j.stage}${j.stage === "download" && j.progress ? ` ${pct(j.progress)}` : ""}`;

function AddDialog({ init, tracks, routes, onClose, onAdded, onRoutes }) {
  const isSong = init.mode === "song";
  const box = useRef(), first = useRef();
  const [url, setUrl] = useState("");
  const [src, setSrc] = useState("file");          // file: 手元のファイル / link: URL（設定で有効にしたときだけ）
  const [linkOn, setLinkOn] = useState(false);
  const [file, setFile] = useState(null);
  const [info, setInfo] = useState(null);
  const [picked, setPicked] = useState(new Set());   // アルバム・プレイリストで選んだ曲（番号）
  const [look, setLook] = useState({ busy: false, err: null });
  const [title, setTitle] = useState(init.title || "");
  const titleEdited = useRef(!!init.title);
  const [artist, setArtist] = useState("");
  const [genres, setGenres] = useState([]);
  const [gtag, setGtag] = useState("");              // ファイル・Apple Music に書かれたジャンル
  const [gsug, setGsug] = useState({ items: [], known: [] });
  const [useRoute, setUseRoute] = useState(init.useRoute !== false);
  const [chain, setChain] = useState(init.chain || ["", "", ""]);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState(null);

  // 後ろの画面のキー操作（矢印・スペース・Enter）を止める。箱の中のキーは箱の onKeyDown で止める
  useEffect(() => {
    const key = (e) => {
      if (box.current && box.current.contains(e.target)) return;
      e.stopImmediatePropagation();
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", key, true);
    setTimeout(() => first.current && first.current.focus(), 0);
    return () => window.removeEventListener("keydown", key, true);
  }, []);

  useEffect(() => { api("/api/settings").then((j) => setLinkOn(!!j.settings.link_import)).catch(() => {}); }, []);

  // ファイルを選んだら、埋め込みの曲名・アーティスト（なければファイル名）を読む
  const pickFile = (f) => {
    setFile(f || null);
    if (!f) return;
    const fd = new FormData();
    fd.append("file", f);
    setLook({ busy: true, err: null });
    api("/api/add/guess", { method: "POST", body: fd })
      .then((j) => {
        setLook({ busy: false, err: null });
        if (!titleEdited.current) setTitle(j.title || "");
        setArtist((a) => a || j.artist || "");
        setGtag(j.genre_tag || "");
      })
      .catch((e) => setLook({ busy: false, err: e.message }));
  };

  // ジャンルのおすすめ（曲の情報・同じアーティスト・よく使うジャンル）。アーティストを書き換えたら出し直す
  useEffect(() => {
    if (!isSong) return;
    const t = setTimeout(() => api(`/api/genre_suggest?artist=${encodeURIComponent(artist.trim())}&tag=${encodeURIComponent(gtag)}`)
      .then((r) => {
        setGsug(r);
        // 曲の情報か同じアーティストの曲にジャンルがあれば、最初から入れておく（外せる）
        setGenres((g) => (g.length ? g : r.items.filter((x) => x.from === "tag" || x.from === "artist").slice(0, 2).map((x) => x.genre)));
      }).catch(() => {}), 300);
    return () => clearTimeout(t);
  }, [artist, gtag, isSong]);

  // URL を貼ったら動画を調べる（題名・長さ・すでに入っているか）
  useEffect(() => {
    const u = url.trim();
    if (!isSong || src !== "link") return;
    if (!u || !LINK_OK.test(u)) {
      setInfo(null);
      setLook({ busy: false, err: u ? "YouTube・Spotify・Apple Music の曲の URL を貼ってください" : null });
      return;
    }
    let alive = true;
    setLook({ busy: true, err: null });
    const t = setTimeout(() => post("/api/add/lookup", { url: u })
      .then((j) => {
        if (!alive) return;
        setInfo(j);
        setGtag(j.source && j.source.genre ? j.source.genre : "");
        setLook({ busy: false, err: null });
        if (j.collection) { setPicked(new Set(j.tracks.map((t, i) => (t.existing ? -1 : i)).filter((i) => i >= 0))); return; }
        if (!titleEdited.current) setTitle(j.existing ? j.existing.title : j.title);
        setArtist((a) => a || j.artist || "");
      })
      .catch((e) => { if (alive) { setInfo(null); setLook({ busy: false, err: e.message }); } }), 350);
    return () => { alive = false; clearTimeout(t); };
  }, [url, src]);

  const name = title.trim();
  const byTitle = useMemo(() => new Map(tracks.map((t) => [t.title, t])), [tracks]);
  const titles = useMemo(() => {
    const s = new Set(tracks.map((t) => t.title));
    for (const r of routes) for (const c of r.chain || []) s.add(c);
    return [...s].filter((x) => x && !(isSong && x === name)).sort((a, b) => a.localeCompare(b, "ja"));
  }, [tracks, routes, name]);
  const resolved = chain.map((c) => (c === NEW ? name : c));
  const routeKey = (c) => c.join("\u0001");
  const exists = routes.some((r) => routeKey(r.chain || []) === routeKey(resolved));

  let problem = null;
  if (isSong && src === "file" && !file) problem = "音源ファイルを選んでください";
  else if (isSong && src === "link" && !info) problem = look.busy ? "曲を調べています…" : "YouTube・Spotify・Apple Music の曲の URL を貼ってください";
  else if (isSong && src === "link" && info.collection) problem = picked.size ? null : "追加する曲を選んでください";
  else if (isSong && !name) problem = "曲名を入れてください";
  else if ((useRoute || !isSong) && resolved.some((c) => !c)) problem = "ルートの3曲を選んでください";
  else if ((useRoute || !isSong) && new Set(resolved).size < 3) problem = "ルートに同じ曲が2回入っています";
  else if (isSong && useRoute && !chain.includes(NEW)) problem = "ルートのどこかに「この曲」を入れてください";
  else if (!isSong && exists) problem = "このルートはもうあります";

  const notes = [];
  if (isSong && src === "file" && file) {
    const same = byTitle.get(name);
    if (same && same.file_exists) notes.push(`「${name}」はもう入っています。追加すると、このファイルに入れ替えます`);
    else if (titles.includes(name)) notes.push(`曲リストの「${name}」の音源として入ります`);
    if (useRoute && exists) notes.push("このルートはもうあります（曲だけ追加します）");
  }
  if (isSong && src === "link" && info && !info.collection) {
    const same = byTitle.get(name);
    if (info.existing && info.existing.title !== name) notes.push(`この動画は「${info.existing.title}」として入っています。曲名を「${name}」に付け替えます`);
    else if (info.existing) notes.push("この動画はもう入っています（解析をやり直します）");
    else if (same && same.file_exists) notes.push(`「${name}」はもう入っています。追加すると、この動画に入れ替えます`);
    else if (titles.includes(name) || routes.some((r) => (r.chain || []).includes(name))) notes.push(`曲リストの「${name}」の音源として入ります`);
    if (info.source) notes.push(`${info.source.name} の曲は音を取れないので、YouTube の同じ音源（長さが合うもの）を使います。違っていたら YouTube の URL を直接貼ってください`);
    if (info.duration > 480) notes.push(`長い動画です（${fmt(info.duration)}）。ライブやメドレーではないか確認してください`);
    if (useRoute && exists) notes.push("このルートはもうあります（曲だけ追加します）");
  }

  const submit = async () => {
    if (problem || busy) return;
    setBusy(true);
    setMsg(null);
    try {
      if (isSong && src === "file") {
        const fd = new FormData();
        fd.append("file", file);
        fd.append("title", name);
        fd.append("artist", artist.trim());
        fd.append("genres", JSON.stringify(genres));
        if (useRoute) fd.append("route", JSON.stringify(resolved));
        const job = await api("/api/add/file", { method: "POST", body: fd });
        onAdded(job);
      } else if (isSong && info && info.collection) {
        const tracks = info.tracks.filter((_, i) => picked.has(i)).map((t) => ({ url: t.url, title: t.title, artist: t.artist }));
        const r = await post("/api/add/batch", { tracks });
        onAdded(r.jobs);
      } else if (isSong) {
        const job = await post("/api/add", { url: url.trim(), title: name, artist: artist.trim() || null, route: useRoute ? resolved : null, genres });
        onAdded(job);
      } else {
        await post("/api/routes", { chain: resolved });
        onRoutes(`ルートを追加しました: ${resolved.join(" → ")}`);
      }
      onClose();
    } catch (e) {
      setMsg(e.message);
      setBusy(false);
    }
  };
  const remove = async (r) => {
    try { await api(`/api/routes/${r.route_id}`, { method: "DELETE" }); onRoutes(`ルートを消しました: ${r.chain.join(" → ")}`); }
    catch (e) { setMsg(e.message); }
  };
  const setSlot = (i, v) => setChain((c) => {
    const n = [...c];
    if (v === NEW) for (let k = 0; k < 3; k++) if (n[k] === NEW) n[k] = "";   // 「この曲」は1か所だけ
    n[i] = v;
    return n;
  });
  const mine = routes.filter((r) => r.source === "app");

  return html`<div>
    <div class="add-veil" onClick=${onClose}></div>
    <div class="addbox" ref=${box} onKeyDown=${(e) => {
      e.stopPropagation();
      if (e.key === "Escape") onClose();
      else if (e.key === "Enter" && e.target.tagName === "INPUT" && e.target.type === "text") submit();
    }}>
      <h3>${isSong ? "曲を追加" : "ルートを追加"}${isSong && src === "link" && html`<span class="tag">${info && info.source ? `${info.source.name} → YouTube` : "YouTube / Spotify / Apple Music"}</span>`}</h3>
      <div class="add-sub">${isSong
        ? (src === "file" ? "音源ファイル（mp3・m4a・wav・flac など）を選んで「追加する」を押すと、読み込み → 解析まで裏で進めます（1曲 30秒〜1分）。終わると曲選びに出ます。"
          : "URL を貼って「追加する」を押すと、ダウンロード → 解析まで裏で進めます（1曲 30秒〜1分）。終わると曲選びに出ます。")
        : "曲選びの「1曲目 → 2曲目 → 3曲目」の流れを足します。スプレッドシートの曲リストはそのままです。"}</div>

      ${isSong && linkOn && html`<div class="src-tabs">
        <button class=${src === "file" ? "on" : ""} onClick=${() => { setSrc("file"); setInfo(null); setLook({ busy: false, err: null }); }}>手元のファイル</button>
        <button class=${src === "link" ? "on" : ""} onClick=${() => { setSrc("link"); setLook({ busy: false, err: null }); }}>リンク（URL）</button>
      </div>`}
      ${isSong && src === "file" && html`
        <label class="fld"><span>音源ファイル</span>
          <input ref=${first} type="file" accept=".mp3,.m4a,.aac,.wav,.flac,.aif,.aiff,.ogg,.opus,audio/*"
            onChange=${(e) => pickFile(e.target.files && e.target.files[0])} /></label>
        <div class="vid"><div class=${look.err ? "ng" : "dim"}>${look.busy ? "ファイルを読んでいます…"
          : look.err || (file ? `${file.name}（${(file.size / 1048576).toFixed(1)} MB）` : "まだファイルがありません")}</div></div>`}
      ${isSong && src === "link" && html`
        <label class="fld"><span>曲の URL（YouTube・Spotify・Apple Music）</span>
          <input ref=${first} type="text" value=${url} placeholder="https://www.youtube.com/watch?v=… / https://open.spotify.com/track/… / https://music.apple.com/…" onInput=${(e) => setUrl(e.target.value)} /></label>
        ${info && info.source && html`<div class="vid">
          <img src=${info.source.artwork} alt="" onError=${(e) => { e.target.style.visibility = "hidden"; }} />
          <div><b>${info.source.title}</b><em>${info.source.artist}${info.source.duration ? `・${fmt(info.source.duration)}` : ""}・${info.source.name}</em></div>
        </div>`}
        <div class="vid">
          ${info ? html`<img src=${info.thumbnail} alt="" onError=${(e) => { e.target.style.visibility = "hidden"; }} />
            <div><b>${info.video_title}</b><em>${info.channel}${info.duration ? `・${fmt(info.duration)}` : ""}</em></div>`
            : html`<div class=${look.err ? "ng" : "dim"}>${look.busy ? "曲を調べています…（Spotify / Apple Music は YouTube の同じ音源も探すので数秒かかります）" : look.err || "まだ URL がありません"}</div>`}
        </div>`}
      ${isSong && src === "link" && info && info.collection && html`<div class="coll">
        <div class="coll-h">
          ${info.collection.artwork && html`<img src=${info.collection.artwork} alt="" />`}
          <div><b>${info.collection.title || (info.collection.kind === "album" ? "アルバム" : "プレイリスト")}</b>
            <em>${info.collection.name} の${info.collection.kind === "album" ? "アルバム" : "プレイリスト"}・${info.collection.count} 曲・選んだ曲 ${picked.size}</em></div>
          <button class="mini" onClick=${() => setPicked(picked.size === info.tracks.length ? new Set() : new Set(info.tracks.map((_, i) => i)))}>
            ${picked.size === info.tracks.length ? "全部外す" : "全部選ぶ"}</button>
        </div>
        <div class="coll-list">${info.tracks.map((t, i) => html`<label key=${i} class=${`coll-row${t.existing ? " have" : ""}`}>
          <input type="checkbox" checked=${picked.has(i)} onChange=${(e) => setPicked((p) => { const n = new Set(p); e.target.checked ? n.add(i) : n.delete(i); return n; })} />
          <span class="t">${t.title}</span><span class="a">${t.artist}</span>
          <span class="d">${t.existing ? "取り込み済み" : t.duration ? fmt(t.duration) : ""}</span></label>`)}</div>
        <div class="note">※ 1曲ずつ順番に YouTube で同じ音源（長さが合うもの）を探して取り込みます（1曲 30秒〜1分）。見つからない曲は「追加した曲」に理由が出ます。</div>
      </div>`}
      ${isSong && !(src === "link" && info && info.collection) && html`
        <div class="two">
          <label class="fld"><span>曲名（曲選びに出る名前）</span>
            <input type="text" value=${title} onInput=${(e) => { titleEdited.current = true; setTitle(e.target.value); }} /></label>
          <label class="fld"><span>アーティスト</span>
            <input type="text" value=${artist} onInput=${(e) => setArtist(e.target.value)} /></label>
        </div>
        <div class="fld"><span>ジャンル（任意・複数可。あとで「🌉 ジャンルをまたぐ」の ✎ でも直せます）</span>
          <${GenrePicker} value=${genres} onChange=${setGenres} suggest=${gsug.items} known=${gsug.known} /></div>
        ${notes.map((n, i) => html`<div key=${i} class="note">※ ${n}</div>`)}
        <label class="chk"><input type="checkbox" checked=${useRoute} onChange=${(e) => setUseRoute(e.target.checked)} />
          曲選びのルートに入れる</label>`}

      ${(useRoute || !isSong) && html`<div class="add-chain">
        ${[0, 1, 2].map((i) => html`<div key=${i} class="slot">
          <span style=${{ color: PICK[i] }}>${["1曲目", "2曲目", "3曲目"][i]}</span>
          <select ref=${!isSong && i === 0 ? first : null} value=${chain[i]} onChange=${(e) => setSlot(i, e.target.value)}
            style=${{ borderColor: chain[i] ? PICK[i] : "#3a3a3a" }}>
            <option value="">選ぶ…</option>
            ${isSong && html`<option value=${NEW}>★ この曲${name ? `（${name}）` : ""}</option>`}
            ${titles.map((t) => html`<option key=${t} value=${t}>${t}${byTitle.get(t) && byTitle.get(t).file_exists ? "" : "（音源なし）"}</option>`)}
          </select>
          ${i < 2 && html`<i>▶</i>`}
        </div>`)}
      </div>`}

      ${!isSong && mine.length > 0 && html`<div class="mine">
        <div class="m-h">画面で足したルート</div>
        ${mine.map((r) => html`<div key=${r.route_id} class="mr"><span>${r.chain.join(" → ")}</span>
          <button title="消す" onClick=${() => remove(r)}>✕</button></div>`)}
      </div>`}

      <div class="add-foot">
        <span class=${msg ? "ng" : "dim"}>${msg || problem || ""}</span>
        <button class="cancel" onClick=${onClose}>やめる</button>
        <button class="send" disabled=${!!problem || busy} onClick=${submit}>${busy ? "送信中…" : info && info.collection && src === "link" ? `${picked.size} 曲を追加する` : "追加する"}</button>
      </div>
    </div>
  </div>`;
}

// ---------------------------------------------------------------- 設定（data/settings.json）
// リンクからの追加（既定は使わない）と、スプレッドシート（曲リスト・構成。任意）
const SHEET_FIELDS = [
  ["songs", "sheet_id", "songs_gid", "曲リストのタブ", "ルート曲 → 中間曲 → 曲名 のタブ"],
  ["videos", "sheet_id", "videos_gid", "動画URL のタブ（任意）", "曲名 → 構成を測った動画。曲リストと同じシート"],
  ["structure", "structure_sheet_id", "structure_gid", "構成のタブ", "曲名・ラベル・開始（m:ss）のタブ"],
  ["team_songs", "structure_sheet_id", "team_songs_gid", "曲一覧のタブ（任意）", "曲名・ジャンル・YouTube。構成と同じシート"],
];
const sheetUrl = (id, gid) => (id && gid != null ? `https://docs.google.com/spreadsheets/d/${id}/edit#gid=${gid}` : "");
const parseSheetUrl = (u) => {
  const id = (u.match(/\/spreadsheets\/d\/([A-Za-z0-9_-]{20,})/) || [])[1];
  const gid = (u.match(/gid=(\d+)/) || [])[1];
  return { id: id || null, gid: gid != null ? Number(gid) : (id ? 0 : null) };
};

function SettingsDialog({ onClose, onSaved }) {
  const box = useRef();
  const [conf, setConf] = useState(null);
  const [notice, setNotice] = useState("");
  const [urls, setUrls] = useState({});
  const [agree, setAgree] = useState(false);
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    api("/api/settings").then((j) => {
      setConf(j.settings); setNotice(j.link_notice); setAgree(!!j.settings.link_import);
      setUrls(Object.fromEntries(SHEET_FIELDS.map(([k, idKey, gidKey]) => [k, sheetUrl(j.settings[idKey], j.settings[gidKey])])));
    }).catch((e) => setMsg(e.message));
    const key = (e) => {
      if (box.current && box.current.contains(e.target)) return;
      e.stopImmediatePropagation();
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", key, true);
    return () => window.removeEventListener("keydown", key, true);
  }, []);
  const save = async () => {
    setBusy(true); setMsg(null);
    try {
      const body = { link_import: agree };
      for (const [k, idKey, gidKey, label] of SHEET_FIELDS) {
        const u = (urls[k] || "").trim();
        if (!u) { body[gidKey] = null; continue; }
        const { id, gid } = parseSheetUrl(u);
        if (!id) throw new Error(`${label}: Google スプレッドシートの URL を貼ってください`);
        if (body[idKey] && body[idKey] !== id) throw new Error(`${label}: ${idKey === "sheet_id" ? "曲リスト" : "構成"}と同じシートのタブにしてください`);
        body[idKey] = id; body[gidKey] = gid;
      }
      for (const [, idKey] of SHEET_FIELDS) if (!(idKey in body)) body[idKey] = "";
      const j = await post("/api/settings", body);
      setConf(j.settings);
      onSaved(j.settings);
      onClose();
    } catch (e) { setMsg(e.message); setBusy(false); }
  };
  return html`<div>
    <div class="add-veil" onClick=${onClose}></div>
    <div class="addbox" ref=${box} onKeyDown=${(e) => { e.stopPropagation(); if (e.key === "Escape") onClose(); }}>
      <h3>設定</h3>
      ${!conf ? html`<div class="dim">${msg || "読み込み中…"}</div>` : html`
        <div class="set-h">曲の入れ方</div>
        <div class="add-sub">ふだんは「☰ → 曲を追加」で手元の音源ファイルを選びます。</div>
        <label class="chk"><input type="checkbox" checked=${agree} onChange=${(e) => setAgree(e.target.checked)} />
          リンク（YouTube・Spotify・Apple Music）から曲を追加する</label>
        <div class="note warn">※ ${notice}</div>
        ${agree && !conf.link_import && html`<div class="note">チェックを入れて保存すると、上の内容に同意したことになります。</div>`}

        <div class="set-h">スプレッドシート（任意）</div>
        <div class="add-sub">チームで曲リストや構成をスプレッドシートに書いている場合だけ使います。タブを開いた状態の URL（#gid= まで）を貼ってください。
          シートは「リンクを知っている全員が閲覧可」にしておく必要があります。空にすると使いません。</div>
        ${SHEET_FIELDS.map(([k, , , label, hint]) => html`<label key=${k} class="fld"><span>${label}<em class="hint">${hint}</em></span>
          <input type="text" value=${urls[k] || ""} placeholder="https://docs.google.com/spreadsheets/d/…/edit#gid=0"
            onInput=${(e) => setUrls((u) => ({ ...u, [k]: e.target.value }))} /></label>`)}
      `}
      <div class="add-foot">
        <span class=${msg ? "ng" : "dim"}>${msg || ""}</span>
        <button class="cancel" onClick=${onClose}>やめる</button>
        <button class="send" disabled=${!conf || busy} onClick=${save}>${busy ? "保存中…" : "保存する"}</button>
      </div>
    </div>
  </div>`;
}

// ---------------------------------------------------------------- 構成を確かめる（聞きながら区切りとラベルを直す）
// 保存したものは「人が確かめた構成」として、再生計画・おすすめ・学習（区切り・サビ）に使う（backend/checks.py）
const CHECK_BADGE = { check: ["確認済み", "#7be0a4"], sheet: ["シート", "#4f7cff"], auto: ["自動だけ", "#888"] };
const LABEL_ROLE = { "イントロ": "intro", "A": "verse", "B": "prechorus", "サビ": "chorus", "落ちサビ": "chorus_drop",
  "Cメロ": "bridge", "間奏": "interlude", "アウトロ": "outro", "その他": "other" };
const fmt1 = (t) => (t == null ? "-:--" : `${fmt(t)}.${Math.floor((t % 1) * 10)}`);

// 拍のクリック音（小節頭は高い音）。AudioContext の時刻で鳴らす時刻を予約するので、画面の描画のずれに左右されない
function beepAt(ctx, when, accent) {
  const o = ctx.createOscillator(), g = ctx.createGain();
  o.frequency.value = accent ? 1760 : 1046;
  g.gain.setValueAtTime(accent ? 0.35 : 0.22, when);
  g.gain.exponentialRampToValueAtTime(0.001, when + 0.05);
  o.connect(g).connect(ctx.destination);
  o.start(when); o.stop(when + 0.06);
}
const mod = (a, n) => ((a % n) + n) % n;

// ---------------------------------------------------------------- 学習の記録（学び直すたびの採点）
// 指標ごとに1本線の小さなグラフ（単位が違うので重ねない）。点にカーソルを合わせると値と日時
const localTime = (iso) => {                   // 記録は UTC。画面ではこの PC の時刻で出す
  if (!iso) return "";
  const d = new Date(iso), z = (n) => String(n).padStart(2, "0");
  return `${z(d.getMonth() + 1)}-${z(d.getDate())} ${z(d.getHours())}:${z(d.getMinutes())}`;
};
const HISTORY_METRICS = [
  ["chorus_occ_rate", "サビの回のうちサビと付いた割合", true], ["chorus_all", "サビが全部そろった曲", true],
  ["chorus_time_precision", "サビと付けた時間の正しさ", true], ["role_acc", "役割の一致", true],
  ["boundary_f", "区切りの F", true], ["n_songs", "正解の曲数", false],
];
function MiniLine({ rows, k, title, isPct }) {
  const [hover, setHover] = useState(null);
  const pts = rows.map((r, i) => ({ i, v: r[k], r })).filter((p) => p.v != null);
  const Wd = 230, Ht = 70, pad = 6;
  if (!pts.length) return html`<div class="mini-line"><div class="ml-t">${title}</div><div class="ml-empty">まだ記録がありません</div></div>`;
  const vs = pts.map((p) => p.v);
  const lo = isPct ? 0 : Math.min(...vs) * 0.9, hi = isPct ? 1 : Math.max(...vs) * 1.05 + 1e-9;
  const x = (i) => pad + (rows.length <= 1 ? (Wd - 2 * pad) / 2 : (i / (rows.length - 1)) * (Wd - 2 * pad));
  const y = (v) => Ht - pad - ((v - lo) / (hi - lo)) * (Ht - 2 * pad);
  const last = pts[pts.length - 1];
  const show = hover != null ? pts[hover] : last;
  const fmtV = (v) => (isPct ? pct(v) : String(Math.round(v)));
  return html`<div class="mini-line">
    <div class="ml-t">${title}<b>${fmtV(show.v)}</b><span>${localTime(show.r.at)}</span></div>
    <svg width=${Wd} height=${Ht} onMouseLeave=${() => setHover(null)}>
      <line x1=${pad} x2=${Wd - pad} y1=${Ht - pad} y2=${Ht - pad} stroke="#333" stroke-width="1" />
      ${pts.length > 1 && html`<polyline fill="none" stroke="#ffe600" stroke-width="2" stroke-linejoin="round"
        points=${pts.map((p) => `${x(p.i)},${y(p.v)}`).join(" ")} />`}
      ${pts.map((p, j) => html`<g key=${j} onMouseEnter=${() => setHover(j)}>
        <circle cx=${x(p.i)} cy=${y(p.v)} r="10" fill="transparent" />
        <circle cx=${x(p.i)} cy=${y(p.v)} r=${hover === j ? 5 : 4} fill="#ffe600" stroke="#000" stroke-width="2" /></g>`)}
    </svg></div>`;
}
function HistoryPanel({ onClose }) {
  const [rows, setRows] = useState(null);
  useEffect(() => { api("/api/learn/history").then((r) => setRows(r.history)).catch(() => setRows([])); }, []);
  return html`<div class="hist" onClick=${(e) => e.stopPropagation()}>
    <div class="hist-h"><b>学習の記録</b><span>学び直すたびの採点（1曲ずつ外して学習→外した曲で採点）。直した構成が増えるほど上がるはず</span>
      <button class="mini" onClick=${onClose}>閉じる</button></div>
    ${!rows ? html`<div class="ml-empty">読み込み中…</div>` : html`<div class="hist-grid">
      ${HISTORY_METRICS.map(([k, t, isPct]) => html`<${MiniLine} key=${k} rows=${rows} k=${k} title=${t} isPct=${isPct} />`)}</div>
      <details><summary>表で見る</summary><table class="hist-tbl"><thead><tr><th>日時</th><th>きっかけ</th>
        ${HISTORY_METRICS.map(([k, t]) => html`<th key=${k}>${t}</th>`)}</tr></thead>
        <tbody>${rows.slice().reverse().map((r, i) => html`<tr key=${i}><td>${localTime(r.at)}</td><td>${r.reason}</td>
          ${HISTORY_METRICS.map(([k, , isPct]) => html`<td key=${k}>${r[k] == null ? "-" : isPct ? pct(r[k]) : r[k]}</td>`)}</tr>`)}</tbody></table></details>`}
  </div>`;
}

function CheckScreen({ onBack, onError, onSaved, initial }) {
  const [showHist, setShowHist] = useState(false);
  const menu = useMenu();
  const [sameGroup, setSameGroup] = useState(true);   // ラベルを直すとき、同じ部分（同じ記号）の区間にもまとめて付ける
  const [tempo, setTempo] = useState(null);           // { bpm, downbeat, meter, dirty } 拍の直し（プレビュー）
  const [click, setClick] = useState(false);          // 拍のクリック音
  const [learnSt, setLearnSt] = useState(null);       // /api/learn/status
  const [focus, setFocus] = useState(null);           // 評価の「直す」から来たとき: "beat" | "section"
  const ctxRef = useRef(null), sched = useRef(-1e9), taps = useRef([]);
  const [list, setList] = useState(null);
  const [q, setQ] = useState("");
  // みんなで分担するとき: 自分の名前（この端末のブラウザが覚える）と、「未入力だけ」の絞り込み
  const [name, setNameS] = useState(() => { try { return localStorage.getItem("autodj.name") || ""; } catch (e) { return ""; } });
  const [nameIn, setNameIn] = useState("");
  const setName = (v) => { setNameS(v); try { localStorage.setItem("autodj.name", v); } catch (e) { /* なし */ } };
  const [onlyTodo, setOnlyTodo] = useState(false);
  const [tid, setTid] = useState(null);
  const [d, setD] = useState(null);             // /api/check/<id>
  const [edit, setEdit] = useState(null);       // { sections: [{start, label}], end, from }
  const [sel, setSel] = useState(0);
  const [dirty, setDirty] = useState(false);
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState(false);
  const [now, setNow] = useState(0);
  const [playing, setPlaying] = useState(false);
  const audio = useMemo(() => new Audio(), []);
  useEffect(() => () => audio.pause(), []);
  useRaf(() => { setNow(audio.currentTime || 0); setPlaying(!audio.paused); });
  const peaks = useWave(tid);
  const loadList = () => api("/api/check").then(setList).catch((e) => onError(e.message));
  useEffect(() => { loadList(); pollLearn(false); }, []);
  // ほかの人の「作業中」の印を見るため、一覧をときどき読み直す
  useEffect(() => { const t = setInterval(() => api("/api/check").then(setList).catch(() => {}), 20000); return () => clearInterval(t); }, []);
  // 開いている曲に「作業中」の印を付け直す（20分で外れるので、開いているあいだは5分ごとに）・画面を出るときは外す
  const claimNow = async (id, who) => {
    if (id == null || !who) return null;
    try { return await post(`/api/check/${id}/claim`, { name: who }); } catch (e) { return null; }
  };
  const unclaim = (id, who) => { if (id != null && who) fetch(`/api/check/${id}/claim?name=${encodeURIComponent(who)}`, { method: "DELETE" }).catch(() => {}); };
  useEffect(() => {
    if (tid == null || !name) return undefined;
    const t = setInterval(() => claimNow(tid, name), 5 * 60 * 1000);
    return () => { clearInterval(t); unclaim(tid, name); };
  }, [tid, name]);
  useEffect(() => { if (initial && initial.tid != null) { setFocus(initial.focus || null); open(initial.tid, true); } }, [initial && initial.n]);
  // 学び直しの進み具合（保存すると裏で学び直す）
  const pollLearn = async (wasRunning) => {
    try {
      const st = await api("/api/learn/status");
      setLearnSt(st);
      if (st.running) setTimeout(() => pollLearn(true), 4000);
      else if (wasRunning) { loadList(); onSaved && onSaved(); }
    } catch (e) { /* 表示だけなので無視 */ }
  };
  const tempoFrom = (data) => {
    const c = data.tempo && data.tempo.checked;
    return c ? { bpm: c.bpm, downbeat: c.downbeat, meter: c.meter || 4, dirty: false }
      : { bpm: data.bpm, downbeat: data.bars && data.bars.length ? data.bars[0] : 0, meter: data.meter || 4, dirty: false };
  };
  // 拍の直しを保存したあと、解析し直しが終わるまで待って読み直す
  const waitReanalyze = async (id) => {
    for (let i = 0; i < 60; i++) {
      await new Promise((r) => setTimeout(r, 3000));
      const data = await api(`/api/check/${id}`).catch(() => null);
      if (!data) continue;
      if (data.reanalyzing !== "running") {
        setD(data); setTempo(tempoFrom(data));
        setMsg({ ok: data.reanalyzing === "done", text: data.reanalyzing === "done"
          ? `直した拍（${data.bpm} BPM）で解析し直しました。小節の区切りもこの拍に合わせています。続けて構成も学び直します`
          : `解析し直せませんでした: ${data.reanalyzing}` });
        loadList(); pollLearn(false); onSaved && onSaved();
        return;
      }
    }
  };
  // クリック音: 再生中、次の拍が 0.12 秒以内に来たら予約する
  useRaf(() => {
    if (!click || !tempo || audio.paused || !ctxRef.current) return;
    const P = 60 / tempo.bpm, t = audio.currentTime, c = ctxRef.current;
    const k0 = Math.ceil((t - tempo.downbeat) / P - 1e-6);
    if (k0 <= sched.current - 2) sched.current = k0 - 1;      // 前に戻した
    for (let k = k0; k < k0 + 2; k++) {
      const dt = tempo.downbeat + k * P - t;
      if (dt >= 0 && dt < 0.12 && k > sched.current) { beepAt(c, c.currentTime + dt, mod(k, tempo.meter) === 0); sched.current = k; }
    }
  });
  const toggleClick = () => {
    if (!ctxRef.current) ctxRef.current = new (window.AudioContext || window.webkitAudioContext)();
    ctxRef.current.resume && ctxRef.current.resume();
    sched.current = -1e9;
    setClick((c) => !c);
  };
  const setT = (f) => setTempo((x) => ({ ...f(x), dirty: true }));
  const tap = () => {
    const now_ = performance.now();
    const arr = taps.current.filter((x) => now_ - x < 2500);
    arr.push(now_); taps.current = arr;
    if (arr.length >= 4) {
      const iv = (arr[arr.length - 1] - arr[0]) / (arr.length - 1);
      setT((x) => ({ ...x, bpm: Math.round(60000 / iv * 10) / 10 }));
    }
  };
  const saveTempo = async () => {
    setBusy(true);
    try {
      await post(`/api/check/${tid}/tempo`, { bpm: tempo.bpm, downbeat: tempo.downbeat, meter: tempo.meter });
      setTempo((x) => ({ ...x, dirty: false }));
      setD((x) => ({ ...x, reanalyzing: "running" }));
      setMsg({ ok: true, text: "拍を保存しました。この拍で曲を解析し直しています（30秒〜1分）…" });
      waitReanalyze(tid);
    } catch (e) { setMsg({ ok: false, text: e.message }); }
    setBusy(false);
  };
  const resetTempo = async () => {
    setBusy(true);
    try {
      await api(`/api/check/${tid}/tempo`, { method: "DELETE" });
      setD((x) => ({ ...x, reanalyzing: "running" }));
      setMsg({ ok: true, text: "直した拍を消しました。自動の拍で解析し直しています…" });
      waitReanalyze(tid);
    } catch (e) { setMsg({ ok: false, text: e.message }); }
    setBusy(false);
  };

  const from = (data, kind) => {
    if (kind === "check" && data.check) return { sections: data.check.sections.map((s) => ({ start: s.start, label: s.label })), end: data.check.end, from: "check" };
    if (kind === "sheet" && data.sheet) return { sections: data.sheet.sections.map((s) => ({ start: s.start, label: s.label })),
      end: data.sheet.end || data.music_end || data.duration, from: "sheet" };
    return { sections: data.auto.map((s) => ({ start: s.start, label: s.label, group: s.group })),
      end: data.auto.length ? data.auto[data.auto.length - 1].end : data.duration, from: "auto" };
  };
  const [pending, setPending] = useState(null);  // 保存していない変更があるときに押した曲（もう一度押すと移動）
  const open = async (id, force) => {
    if (!force && dirty && pending !== id && id !== tid) {
      setPending(id);
      setMsg({ ok: false, text: "保存していない変更があります。もう一度その曲を押すと、変更を捨てて移動します" });
      return;
    }
    setPending(null);
    audio.pause();
    setTid(id); setD(null); setEdit(null); setMsg(null); setDirty(false); setSel(0); setTempo(null);
    if (!force) setFocus(null);
    claimNow(id, name).then((c) => {
      if (c && c.other) setMsg({ ok: false, text: `「${c.other}」さんがこの曲を直しているところかもしれません。分担が重ならないか確かめてください` });
      loadList();
    });
    try {
      const data = await api(`/api/check/${id}`);
      setD(data);
      setTempo(tempoFrom(data));
      if (data.reanalyzing === "running") waitReanalyze(id);
      setEdit(from(data, data.check ? "check" : data.sheet ? "sheet" : "auto"));
      audio.src = `/api/audio/${id}`;
    } catch (e) { onError(e.message); }
  };
  const change = (f) => { setEdit((e) => f({ ...e, sections: e.sections.map((s) => ({ ...s })) })); setDirty(true); setMsg(null); };
  const secs = edit ? edit.sections : [];
  const ends = secs.map((s, i) => (i + 1 < secs.length ? secs[i + 1].start : edit.end));
  const cur = secs.findIndex((s, i) => now >= s.start && now < ends[i]);
  const bars = d ? d.bars : [];
  const nearestBar = (t) => { let b = 0; for (let i = 0; i < bars.length; i++) if (Math.abs(bars[i] - t) < Math.abs(bars[b] - t)) b = i; return b; };
  // 自動の区切りの「信頼度」（その時刻の近くに自動の区切りがあれば）
  const autoConf = (t) => {
    if (!d) return null;
    const a = d.auto.find((x) => Math.abs(x.start - t) < 1.5);
    return a ? a.confidence : null;
  };

  const play = (t) => { audio.currentTime = Math.max(0, t); audio.play().catch(() => {}); };
  const toggle = () => (audio.paused ? audio.play().catch(() => {}) : audio.pause());
  const split = () => change((e) => {
    const t = bars.length ? bars[nearestBar(now)] : now;
    if (e.sections.some((s) => Math.abs(s.start - t) < 0.5)) return e;
    const i = e.sections.findIndex((s, k) => t >= s.start && (k + 1 >= e.sections.length || t < e.sections[k + 1].start));
    e.sections.splice(i + 1, 0, { start: t, label: i >= 0 ? e.sections[i].label : "A", group: null });
    setSel(i + 1);
    return e;
  });
  const nudge = (i, dir) => change((e) => {
    const s = e.sections[i];
    let t;
    if (bars.length) { const b = nearestBar(s.start); t = Math.abs(bars[b] - s.start) > 0.3 ? bars[b] : bars[Math.max(0, Math.min(bars.length - 1, b + dir))]; }
    else t = s.start + dir;
    const lo = i > 0 ? e.sections[i - 1].start + 0.5 : 0, hi = i + 1 < e.sections.length ? e.sections[i + 1].start - 0.5 : e.end - 0.5;
    s.start = Math.max(lo, Math.min(hi, t));
    return e;
  });
  const remove = (i) => change((e) => { if (e.sections.length > 2) e.sections.splice(i, 1); setSel(Math.max(0, i - 1)); return e; });
  // 同じ部分（自動で同じ記号）の区間にもまとめて付ける（サビが3回あれば3回ともサビに）
  const setLabel = (i, label) => change((e) => {
    const g = e.sections[i].group;
    e.sections.forEach((s, k) => { if (k === i || (sameGroup && g && s.group === g)) s.label = label; });
    return e;
  });
  const setEndHere = () => change((e) => { if (now > e.sections[e.sections.length - 1].start + 0.5) e.end = now; return e; });
  const save = async () => {
    setBusy(true);
    try {
      const r = await post(`/api/check/${tid}`, { sections: edit.sections, end: edit.end });
      const v = r.check.vs_auto;
      setMsg({ ok: true, text: `保存しました。自動の区切り ${v.auto} 個のうち ${v.kept} 個はそのまま、${v.removed} 個を直し・消し、${v.added} 個を足しました。正解に加えて裏で学び直します`, tsv: r.tsv });
      pollLearn(false);
      setDirty(false);
      setD((x) => ({ ...x, check: r.check }));
      setEdit((e) => ({ ...e, from: "check" }));
      loadList(); onSaved && onSaved();
    } catch (e) { setMsg({ ok: false, text: e.message }); }
    setBusy(false);
  };
  const relearn = async () => {
    try { await post("/api/learn", {}); pollLearn(false); }
    catch (e) { setMsg({ ok: false, text: e.message }); }
  };
  const learnText = !learnSt ? null : learnSt.running ? "学び直し中…（直した構成を正解に加えて、区切り・同じ部分・サビを学習し、全曲に反映）"
    : learnSt.error ? `学び直せませんでした: ${learnSt.error}`
    : learnSt.summary && learnSt.summary.labels_cv ? `学習済み（${learnSt.summary.n_songs}曲。1曲ずつ外した採点: 区切り ${pct(learnSt.summary.boundary_cv)}・サビ検出率 ${pct(learnSt.summary.labels_cv.chorus_recall)}・同じ部分 ${pct(learnSt.summary.labels_cv.pair_f)}）`
    : null;
  const copy = async (text) => { try { await copyText(text); setMsg((m) => ({ ...m, copied: true })); } catch (e) { onError("コピーできませんでした"); } };

  menu.current = [
    { head: "構成を確かめる" },
    { label: playing ? "❚❚ 一時停止" : "▶ 再生", sub: "スペース", onClick: toggle, disabled: !edit },
    { label: "ここで区切る", sub: "B", onClick: split, disabled: !edit },
    { label: "クリック音（拍）", sub: "C", onClick: toggleClick, disabled: !edit },
    { label: "学び直す", sub: "区切り・同じ部分・サビ", onClick: relearn, disabled: learnSt && learnSt.running },
    { sep: true },
    { label: "◀ もどる", sub: "Esc", onClick: onBack },
  ];
  useEffect(() => {
    const key = (e) => {
      if (e.target && (e.target.tagName === "INPUT" || e.target.tagName === "SELECT")) return;
      if (e.key === "Escape") { onBack(); return; }
      if (!edit) return;
      if (e.key === " ") { toggle(); e.preventDefault(); }
      else if (e.key === "b" || e.key === "B") split();
      else if (e.key === "c" || e.key === "C") toggleClick();
      else if ((e.key === "d" || e.key === "D") && tempo) setT((x) => ({ ...x, downbeat: Math.max(0, audio.currentTime) }));
      else if (e.key === "ArrowLeft") play(now - 5);
      else if (e.key === "ArrowRight") play(now + 5);
      else if (e.key === "[") nudge(sel, -1);
      else if (e.key === "]") nudge(sel, 1);
      else if (e.key === "ArrowUp") { const i = Math.max(0, sel - 1); setSel(i); play(secs[i].start - 2); e.preventDefault(); }
      else if (e.key === "ArrowDown") { const i = Math.min(secs.length - 1, sel + 1); setSel(i); play(secs[i].start - 2); e.preventDefault(); }
      else if ((e.key === "Delete" || e.key === "Backspace") && sel > 0) remove(sel);
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  });

  const songs = list ? list.songs.filter((s) => (!q || s.title.toLowerCase().includes(q.toLowerCase())) && (!onlyTodo || s.status === "auto")) : [];
  const pg = list && list.progress;
  const colorAt = (t) => { const i = secs.findIndex((s, k) => t >= s.start && t < ends[k]); return i >= 0 ? ROLE_COLOR[LABEL_ROLE[secs[i].label]] || "#888" : "#444"; };
  const dur = d ? d.duration : 1;
  const WW = 850;
  return html`<div class="screen check">
    <button class="back" style=${{ left: 36, top: 20 }} onClick=${onBack}>◀ もどる</button>
    <div class="ck-title">構成を確かめる</div>
    <div class="ck-sub">聞きながら区切りとラベルを直して保存 → 正解として学習・つなぎに使います</div>
    <div class="ck-list">
      ${pg && html`<div class="ck-progress" title="シートの構成か、ここで確かめた構成がある曲の数">
        <div class="ck-pg-t">構成あり <b>${pg.done}</b> / ${pg.total} 曲${pg.left ? html`（あと <b>${pg.left}</b> 曲）` : "（ぜんぶ埋まりました！）"}</div>
        <div class="ck-pg-bar"><i style=${{ width: `${pg.total ? (100 * pg.done) / pg.total : 0}%` }}></i></div></div>`}
      ${name ? html`<div class="ck-me">あなた: <b>${name}</b> <button class="mini" onClick=${() => { unclaim(tid, name); setName(""); }}>変える</button></div>`
        : html`<div class="ck-me ask"><span>みんなで分担するときは名前を入れてください（開いた曲に「作業中」と出ます）</span>
          <input class="ck-q" placeholder="名前" value=${nameIn} maxlength="20" onInput=${(e) => setNameIn(e.target.value)}
            onKeyDown=${(e) => { e.stopPropagation(); if (e.key === "Enter" && nameIn.trim()) { setName(nameIn.trim()); claimNow(tid, nameIn.trim()).then(loadList); } }} />
          <button class="mini" disabled=${!nameIn.trim()} onClick=${() => { setName(nameIn.trim()); claimNow(tid, nameIn.trim()).then(loadList); }}>決める</button></div>`}
      <div class="ck-filter">
        <button class=${`mini${!onlyTodo ? " on" : ""}`} onClick=${() => setOnlyTodo(false)}>すべて</button>
        <button class=${`mini${onlyTodo ? " on" : ""}`} onClick=${() => setOnlyTodo(true)}>未入力だけ${pg ? `（${pg.left}）` : ""}</button>
      </div>
      <input class="ck-q" placeholder="曲名でさがす" value=${q} onInput=${(e) => setQ(e.target.value)} />
      <div class="ck-items">
        ${!list ? html`<div class="ck-empty">読み込み中…</div>` : songs.map((s) => html`<button key=${s.id}
            class=${`ck-item${s.id === tid ? " on" : ""}`} onClick=${() => open(s.id)}>
          <span class="t">${s.title}</span>
          ${s.claim && html`<span class=${`ck-claim${s.claim.name === name ? " me" : ""}`}>${s.claim.name === name ? "✋ あなたが作業中" : `🔒 ${s.claim.name} さんが作業中（${s.claim.minutes} 分前から）`}</span>`}
          <span class="b"><i style=${{ background: CHECK_BADGE[s.status][1] }}>${CHECK_BADGE[s.status][0]}</i>
            ${s.status === "auto" && html`<em title="自動の判定が迷っている所が多いほど、直したときに学習がよく伸びます">学習への効き目 ${pct(s.learn_value)}</em>`}
            ${s.status === "auto" && s.unsure > 0 && html`<em>自信のない区切り ${s.unsure}</em>`}
            ${Object.keys(s.flags || {}).length > 0 && s.status !== "check" && html`<em class="flag">👎 ${Object.keys(s.flags).map((k) => list.reasons[k]).join("・")}</em>`}
            ${s.status === "check" && s.vs_auto && html`<em>自動のまま ${s.vs_auto.kept}/${s.vs_auto.auto}</em>`}
            ${s.tempo_checked && html`<em>拍 直し済み</em>`}</span>
        </button>`)}
      </div>
    </div>
    ${!tid ? html`<div class="ck-hint">左から曲を選んでください。上の方が「確かめた方がよい曲」です<br />（「微妙」で拍・区切りのずれと言われた曲 → 直すと学習がいちばん伸びる曲（自動の判定が迷っている曲）の順）</div>`
      : !edit ? html`<div class="ck-hint">読み込み中…</div>` : html`<div class="ck-main">
      <div class="ck-head"><b>${d.title}</b><span>${d.bpm} BPM・${fmt(dur)}</span>
        <span class="ck-from">元にした構成:
          ${["auto", "sheet", "check"].map((k) => html`<button key=${k} class=${`mini${edit.from === k ? " on" : ""}`}
            disabled=${(k === "sheet" && !d.sheet) || (k === "check" && !d.check)}
            onClick=${() => { setEdit(from(d, k)); setDirty(k !== (d.check ? "check" : "")); setSel(0); setMsg(null); }}>${{ auto: "自動", sheet: "シート", check: "確かめたもの" }[k]}</button>`)}
        </span></div>
      <${Wave} peaks=${peaks} width=${WW} height=${96} duration=${dur} colorAt=${colorAt} progress=${now} onSeek=${play}
        markers=${secs.slice(1).map((s, i) => ({ t: s.start, color: i + 1 === sel ? "#ffe600" : "#fff" }))} />
      <div class="ck-blocks" style=${{ width: WW }}>
        ${secs.map((s, i) => html`<div key=${i} class=${`ck-blk${i === sel ? " sel" : ""}${i === cur ? " now" : ""}`}
            style=${{ left: (s.start / dur) * WW, width: Math.max(2, ((ends[i] - s.start) / dur) * WW), background: ROLE_COLOR[LABEL_ROLE[s.label]] || "#888" }}
            onClick=${() => { setSel(i); play(s.start - 2); }} title=${`${s.label} ${fmt1(s.start)}`}>${s.label}</div>`)}
      </div>
      <div class="ck-ctrl">
        <button class="ck-play" onClick=${toggle}>${playing ? "❚❚" : "▶"}</button>
        <button class="mini" onClick=${() => play(now - 5)}>−5秒</button>
        <button class="mini" onClick=${() => play(now + 5)}>＋5秒</button>
        <button class="mini strong" onClick=${split}>ここで区切る（B）</button>
        <span class="ck-now">${fmt1(now)} / ${fmt(dur)}${cur >= 0 ? `・今: ${secs[cur].label}` : ""}</span>
        <span class="ck-keys">スペース 再生　↑↓ 区間を移動して頭から　[ ] 区切りを1小節ずらす　Delete 区切りを消す　C クリック音　D 今を小節頭に</span>
      </div>
      ${tempo && html`<div class=${`ck-tempo${focus === "beat" ? " focus" : ""}`}>
        <span class="lbl">拍</span>
        <button class=${`mini${click ? " on" : ""}`} onClick=${toggleClick} title="再生中、拍でクリック音（小節頭は高い音）">${click ? "🔔 クリック音 ON" : "🔕 クリック音"}</button>
        <input class="bpm" type="number" step="0.01" min="40" max="260" value=${tempo.bpm}
          onChange=${(e) => { const v = parseFloat(e.target.value); if (v > 0) setT((x) => ({ ...x, bpm: v })); }} /><span>BPM</span>
        <button class="mini" onClick=${() => setT((x) => ({ ...x, bpm: Math.round(x.bpm * 2 * 100) / 100 }))}>×2</button>
        <button class="mini" onClick=${() => setT((x) => ({ ...x, bpm: Math.round(x.bpm / 2 * 100) / 100 }))}>÷2</button>
        <button class="mini" onClick=${tap} title="拍に合わせて4回以上押すと BPM になります">タップ</button>
        <span class="sep"></span>
        <span>小節頭</span>
        <button class="mini" title="1拍前を小節頭に" onClick=${() => setT((x) => ({ ...x, downbeat: Math.max(0, x.downbeat - 60 / x.bpm) }))}>◀1拍</button>
        <button class="mini" title="1拍後を小節頭に" onClick=${() => setT((x) => ({ ...x, downbeat: x.downbeat + 60 / x.bpm }))}>1拍▶</button>
        <button class="mini" title="拍を少し早く" onClick=${() => setT((x) => ({ ...x, downbeat: Math.max(0, x.downbeat - 0.01) }))}>−10ms</button>
        <button class="mini" title="拍を少し遅く" onClick=${() => setT((x) => ({ ...x, downbeat: x.downbeat + 0.01 }))}>＋10ms</button>
        <button class="mini" title="小節の1拍目で押す（D）" onClick=${() => setT((x) => ({ ...x, downbeat: Math.max(0, audio.currentTime) }))}>今を小節頭に</button>
        <span class="sep"></span>
        ${d.reanalyzing === "running" ? html`<span class="busy">解析し直し中…</span>`
          : html`<button class="mini strong" disabled=${busy || !tempo.dirty} onClick=${saveTempo} title="この拍で曲を解析し直します。以後もこの拍を使います">この拍で保存</button>`}
        ${d.tempo && d.tempo.checked && d.reanalyzing !== "running" && html`<button class="mini" disabled=${busy} onClick=${resetTempo}>自動に戻す</button>`}
        <span class="tinfo">${d.tempo && d.tempo.source === "manual" ? "直した拍で解析済み" : `自動: ${d.bpm} BPM${d.tempo && d.tempo.stable === false ? "（テンポが揺れる曲として拍を追従）" : ""}`}</span>
        ${focus === "beat" && html`<span class="hint">「拍がずれた」と評価された曲です。クリック音を鳴らして聞き、ずれていたら BPM と小節頭を直して保存してください</span>`}
      </div>`}
      ${focus === "section" && html`<div class="ck-focus">「区切りがずれてる」と評価された曲です。区切りとラベルを直して「これで合ってる（保存）」を押すと、正解として学習に使います</div>`}
      ${focus === "self" && html`<div class="ck-focus">再生しながら聞いて、サビやAメロの位置がずれていたら、区切り（線）を動かしたりラベルを付け直したりして「これで合ってる（保存）」を押してください。直した構成は、次のつなぎから使われ、学習にも加わります</div>`}
      <div class="ck-rows">
        ${secs.map((s, i) => {
          const c = edit.from === "auto" && i > 0 ? autoConf(s.start) : null;
          return html`<div key=${i} class=${`ck-row${i === sel ? " sel" : ""}${i === cur ? " now" : ""}`} onClick=${() => setSel(i)}>
            <span class="n">${i + 1}</span>
            <button class="mini" title="2秒前から聞く" onClick=${(e) => { e.stopPropagation(); setSel(i); play(s.start - 2); }}>▶</button>
            <span class="tm">${fmt1(s.start)}</span>
            ${i > 0 ? html`<button class="mini" title="1小節前へ（[）" onClick=${(e) => { e.stopPropagation(); setSel(i); nudge(i, -1); }}>◀</button>
              <button class="mini" title="1小節後へ（]）" onClick=${(e) => { e.stopPropagation(); setSel(i); nudge(i, 1); }}>▶</button>` : html`<span class="pad"></span>`}
            <select value=${s.label} onChange=${(e) => setLabel(i, e.target.value)} onClick=${(e) => e.stopPropagation()}>
              ${d.labels.map((l) => html`<option key=${l} value=${l}>${l}</option>`)}</select>
            ${s.group ? html`<span class="grp" title="自動で「同じ部分」と判断した区間には同じ記号が付きます">${s.group}</span>` : html`<span class="grp none"></span>`}
            <span class="len">${Math.round(ends[i] - s.start)}秒</span>
            ${c != null && html`<span class=${`conf${c < 0.5 ? " low" : ""}`}>${c < 0.5 ? "自信なし" : "自信あり"} ${pct(c)}</span>`}
            ${i > 0 && html`<button class="mini del" title="この区切りを消す（前の区間とつなげる）" onClick=${(e) => { e.stopPropagation(); remove(i); }}>消す</button>`}
          </div>`;
        })}
        <div class="ck-row end"><span class="n"></span><button class="mini" onClick=${() => play(edit.end - 5)}>▶</button>
          <span class="tm">${fmt1(edit.end)}</span><span class="lbl">終了</span>
          <button class="mini" onClick=${setEndHere}>今の位置を終了にする</button></div>
      </div>
      <div class="ck-foot">
        ${msg && html`<span class=${msg.ok ? "ok" : "ng"}>${msg.text}</span>`}
        ${msg && msg.tsv && html`<button class="mini" onClick=${() => copy(msg.tsv)}>${msg.copied ? "コピーしました" : "シートに貼る形でコピー"}</button>`}
        ${learnText && html`<span class=${`learn${learnSt && learnSt.running ? " run" : ""}`}>${learnText}</span>`}
        <label class="chk" title="ラベルを直すとき、自動で同じ部分（同じ記号）と判断した区間にもまとめて付けます">
          <input type="checkbox" checked=${sameGroup} onChange=${(e) => setSameGroup(e.target.checked)} />同じ部分にまとめて付ける</label>
        <button class="mini" disabled=${learnSt && learnSt.running} onClick=${relearn}>学び直す</button>
        <button class="mini" onClick=${() => setShowHist(true)}>学習の記録</button>
        <button class="send" disabled=${busy || (!dirty && edit.from === "check")} onClick=${save}>${busy ? "保存中…" : dirty || edit.from !== "check" ? "これで合ってる（保存）" : "保存済み"}</button>
      </div>
    </div>`}
    ${showHist && html`<${HistoryPanel} onClose=${() => setShowHist(false)} />`}
  </div>`;
}

// ---------------------------------------------------------------- 全体
// ---------------------------------------------------------------- ジャンルをまたぐ（橋を探す・セットを組む・登録した橋）
// 仕様書 7A 章。候補を試聴 → 良ければ評価を付けて「橋」として登録 → 登録した橋を境目に使って、ジャンルのブロックを並べる
const KIND_JA = { tempo: "テンポ", key: "キー", groove: "ノリ" };
const BLOCK_COLOR = ["#00b2ff", "#00ff4d", "#ff3df2", "#ffe600", "#ff7a59", "#b07cff"];
const genreColor = (g) => `hsl(${hashHue(g)},70%,62%)`;

function GenreChips({ genres, small }) {
  if (!genres || !genres.length) return html`<span class="bx-nog">ジャンルなし</span>`;
  return genres.map((g) => html`<i key=${g} class=${`bx-g${small ? " s" : ""}`} style=${{ background: genreColor(g) }}>${g}</i>`);
}

// ジャンルを選ぶ: 選んだもの（× で外す）・おすすめ（押すと入る。理由つき）・自由に書く
const SUGGEST_ICON = { tag: "🏷", artist: "👤", sound: "🎧", common: "" };
function GenrePicker({ value, onChange, suggest = [], known = [], autoFocus, onEnter }) {
  const [text, setText] = useState("");
  const add = (g) => { g = (g || "").trim(); if (g && !value.includes(g)) onChange([...value, g]); setText(""); };
  const rest = suggest.filter((x) => !value.includes(x.genre));
  return html`<div class="gp" onClick=${(e) => e.stopPropagation()}>
    <div class="gp-sel">
      ${value.map((g) => html`<span key=${g} class="bx-g gp-on" style=${{ background: genreColor(g) }}>${g}
        <button title="外す" onClick=${() => onChange(value.filter((x) => x !== g))}>×</button></span>`)}
      <input class="bx-gin" autoFocus=${autoFocus} list="gp-known" value=${text} placeholder=${value.length ? "＋ ほかのジャンル" : "ジャンルを書く（例: Rock）"}
        onInput=${(e) => setText(e.target.value)}
        onKeyDown=${(e) => { if (e.key === "Enter") { e.preventDefault(); if (text.trim()) add(text); else if (onEnter) onEnter(); } }} />
      <datalist id="gp-known">${known.map((g) => html`<option key=${g} value=${g} />`)}</datalist>
    </div>
    ${rest.length > 0 && html`<div class="gp-sug"><span class="gp-h">おすすめ</span>
      ${rest.map((x) => html`<button key=${x.genre} class="gp-s" onClick=${() => add(x.genre)}
          title=${x.examples && x.examples.length ? `${x.why}: ${x.examples.join("・")}` : x.why}>
        <b style=${{ color: genreColor(x.genre) }}>＋ ${x.genre}</b><em>${SUGGEST_ICON[x.from] || ""} ${x.from === "sound" && x.examples.length ? `音が近い: ${x.examples[0]}` : x.why}</em></button>`)}
    </div>`}
  </div>`;
}

function GenreEdit({ track, known, onSaved, onError }) {
  const [edit, setEdit] = useState(null);
  const [sug, setSug] = useState([]);
  const open = (e) => {
    e.stopPropagation();
    setEdit([...(track.genres || [])]);
    api(`/api/tracks/${track.id}/genre_suggest`).then((r) => setSug(r.items)).catch(() => setSug([]));
  };
  const save = async () => {
    try {
      const r = await post(`/api/tracks/${track.id}/genres`, { genres: edit });
      setEdit(null);
      onSaved(r);
    } catch (e) { onError(e.message); }
  };
  if (edit == null) return html`<span class="bx-ge"><${GenreChips} genres=${track.genres} small />
    <button class="bx-pen" title="ジャンルを直す（おすすめも出ます）" onClick=${open}>✎</button></span>`;
  return html`<span class="bx-ge edit" onClick=${(e) => e.stopPropagation()}>
    <${GenrePicker} value=${edit} onChange=${setEdit} suggest=${sug} known=${known} autoFocus onEnter=${save} />
    <span class="gp-btns"><button class="mini strong" onClick=${save}>保存</button><button class="mini" onClick=${() => setEdit(null)}>やめる</button>
      ${track.genres_from === "screen" && html`<button class="mini" title="シート・取り込み時のジャンルに戻す" onClick=${() => { setEdit([]); }}>空にする</button>`}</span>
  </span>`;
}

function Stars({ value, onChange }) {
  return html`<span class="bx-stars">${[1, 2, 3, 4, 5].map((n) => html`<button key=${n} class=${n <= (value || 0) ? "on" : ""}
    title=${["", "合わない", "いまいち", "ふつう", "良い", "とても良い"][n]} onClick=${() => onChange(n)}>★</button>`)}</span>`;
}

// 2曲のつなぎを試聴する（つなぎ目の前後だけ）。登録した橋なら登録した位置で鳴る（サーバの計画が使う）
function usePairPreview(onError) {
  const cur = useRef(null);
  const [playing, setPlaying] = useState(null);
  const stop = () => { if (cur.current) cur.current.stop(); cur.current = null; setPlaying(null); };
  useEffect(() => stop, []);
  const planOf = (a, b) => post("/api/plan", { songs: [a, b], min_sec: 60, chorus_grace: 15, use_sheet: false, match_bpm: true, match_key: true });
  const play = async (a, b, key) => {
    if (playing === key) return stop();
    stop();
    setPlaying(`${key}:load`);
    try {
      await audioContext().resume();
      const p = await planOf(a, b);
      const pl = new MixPlayer(withStyles(p, ["auto"]));
      cur.current = pl;
      await pl.load();
      if (cur.current !== pl) return;
      setPlaying(key);
      pl.onend = () => cur.current === pl && setPlaying(null);
      await pl.preview(0, 10, 14);
    } catch (e) { setPlaying(null); onError(e.message); }
  };
  return { play, stop, playing, planOf };
}

// 追加した曲にジャンルが無いとき: おすすめから選んでもらう（何曲かあれば順番に）
function GenreAsk({ jobs, onDone, onError }) {
  const j = jobs[0];
  const [val, setVal] = useState([]);
  const [busy, setBusy] = useState(false);
  useEffect(() => setVal([]), [j && j.id]);
  if (!j) return null;
  const save = async () => {
    if (!val.length) return;
    setBusy(true);
    try { await post(`/api/tracks/${j.track_id}/genres`, { genres: val }); onDone(j, true); }
    catch (e) { onError(e.message); }
    setBusy(false);
  };
  return html`<div class="gask" onClick=${(e) => e.stopPropagation()}>
    <div class="gask-h">「${j.title}」のジャンルは？${jobs.length > 1 ? html`<em>ほか ${jobs.length - 1} 曲</em>` : ""}</div>
    <${GenrePicker} value=${val} onChange=${setVal} suggest=${j.genre_suggest} onEnter=${save} />
    <div class="gask-b"><button class="mini" onClick=${() => onDone(j, false)}>あとで</button>
      <button class="mini strong" disabled=${!val.length || busy} onClick=${save}>${busy ? "…" : "付ける"}</button></div>
  </div>`;
}

function BridgeScreen({ tracks, onBack, onError, onTracksChanged, onUseSet, init }) {
  const menu = useMenu();
  const [tab, setTab] = useState(init && init.tab || "find");
  const [info, setInfo] = useState(null);               // 登録した橋・重み・ジャンルの曲数
  const reloadInfo = () => api("/api/bridges/list").then(setInfo).catch((e) => onError(e.message));
  useEffect(() => { reloadInfo(); }, []);
  const byId = useMemo(() => new Map(tracks.map((t) => [t.id, t])), [tracks]);
  const ok = tracks.filter(usable);
  const known = (info ? info.genres.map((g) => g.genre) : []);
  const pv = usePairPreview(onError);
  useEffect(() => pv.stop, [tab]);

  // ---- 橋を探す
  const [gf, setGf] = useState("");
  const [q, setQ] = useState("");
  const [fromId, setFromId] = useState(init && init.from || null);
  const [toGenre, setToGenre] = useState("");
  const [cands, setCands] = useState(null);
  const [rate, setRate] = useState(null);               // {to, rating, memo, saving}
  const [manualTo, setManualTo] = useState("");
  const loadCands = () => {
    if (!fromId) return;
    setCands(null);
    api(`/api/bridges?from=${fromId}&limit=12${toGenre ? `&to_genre=${encodeURIComponent(toGenre)}` : ""}`)
      .then(setCands).catch((e) => { setCands({ items: [], error: e.message }); });
  };
  useEffect(() => { setRate(null); loadCands(); }, [fromId, toGenre]);
  const list = ok.filter((t) => (!gf || (t.genres || []).includes(gf)) && (!q || t.title.toLowerCase().includes(q.toLowerCase())));

  const register = async (to, rating, memo, source) => {
    setRate((r) => r && { ...r, saving: true });
    try {
      // 試聴したのと同じつなぎ位置で登録する（セットでもこの位置でつなぐ）
      const p = await pv.planOf(fromId, to);
      const t = p.transitions[0] || {};
      await post("/api/bridges", { from: fromId, to, out: t.out, in: t.in, rating, memo, source });
      setRate(null);
      reloadInfo();
      loadCands();
    } catch (e) { onError(e.message); setRate((r) => r && { ...r, saving: false }); }
  };
  const remove = async (id) => {
    try { await api(`/api/bridges/${id}`, { method: "DELETE" }); reloadInfo(); loadCands(); } catch (e) { onError(e.message); }
  };
  const candRow = (c, manual) => {
    const t = byId.get(c.id);
    const key = `c${c.id}`;
    const pl = pv.playing && pv.playing.startsWith(key);
    return html`<div key=${key} class=${`bx-c${c.registered ? " reg" : ""}`}>
      <${Jacket} track=${t} size=${54} />
      <div class="bx-cm">
        <div class="bx-ct"><b>${c.title}</b><${GenreChips} genres=${c.genres} small />
          ${c.registered && html`<span class="bx-regtag">登録した橋 ${"★".repeat(c.registered.rating || 0)}</span>`}
          ${manual && html`<span class="bx-regtag man">自分で選んだ曲</span>`}</div>
        <div class="bx-cw">${(c.kinds || []).map((k) => html`<i key=${k} class="bx-k">${KIND_JA[k]}</i>`)}
          <span>${c.why.length ? c.why.join(" / ") : "共通点は少なめ"}</span>
          ${c.registered && c.registered.memo && html`<em>「${c.registered.memo}」</em>`}</div>
      </div>
      <div class="bx-sc" title="テンポ・キー・ノリの近さ（評価から学んだ重みで合計）">${pct(c.score)}</div>
      <button class=${`mini${pl ? " on" : ""}`} onClick=${() => pv.play(fromId, c.id, key)}>
        ${pv.playing === `${key}:load` ? "読み込み中…" : pl ? "■ 止める" : "▶ 試聴"}</button>
      <button class="mini strong" onClick=${() => setRate(rate && rate.to === c.id ? null
        : { to: c.id, rating: c.registered ? c.registered.rating : 4, memo: c.registered ? c.registered.memo : "", source: manual ? "manual" : "auto" })}>
        ${c.registered ? "評価を直す" : "★ 登録"}</button>
      ${rate && rate.to === c.id && html`<div class="bx-rate">
        <span>このつなぎは？</span><${Stars} value=${rate.rating} onChange=${(n) => setRate((r) => ({ ...r, rating: n }))} />
        <input class="bx-memo" placeholder="メモ（例: サビ終わりでカットが気持ちいい）" value=${rate.memo} maxLength="200"
          onInput=${(e) => { const v = e.target.value; setRate((r) => ({ ...r, memo: v })); }} />
        <button class="mini strong" disabled=${rate.saving} onClick=${() => register(c.id, rate.rating, rate.memo, rate.source)}>
          ${rate.saving ? "登録中…" : "登録する"}</button>
        ${c.registered && html`<button class="mini" onClick=${() => remove(c.registered.id)}>登録をやめる</button>`}
      </div>`}
    </div>`;
  };
  const [manual, setManual] = useState(null);
  useEffect(() => {
    setManual(null);
    if (!manualTo || !fromId) return;
    // 候補に出ない曲（同じジャンル・点数が低い）も、自分で2曲を選んで橋にできる
    api(`/api/bridges?from=${fromId}&limit=1000&all=1`)
      .then((r) => setManual(r.items.find((x) => x.id === +manualTo) || null)).catch((e) => onError(e.message));
  }, [manualTo, fromId]);

  const from = fromId && byId.get(fromId);
  const findTab = html`
    <div class="bx-list">
      <div class="bx-gf">
        <button class=${`mini${!gf ? " on" : ""}`} onClick=${() => setGf("")}>すべて</button>
        ${(info ? info.genres : []).map((g) => html`<button key=${g.genre} class=${`mini${gf === g.genre ? " on" : ""}`}
          onClick=${() => setGf(gf === g.genre ? "" : g.genre)}>${g.genre} ${g.n}</button>`)}
      </div>
      <input class="ck-q" placeholder="曲名でさがす" value=${q} onInput=${(e) => setQ(e.target.value)} />
      <div class="ck-items">
        ${list.length === 0 && html`<div class="ck-empty">曲がありません</div>`}
        ${list.map((t) => html`<div key=${t.id} class=${`ck-item bx-item${t.id === fromId ? " on" : ""}`} onClick=${() => setFromId(t.id)}>
          <span class="t">${t.title}</span>
          <span class="b"><${GenreEdit} track=${t} known=${known} onError=${onError}
            onSaved=${() => { onTracksChanged(); reloadInfo(); if (fromId) loadCands(); }} /></span>
        </div>`)}
      </div>
    </div>
    ${!from ? html`<div class="ck-hint">左から「出る曲」を選ぶと、別のジャンルへ移れる曲（橋の候補）が出ます。<br />
      試聴して良ければ ★ を付けて登録 → 「セットを組む」で、ジャンルの境目に使います。<br />
      <span class="bx-tip">ジャンルは ✎ で付けられます（自由に書けます。例: Rock・アイドル・EDM）</span></div>`
    : html`<div class="bx-main">
      <div class="bx-head"><${Jacket} track=${from} size=${64} />
        <div><b>${from.title}</b><div class="bx-hs"><${GenreChips} genres=${from.genres} />
          <span>${Math.round(from.bpm || 0)} BPM・${from.camelot || "-"}${cands && cands.from && cands.from.groove_name ? `・${cands.from.groove_name}` : ""}</span></div></div>
        <div class="bx-tg"><span>移る先:</span>
          <button class=${`mini${!toGenre ? " on" : ""}`} onClick=${() => setToGenre("")}>別のジャンルすべて</button>
          ${(info ? info.genres : []).filter((g) => !(from.genres || []).includes(g.genre)).slice(0, 8).map((g) => html`<button key=${g.genre}
            class=${`mini${toGenre === g.genre ? " on" : ""}`} onClick=${() => setToGenre(toGenre === g.genre ? "" : g.genre)}>${g.genre}</button>`)}
        </div>
      </div>
      <div class="bx-cands">
        ${!cands ? html`<div class="ck-empty">候補を計算しています…</div>`
          : cands.error ? html`<div class="ck-empty">${cands.error}</div>`
          : cands.items.length === 0 ? html`<div class="ck-empty">${(from.genres || []).length === 0
            ? "この曲にジャンルが付いていません。✎ でジャンルを付けてください" : "別のジャンルの曲がありません。ほかの曲にジャンルを付けてください"}</div>`
          : cands.items.map((c) => candRow(c, false))}
        ${manual && !(cands && cands.items.some((x) => x.id === manual.id)) && candRow(manual, true)}
      </div>
      <div class="bx-man"><span>候補に無い曲と組む:</span>
        <select value=${manualTo} onChange=${(e) => setManualTo(e.target.value)}>
          <option value="">曲を選ぶ…</option>
          ${ok.filter((t) => t.id !== fromId).map((t) => html`<option key=${t.id} value=${t.id}>${t.title}${(t.genres || []).length ? `（${t.genres.join("・")}）` : ""}</option>`)}
        </select></div>
    </div>`}`;

  // ---- セットを組む
  const [blocks, setBlocks] = useState(() => {
    try { const b = JSON.parse(localStorage.getItem("autodj.setblocks")); if (Array.isArray(b) && b.length) return b; } catch (e) { /* なし */ }
    return [{ genre: "", n: 4 }, { genre: "", n: 4 }];
  });
  useEffect(() => { try { localStorage.setItem("autodj.setblocks", JSON.stringify(blocks)); } catch (e) { /* なし */ } }, [blocks]);
  useEffect(() => {   // ジャンルが空のブロックに、曲の多いジャンルを入れておく
    if (!info || !blocks.some((b) => !b.genre)) return;
    const gs = info.genres.map((g) => g.genre);
    setBlocks(blocks.map((b, i) => (b.genre ? b : { ...b, genre: gs.find((g) => !blocks.some((x) => x.genre === g)) || gs[i] || "" })));
  }, [info]);
  const [start, setStart] = useState("");
  const [built, setBuilt] = useState(null);
  const [busy, setBusy] = useState(false);
  const setBlock = (i, v) => { setBlocks(blocks.map((b, k) => (k === i ? { ...b, ...v } : b))); setBuilt(null); };
  const build = async () => {
    setBusy(true);
    try {
      setBuilt(await post("/api/set", { blocks, start: start ? +start : null }));
    } catch (e) { onError(e.message); }
    setBusy(false);
  };
  const g0 = blocks[0] && blocks[0].genre;
  const setView = html`
    <div class="bx-blocks">
      <div class="bx-sh">ブロック（上から順にかけます）</div>
      ${blocks.map((b, i) => html`<div key=${i} class="bx-blk" style=${{ borderColor: BLOCK_COLOR[i % BLOCK_COLOR.length] }}>
        <span class="bx-bn" style=${{ background: BLOCK_COLOR[i % BLOCK_COLOR.length] }}>${i + 1}</span>
        <select value=${b.genre} onChange=${(e) => setBlock(i, { genre: e.target.value })}>
          <option value="">ジャンル…</option>
          ${(info ? info.genres : []).map((g) => html`<option key=${g.genre} value=${g.genre}>${g.genre}（${g.n}曲）</option>`)}
        </select>
        <span class="bx-n"><button class="mini" onClick=${() => setBlock(i, { n: Math.max(1, b.n - 1) })}>−</button>
          <b>${b.n}</b> 曲<button class="mini" onClick=${() => setBlock(i, { n: Math.min(15, b.n + 1) })}>＋</button></span>
        ${blocks.length > 1 && html`<button class="mini" title="このブロックを消す" onClick=${() => { setBlocks(blocks.filter((_, k) => k !== i)); setBuilt(null); }}>×</button>`}
        ${i < blocks.length - 1 && html`<div class="bx-arrow">↓ 橋</div>`}
      </div>`)}
      ${blocks.length < 6 && html`<button class="mini" onClick=${() => { setBlocks([...blocks, { genre: "", n: 3 }]); setBuilt(null); }}>＋ ブロックを足す</button>`}
      <div class="bx-sh">最初の曲（任意）</div>
      <select class="bx-start" value=${start} onChange=${(e) => { setStart(e.target.value); setBuilt(null); }}>
        <option value="">おまかせ</option>
        ${ok.filter((t) => g0 && (t.genres || []).includes(g0)).map((t) => html`<option key=${t.id} value=${t.id}>${t.title}</option>`)}
      </select>
      <button class="mini strong bx-build" disabled=${busy || blocks.some((b) => !b.genre)} onClick=${build}>${busy ? "組んでいます…" : "セットを組む"}</button>
      <div class="bx-note">境目には、登録した橋（★2 以上・評価の高い順）を使います。無いところは候補の1位を使います。<br />
        ブロックの中は「つながりやすい順」で選びます。</div>
    </div>
    <div class="bx-set">
      ${!built ? html`<div class="ck-empty bx-empty">左でジャンルと曲数を決めて「セットを組む」を押してください<br />
        例: J-pop 4 曲 → 橋 → Rock 3 曲 → 橋 → Funk 3 曲</div>` : html`
        <div class="bx-sl">
          ${built.songs.map((s, k) => {
            const t = byId.get(s.id);
            const br = built.bridges.find((b) => b.at === k);
            return html`<div key=${k}>
              <div class="bx-si" style=${{ borderLeftColor: BLOCK_COLOR[s.block % BLOCK_COLOR.length] }}>
                <span class="bx-no">${k + 1}</span><${Jacket} track=${t} size=${40} />
                <b>${s.title}</b><${GenreChips} genres=${s.genres} small />
                ${s.role === "start" && html`<span class="bx-role">最初の曲</span>`}
              </div>
              ${br && html`<div class=${`bx-br${br.registered ? " reg" : ""}`}>
                <span class="bx-bl">${br.registered ? `🌉 登録した橋 ${"★".repeat(br.rating || 0)}` : "🌉 候補の1位（未登録）"}</span>
                ${(br.kinds || []).map((x) => html`<i key=${x} class="bx-k">${KIND_JA[x]}</i>`)}
                <span class="bx-bw">${br.why.join(" / ") || "共通点は少なめ"}${br.memo ? `「${br.memo}」` : ""}</span>
                <button class=${`mini${pv.playing && pv.playing.startsWith(`s${k}`) ? " on" : ""}`}
                  onClick=${() => pv.play(br.from_id, br.to_id, `s${k}`)}>${pv.playing === `s${k}:load` ? "読み込み中…" : pv.playing === `s${k}` ? "■" : "▶ 試聴"}</button>
                ${!br.registered && html`<button class="mini" onClick=${() => { setTab("find"); setFromId(br.from_id); setManualTo(String(br.to_id)); }}>評価して登録へ</button>`}
              </div>`}
            </div>`;
          })}
        </div>
        ${built.warnings.length > 0 && html`<div class="bx-warn">${built.warnings.map((w, i) => html`<div key=${i}>⚠ ${w}</div>`)}</div>`}
        <div class="bx-go">
          <span>${built.songs.length} 曲・橋 ${built.bridges.length} 本（登録済み ${built.bridges.filter((b) => b.registered).length}）</span>
          <button class="mini" onClick=${build}>組み直す</button>
          <button class="next bx-next" onClick=${() => { pv.stop(); onUseSet(built.songs.map((s) => byId.get(s.id)).filter(Boolean)); }}>
            繋ぎ方へ <${Tri} size=${36} color="#ffe600" stroke=${4} /></button>
        </div>`}
    </div>`;

  // ---- 登録した橋
  const m = info && info.model;
  const listTab = html`<div class="bx-reg">
    <div class="bx-model">${m && (m.source === "learned"
      ? html`<b>評価 ${m.n_rated} 件から学んだ重み</b>`
      : html`<b>初期の重み</b><span>（評価が 3 件たまると、評価から学び直します。いま ${m.n_rated} 件）</span>`)}
      ${m && ["tempo", "key", "groove"].map((k) => html`<span key=${k} class="bx-w"><i>${KIND_JA[k]}</i>
        <span class="bar"><span style=${{ width: `${m.weights[k] * 100}%` }}></span></span>${pct(m.weights[k])}</span>`)}
    </div>
    ${!info ? html`<div class="ck-empty">読み込み中…</div>` : info.bridges.length === 0
      ? html`<div class="ck-empty bx-empty">まだ橋がありません。「橋を探す」で候補を試聴して、★ を付けて登録してください</div>`
      : html`<div class="bx-rl">${info.bridges.map((b) => {
        const key = `r${b.id}`;
        return html`<div key=${b.id} class="bx-r">
          <${Jacket} track=${byId.get(b.from_id)} size=${44} /><div class="bx-rt"><b>${b.from_title}</b><${GenreChips} genres=${b.from_genres} small /></div>
          <span class="bx-ra">→</span>
          <${Jacket} track=${byId.get(b.to_id)} size=${44} /><div class="bx-rt"><b>${b.to_title}</b><${GenreChips} genres=${b.to_genres} small /></div>
          <span class="bx-rs">${"★".repeat(b.rating || 0)}<span class="dim">${"★".repeat(5 - (b.rating || 0))}</span></span>
          <span class="bx-rk">${b.kinds.map((x) => html`<i key=${x} class="bx-k">${KIND_JA[x]}</i>`)}</span>
          <span class="bx-rm">${b.memo}</span>
          <button class=${`mini${pv.playing && pv.playing.startsWith(key) ? " on" : ""}`} onClick=${() => pv.play(b.from_id, b.to_id, key)}>
            ${pv.playing === `${key}:load` ? "…" : pv.playing === key ? "■" : "▶"}</button>
          <button class="mini" onClick=${() => { setTab("find"); setFromId(b.from_id); setToGenre(""); }}>直す</button>
          <button class="mini" onClick=${() => remove(b.id)}>消す</button>
        </div>`;
      })}</div>`}
  </div>`;

  menu.current = [
    { head: "ジャンルをまたぐ" },
    { label: "橋を探す", onClick: () => setTab("find") },
    { label: "セットを組む", onClick: () => setTab("set") },
    { label: "登録した橋", onClick: () => setTab("list"), sub: info ? `${info.bridges.length} 本` : "" },
    { sep: true },
    { label: "◀ もどる", onClick: onBack },
  ];
  return html`<div class="screen check bx">
    <button class="back" style=${{ left: 36, top: 20 }} onClick=${() => { pv.stop(); onBack(); }}>◀ もどる</button>
    <div class="ck-title">ジャンルをまたぐ</div>
    <div class="ck-sub">別のジャンルへ移れる「橋」を見つけて登録し、ジャンルのブロックをつないだセットを組みます</div>
    <div class="bx-tabs">
      ${[["find", "橋を探す"], ["set", "セットを組む"], ["list", `登録した橋${info ? ` ${info.bridges.length}` : ""}`]].map(([k, l]) =>
        html`<button key=${k} class=${tab === k ? "on" : ""} onClick=${() => setTab(k)}>${l}</button>`)}
    </div>
    ${tab === "find" ? findTab : tab === "set" ? setView : listTab}
  </div>`;
}

// ---------------------------------------------------------------- 問い合わせ・学習データの提供（backend/contribute.py）
const INQ_KINDS = ["うまく動かない", "曲の構成・拍が変", "つなぎ方について", "こうしてほしい", "その他"];
function InquiryDialog({ context, onClose, onDone }) {
  const box = useRef();
  const [st, setSt] = useState(null);
  const [kind, setKind] = useState(INQ_KINDS[0]);
  const [text, setText] = useState("");
  const [email, setEmail] = useState("");
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    api("/api/contribute").then(setSt).catch((e) => setMsg(e.message));
    const key = (e) => {
      if (box.current && box.current.contains(e.target)) return;
      e.stopImmediatePropagation();
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", key, true);
    return () => window.removeEventListener("keydown", key, true);
  }, []);
  const send = async () => {
    setBusy(true); setMsg(null);
    try {
      const j = await post("/api/inquiry", { text, email, category: kind, context });
      onDone(`問い合わせを受け付けました（受付番号 ${j.id}）${j.queued ? "。ネットにつながったら送ります" : ""}`);
      onClose();
    } catch (e) { setMsg(e.message); setBusy(false); }
  };
  const share = async (v) => { try { setSt(await post("/api/contribute", { share: v })); } catch (e) { setMsg(e.message); } };
  return html`<div>
    <div class="add-veil" onClick=${onClose}></div>
    <div class="addbox" ref=${box} onKeyDown=${(e) => { e.stopPropagation(); if (e.key === "Escape") onClose(); }}>
      <h3>問い合わせ・データの提供</h3>
      ${!st ? html`<div class="dim">${msg || "読み込み中…"}</div>` : !st.enabled ? html`<div class="note">この AutoDJ には送り先が設定されていません。</div>` : html`
        <div class="set-h">問い合わせ</div>
        <div class="add-sub">不具合・要望・「この曲の構成が変」など、何でも送ってください。いま開いている画面と曲名が一緒に届きます。</div>
        <div class="inq-kinds">${INQ_KINDS.map((k) => html`<button key=${k} class=${`chip${kind === k ? " on" : ""}`} onClick=${() => setKind(k)}>${k}</button>`)}</div>
        <textarea class="inq-text" rows="6" maxlength="4000" placeholder="どの曲で・何をしたら・どうなったか、を書いてもらえると助かります"
          value=${text} onInput=${(e) => setText(e.target.value)}></textarea>
        <label class="fld"><span>返信がほしい場合のメールアドレス<em class="hint">任意。書かなければ返信はしません</em></span>
          <input type="email" value=${email} placeholder="（空でよい）" onInput=${(e) => setEmail(e.target.value)} /></label>

        <div class="set-h">学習データの提供</div>
        <div class="add-sub">${st.consent_text}</div>
        <label class="chk"><input type="radio" name="share" disabled=${!st.can_change} checked=${st.share === true} onChange=${() => share(true)} /> 送ってよい</label>
        <label class="chk"><input type="radio" name="share" disabled=${!st.can_change} checked=${st.share === false} onChange=${() => share(false)} /> 送らない</label>
        ${!st.can_change && html`<div class="dim">（AutoDJ を動かしている PC の持ち主が決めています。いまは「${st.share === true ? "送ってよい" : st.share === false ? "送らない" : "まだ決めていない（送らない）"}」です）</div>`}
        <div class="dim">これまでに送った数: ${st.sent_total} 件${st.queued ? `・送信待ち ${st.queued} 件` : ""}</div>
      `}
      <div class="add-foot">
        <span class=${msg ? "ng" : "dim"}>${msg || ""}</span>
        <button class="cancel" onClick=${onClose}>閉じる</button>
        ${st && st.enabled && html`<button class="send" disabled=${busy || !text.trim()} onClick=${send}>${busy ? "送信中…" : "問い合わせを送る"}</button>`}
      </div>
    </div>
  </div>`;
}

// 初めて使うときに一度だけ「直したデータを送ってよいか」を聞く（送り先が設定されている AutoDJ だけ）
function ConsentBar({ text, onAnswer }) {
  return html`<div class="consent">
    <div class="consent-t"><b>AutoDJ を賢くするのに協力してもらえますか？</b><br />${text}</div>
    <div class="consent-b">
      <button class="qr good" onClick=${() => onAnswer(true)}>送ってよい</button>
      <button class="qr" onClick=${() => onAnswer(false)}>送らない</button>
    </div>
  </div>`;
}

function App() {
  const scale = useScale();
  const [screen, setScreen] = useState("boot");
  // 曲の選び方: survey = アンケート → 最初の曲の候補 → 2・3曲目は全曲からおすすめ / routes = 決めたルート（シート）
  const [pickMode, setPickModeS] = useState(() => { try { return localStorage.getItem("autodj.pickmode") || "survey"; } catch (e) { return "survey"; } });
  const setPickMode = (m) => { setPickModeS(m); try { localStorage.setItem("autodj.pickmode", m); } catch (e) { /* なし */ } };
  const [survey, setSurvey] = useState(null);    // 質問と、選択肢ごとの曲数
  const [answers, setAnswers] = useState({});
  const [live, setLive] = useState(null);        // 答えるたびの候補
  const [roots, setRoots] = useState(null);      // 最初の曲の候補（"all" = アンケートをとばした）
  const [rec, setRec] = useState(null);          // 2・3曲目のおすすめ {key, items}
  const [tracks, setTracks] = useState([]);
  const [routes, setRoutes] = useState([]);
  const [picks, setPicks] = useState([]);       // 選んだ曲（track）
  const [styles, setStyles] = useState(["auto", "auto"]);
  const [minSec, setMinSec] = useState(90);
  const [auto, setAuto] = useState(true);       // 発表用: 既定は「自動検知」
  const [match, setMatch] = useState({ bpm: true, key: true });   // BPM・キーを合わせる
  // お試しモード（時々2位でつなぐ）。ブラウザに覚えておく
  const [explore, setExploreS] = useState(() => { try { return localStorage.getItem("autodj.explore") !== "0"; } catch (e) { return true; } });
  const setExplore = (v) => { setExploreS(v); try { localStorage.setItem("autodj.explore", v ? "1" : "0"); } catch (e) { /* なし */ } };
  const [player, setPlayer] = useState(null);
  const [plan, setPlan] = useState(null);
  const [meta, setMeta] = useState(null);       // 評価に添える情報（曲・選び直した候補）
  const [load, setLoad] = useState(null);
  const [err, setErr] = useState(null);
  const menuRef = useRef([]);
  const [menuOpen, setMenuOpen] = useState(false);
  useEffect(() => setMenuOpen(false), [screen]);
  const [dialog, setDialog] = useState(null);    // 曲を追加・ルートを追加
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [inquiryOpen, setInquiryOpen] = useState(false);
  const [contrib, setContrib] = useState(null);     // 学習データの提供の同意（null = まだ聞いていない）
  useEffect(() => { api("/api/contribute").then(setContrib).catch(() => {}); }, []);
  const [jobs, setJobs] = useState([]);          // 追加中・追加した曲（サーバの仕事）
  const [toast, setToast] = useState(null);
  const [askGenre, setAskGenre] = useState([]);   // 追加したけれどジャンルが無い曲（おすすめから選んでもらう）
  const [backTo, setBackTo] = useState("select");  // 「構成を確かめる」から戻る画面
  const [bridgeBack, setBridgeBack] = useState("select");   // 「ジャンルをまたぐ」から戻る画面
  const [fromSet, setFromSet] = useState(false);   // 繋ぎ方の画面の曲が「セットを組む」から来たか
  const [checkInit, setCheckInit] = useState(null); // 評価の「直す」から開いたときの曲と、直すもの（beat / section）
  const seen = useRef(null);                     // 終わったのを知らせ済みの仕事

  const reload = () => Promise.all([api("/api/tracks"), api("/api/routes").catch(() => []), api("/api/survey").catch(() => null)])
    .then(([t, r, sv]) => { detailCache.clear(); setTracks(t); setRoutes(r); if (sv) setSurvey(sv); setRec(null); });
  const pollJobs = () => api("/api/add").then((j) => setJobs(j.jobs)).catch(() => {});
  // シートとの自動同期: 30 秒ごとにようすを見て、変わっていたら曲の一覧を読み直す（取り込み中の曲も拾う）
  const [sync, setSync] = useState(null);
  const syncVer = useRef(null);
  const onSync = (st) => {
    setSync(st);
    if (syncVer.current != null && st.version !== syncVer.current) reload();
    syncVer.current = st.version;
    pollJobs();
  };
  useEffect(() => {
    const tick = () => api("/api/sync").then(onSync).catch(() => {});
    tick();
    const t = setInterval(tick, 30000);
    return () => clearInterval(t);
  }, []);
  useEffect(() => {   // 開く前に終わっていた分は知らせない
    api("/api/add").then((j) => { seen.current = new Set(j.jobs.filter((x) => !jobActive(x)).map((x) => x.id)); setJobs(j.jobs); })
      .catch(() => { seen.current = new Set(); });
  }, []);
  const anyActive = jobs.some(jobActive);
  useEffect(() => {
    if (!anyActive) return;
    const t = setInterval(pollJobs, 1200);
    return () => clearInterval(t);
  }, [anyActive]);
  useEffect(() => {
    const ended = jobs.filter((j) => !jobActive(j));
    if (seen.current == null) return;
    const fresh = ended.filter((j) => !seen.current.has(j.id));
    if (!fresh.length) return;
    fresh.forEach((j) => { seen.current.add(j.id); if (j.track_id != null) waveCache.delete(j.track_id); });
    if (fresh.some((j) => j.stage === "done")) reload();
    const ask = fresh.filter((j) => j.stage === "done" && j.track_id != null && !(j.genres || []).length && (j.genre_suggest || []).length);
    if (ask.length) setAskGenre((a) => [...a, ...ask.filter((x) => !a.some((y) => y.id === x.id))]);
    const j = fresh[0];
    setToast(j.stage === "done" ? { ok: true, text: `「${j.title}」を追加しました。曲選びに出ます` }
      : { ok: false, text: `「${j.title}」を追加できませんでした: ${j.error}` });
  }, [jobs]);
  useEffect(() => { if (toast) { const t = setTimeout(() => setToast(null), 6000); return () => clearTimeout(t); } }, [toast]);
  const openAdd = (mode) => {
    const base = picks.map((t) => t.title);
    const chain = mode === "song"
      ? [0, 1, 2].map((i) => (i < Math.min(base.length, 2) ? base[i] : i === Math.min(base.length, 2) ? NEW : ""))
      : [0, 1, 2].map((i) => base[i] || "");
    setDialog({ mode, chain, useRoute: mode === "song" && pickMode === "survey" ? false : undefined });
  };
  const analyzeOne = async (t) => {
    setToast({ ok: true, text: `「${t.title}」を解析しています…` });
    try { await post(`/api/tracks/${t.id}/analyze`, {}); await reload(); setToast({ ok: true, text: `「${t.title}」を解析しました` }); }
    catch (e) { setErr(`解析できませんでした: ${e.message}`); }
  };

  useEffect(() => {
    const t0 = Date.now();
    let first = "select";
    Promise.all([api("/api/tracks"), api("/api/routes").catch(() => []), api("/api/survey").catch(() => null)])
      .then(([t, r, sv]) => { setTracks(t); setRoutes(r); setSurvey(sv); if (sv && pickMode === "survey") first = "survey"; })
      .catch((e) => setErr(`サーバに接続できません: ${e.message}`))
      .finally(() => setTimeout(() => setScreen(first), Math.max(0, 1100 - (Date.now() - t0))));
  }, []);
  useEffect(() => { if (err) { const t = setTimeout(() => setErr(null), 6000); return () => clearTimeout(t); } }, [err]);

  const byTitle = useMemo(() => new Map(tracks.map((t) => [t.title, t])), [tracks]);
  const byId = useMemo(() => new Map(tracks.map((t) => [t.id, t])), [tracks]);
  const step = picks.length;
  const surveyMode = pickMode === "survey" && survey;

  // アンケート: 答えるたびに候補を聞く
  useEffect(() => {
    if (screen !== "survey") return;
    if (!Object.keys(answers).length) { setLive(null); return; }
    let alive = true;
    post("/api/survey", { answers, seed: SURVEY_SEED }).then((j) => alive && setLive(j)).catch(() => {});
    return () => { alive = false; };
  }, [answers, screen]);
  const finishSurvey = async (a) => {
    try {
      const j = await post("/api/survey", { answers: a, seed: SURVEY_SEED });
      setRoots(j.roots);
      setLive(j);
      setPicks([]);
      setScreen("select");
    } catch (e) { setErr(e.message); }
  };
  // 2・3曲目: 直前の曲からつながりやすい順（全曲から）
  const recKey = picks.map((t) => t.id).join(",");
  // 2・3曲目もアンケートの希望に寄せる（答えが変われば出し直す）
  const ansQ = encodeURIComponent(JSON.stringify(answers || {}));
  const recId = `${recKey}|${ansQ}`;
  useEffect(() => {
    if (!surveyMode || screen !== "select" || step === 0 || step > 2) return;
    if (rec && rec.key === recId) return;
    let alive = true;
    const last = picks[picks.length - 1].id;
    api(`/api/next?after=${last}&exclude=${recKey}&answers=${ansQ}`)
      .then((j) => alive && setRec({ key: recId, items: j.items }))
      .catch((e) => { if (alive) { setRec({ key: recId, items: [] }); setErr(e.message); } });
    return () => { alive = false; };
  }, [surveyMode, screen, recId]);
  const surveyOptions = useMemo(() => {
    if (!surveyMode) return null;
    if (step === 0) {
      if (roots === "all" || !roots) return tracks.filter(usable).sort((a, b) => a.title.localeCompare(b.title, "ja"));
      return roots.map((r) => byId.get(r.id)).filter(Boolean);
    }
    return rec && rec.key === recId ? rec.items.map((r) => byId.get(r.id)).filter(Boolean) : [];
  }, [surveyMode, step, roots, rec, recId, tracks, byId]);
  const notes = useMemo(() => {
    if (!surveyMode) return null;
    const m = new Map();
    if (step === 0 && Array.isArray(roots)) {
      for (const r of roots) m.set(r.id, { badge: r.n_asked && r.hits.length === r.n_asked ? "ぴったり" : r.n_asked ? `${r.hits.length}/${r.n_asked} 一致` : null, line: r.tags.join("・") });
    } else if (step > 0 && rec && rec.key === recId) {
      // サーバの理由「BPM 128→129（近い）」「Key 12A→1A（相性◎）」を、円盤の行に収まる短い形にする
      const short = (w) => w.replace("（近い）", " ✓").replace("（相性◎）", " ◎").replace("（相性○）", " ○")
        .replace("希望に少し合う", "希望○").replace("希望に合う", "希望◎").replace("希望とちがう", "希望△");
      // 人が聞いて決めたルートの曲は一番上に「人が決めたルート」と出す（つなぎメモがあればそれも）
      for (const r of rec.items) m.set(r.id, { badge: r.route ? "人が決めたルート" : `相性 ${Math.round(r.fit * 100)}%`,
        line: (r.why || []).map(short).join("  ") || r.kind,
        line2: r.route && r.memo ? `メモ: ${r.memo}` : r.why && r.why.length ? `${r.kind} でつなぐ` : null });
    }
    return m;
  }, [surveyMode, step, roots, rec, recId]);

  // 各ステップの候補（シートのルート）。曲が取り込まれていなければ「音源なし」で表示
  const routeOptions = useMemo(() => {
    const titles = [];
    const add = (x) => { if (x && !titles.includes(x)) titles.push(x); };
    for (const r of routes) {
      if (step === 0) add(r.root);
      else if (step === 1 && r.root === picks[0].title) add(r.middle);
      else if (step === 2 && r.root === picks[0].title && r.middle === picks[1].title) add(r.leaf);
    }
    return titles.map((x) => byTitle.get(x) || { id: `missing:${x}`, title: x, analyzed: false, file_exists: false });
  }, [routes, picks, byTitle]);
  const options = surveyOptions || routeOptions;

  const start = async (p, m) => {
    setMeta(m || null);
    audioContext().resume();   // クリックした瞬間に音を出せる状態にする（ブラウザの制限）
    if (player) player.stop();
    const pl = new MixPlayer(p);
    setPlan(p);
    setLoad({ progress: 0 });
    setScreen("loading");
    try {
      await pl.load((x) => setLoad({ progress: x }));
      setPlayer(pl);
      setScreen("play");
      await pl.play(0);
    } catch (e) {
      setErr(e.message);
      setScreen("connect");
    } finally {
      setLoad(null);
    }
  };

  menuRef.current = [];
  const recent = jobs.filter((j) => jobActive(j) || Date.now() / 1000 - (j.finished || 0) < 600).slice(0, 4);
  const common = [
    { sep: true },
    { label: "＋ 曲を追加", sub: "手元の音源ファイル", onClick: () => openAdd("song") },
    ...(surveyMode ? [] : [{ label: "＋ ルートを追加", sub: "1曲目→2曲目→3曲目", onClick: () => openAdd("route") }]),
    ...(recent.length ? [{ head: "追加した曲" }, ...recent.map((j) => ({ info: jobLine(j) }))] : []),
    { sep: true },
    { head: "スプレッドシート" },
    ...(sync && sync.configured === false ? [{ info: "使っていません（「⚙ 設定」でシートの URL を入れると、曲リストと構成を取り込めます）" }] : [
    { info: !sync || !sync.last ? "まだ取り込んでいません"
        : sync.ok === false ? `取り込めませんでした（${agoText(sync.last)}）: ${sync.error}`
        : `${agoText(sync.last)}に取り込み・構成あり ${sync.structure} / ${sync.team_songs} 曲`
          + (sync.interval_min > 0 ? `（${sync.interval_min} 分ごとに自動）` : "") },
    ...(sync && sync.no_url && sync.no_url.length ? [{ info: `曲リストに YouTube の URL が無い曲: ${sync.no_url.length} 曲（${sync.no_url.slice(0, 3).join("、")}${sync.no_url.length > 3 ? " ほか" : ""}）` }] : []),
    { label: "今すぐ取り込む", sub: "新しい曲・構成", disabled: !!(sync && sync.running), onClick: async () => {
      try { const st = await post("/api/sync", {}); onSync(st); reload();
        setToast({ ok: st.ok !== false, text: st.ok === false ? `取り込めませんでした: ${st.error}`
          : st.queued && st.queued.length ? `新しい曲 ${st.queued.length} 曲を取り込んでいます（${st.queued.slice(0, 3).join("、")}）` : "シートを取り込みました" });
      } catch (e) { setToast({ ok: false, text: `取り込めませんでした: ${e.message}` }); } } }]),
    { label: "⚙ 設定", sub: "曲の入れ方・スプレッドシート", onClick: () => { setMenuOpen(false); setSettingsOpen(true); } },
    { sep: true },
    { head: "曲の選び方" },
    { label: `${pickMode === "survey" ? "✓ " : ""}アンケート → 全曲からおすすめ`, disabled: !survey,
      onClick: () => { setPickMode("survey"); setPicks([]); setScreen("survey"); } },
    { label: `${pickMode === "routes" ? "✓ " : ""}決めたルートから`, sub: "スプレッドシート",
      onClick: () => { setPickMode("routes"); setPicks([]); setScreen("select"); } },
    { sep: true },
    ...(screen !== "survey" && (screen !== "select" || picks.length || surveyMode) ? [{ label: surveyMode ? "最初から（アンケートから）" : "最初から（1曲目を選び直す）",
      onClick: () => { if (player) player.stop(); setPicks([]); setFromSet(false); if (surveyMode) { setAnswers({}); setLive(null); setScreen("survey"); } else setScreen("select"); } }] : []),
    { sep: true },
    { label: "🌉 ジャンルをまたぐ", sub: "橋を探す・セットを組む", onClick: () => { if (player) player.stop();
      if (screen !== "bridge") setBridgeBack(screen === "play" || screen === "loading" || screen === "check" ? (picks.length > 1 ? "connect" : "select") : screen);
      setScreen("bridge"); } },
    { label: "構成を確かめる", sub: "聞いて区切り・拍を直す", onClick: () => { if (player) player.stop(); setBackTo(screen); setCheckInit(null); setScreen("check"); } },
    { label: "旧画面（曲ごとの解析を見る）", onClick: () => window.open("/classic", "_blank") },
    { sep: true },
    { label: "✉ 問い合わせ・データの提供", sub: "不具合・要望・構成が変", onClick: () => { setMenuOpen(false); setInquiryOpen(true); } },
  ];
  let body;
  if (screen === "boot") body = html`<${Loading} sub="曲を読み込んでいます" />`;
  else if (screen === "loading") body = html`<${Loading} sub="音源を準備しています" progress=${load ? load.progress : 0} />`;
  else if (screen === "survey" && survey) body = html`<${SurveyScreen} survey=${survey} answers=${answers} setAnswers=${setAnswers}
    live=${live} byId=${byId} onDone=${finishSurvey} onSkip=${() => { setRoots("all"); setPicks([]); setScreen("select"); }} />`;
  else if (screen === "select") body = html`<${SelectScreen} key=${step} step=${step} options=${options} picks=${picks} byTitle=${byTitle}
    routesOk=${routes.length > 0} onAdd=${setDialog} onAnalyze=${analyzeOne}
    onNotice=${(text, ok = true) => setToast({ ok, text })}
    notes=${notes} canBackFirst=${!!surveyMode}
    hint=${!surveyMode ? null : step === 0 ? (Array.isArray(roots) ? `アンケートから ${roots.length} 曲` : "全曲から") : "つながりやすい順（全曲から）"}
    emptyText=${!surveyMode ? null : step === 0 ? "使える曲がありません（☰ → 曲を追加）" : rec && rec.key === recId ? "ほかに使える曲がありません" : "おすすめを計算しています…"}
    onPick=${(t) => { const p = [...picks, t]; setPicks(p); if (p.length === 3) { setFromSet(false); setScreen("connect"); } }}
    onBack=${() => (step === 0 ? setScreen("survey") : setPicks(picks.slice(0, -1)))} />`;
  else if (screen === "connect") body = html`<${ConnectScreen} tracks=${tracks} selected=${picks.map((t) => t.id)}
    styles=${styles} setStyles=${setStyles} minSec=${minSec} setMinSec=${setMinSec} auto=${auto} setAuto=${setAuto}
    match=${match} setMatch=${setMatch} explore=${explore} setExplore=${setExplore}
    onError=${setErr} fromSet=${fromSet} onStart=${start}
    onBack=${() => { if (fromSet) { setScreen("bridge"); return; } setPicks(picks.slice(0, 2)); setScreen("select"); }} />`;
  else if (screen === "bridge") body = html`<${BridgeScreen} tracks=${tracks} onError=${setErr} onTracksChanged=${reload}
    onBack=${() => setScreen(bridgeBack === "connect" && picks.length < 2 ? "select" : bridgeBack)}
    onUseSet=${(list) => { setPicks(list); setStyles(list.slice(1).map(() => "auto")); setFromSet(true); setScreen("connect"); }} />`;
  else if (screen === "check") body = html`<${CheckScreen} onError=${setErr} onSaved=${reload} initial=${checkInit}
    onBack=${() => setScreen(backTo === "play" || backTo === "loading" || backTo === "check" ? "connect" : backTo)} />`;
  else if (screen === "play" && player) body = html`<${PlayScreen} tracks=${tracks} plan=${plan} player=${player} meta=${meta} onError=${setErr}
    onFix=${(tid, focus) => { player.stop(); setBackTo(screen); setCheckInit({ tid, focus, n: Date.now() }); setScreen("check"); }}
    onBack=${() => { player.stop(); setScreen("connect"); }} />`;

  return html`<div class="viewport"><div class="stage" style=${{ transform: `translate(-50%, -50%) scale(${scale})` }}>
    <${MenuCtx.Provider} value=${menuRef}>
      ${body}
      ${screen !== "boot" && screen !== "loading" && html`<${Menu} itemsRef=${menuRef} common=${common} open=${menuOpen} setOpen=${setMenuOpen}
        badge=${jobs.filter(jobActive).length} />`}
    </${MenuCtx.Provider}>
    ${inquiryOpen && html`<${InquiryDialog} onClose=${() => { setInquiryOpen(false); api("/api/contribute").then(setContrib).catch(() => {}); }}
      context=${{ screen, songs: (screen === "play" && plan ? plan.items.map((x) => x.title) : picks.map((t) => t.title)).slice(0, 10),
                  check: screen === "check" && checkInit ? checkInit.tid : null }}
      onDone=${(text) => setToast({ ok: true, text })} />`}
    ${contrib && contrib.enabled && contrib.can_change && !contrib.asked && screen !== "boot" && screen !== "loading" && !inquiryOpen && !menuOpen && html`<${ConsentBar}
      text=${contrib.consent_text}
      onAnswer=${async (v) => { try { setContrib(await post("/api/contribute", { share: v }));
        setToast({ ok: true, text: v ? "ありがとうございます！直した構成と評価を送ります（☰ → 問い合わせ・データの提供 で変えられます）" : "送らない設定にしました（あとから変えられます）" }); }
        catch (e) { setErr(e.message); } }} />`}
    ${settingsOpen && html`<${SettingsDialog} onClose=${() => setSettingsOpen(false)}
      onSaved=${() => { api("/api/sync").then(onSync).catch(() => {}); reload(); setToast({ ok: true, text: "設定を保存しました" }); }} />`}
    ${dialog && html`<${AddDialog} init=${dialog} tracks=${tracks} routes=${routes} onClose=${() => setDialog(null)}
      onAdded=${(j) => { const list = Array.isArray(j) ? j : [j]; const ids = new Set(list.map((x) => x.id));
        setJobs((js) => [...list, ...js.filter((x) => !ids.has(x.id))]);
        setToast({ ok: true, text: list.length > 1 ? `${list.length} 曲を順番に追加しています（☰ で進み具合）` : `「${list[0].title}」を追加しています（☰ で進み具合）` }); }}
      onRoutes=${(text) => { reload(); setToast({ ok: true, text }); }} />`}
    ${toast && !menuOpen && html`<div class=${`toast${toast.ok ? "" : " bad"}`}>${toast.text}</div>`}
    ${askGenre.length > 0 && !dialog && html`<${GenreAsk} jobs=${askGenre} onError=${setErr}
      onDone=${(j, saved) => { setAskGenre((a) => a.filter((x) => x.id !== j.id)); if (saved) { reload(); setToast({ ok: true, text: `「${j.title}」にジャンルを付けました` }); } }} />`}
    ${err && html`<div class="err">${err}</div>`}
  </div></div>`;
}

ReactDOM.createRoot(document.getElementById("root")).render(html`<${App} />`);
