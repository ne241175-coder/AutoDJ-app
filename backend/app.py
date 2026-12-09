"""AutoDJ の localhost Web アプリ（API + 仮UI）。

起動:  python -m backend.app   →  http://localhost:5050

API（UI を差し替えてもこのまま使える）
  GET  /api/tracks              曲一覧（BPM・キー・解析済みか・シートの構成があるか）
  GET  /api/tracks/<id>         1曲の詳細（区間・小節頭・キー候補）。?auto=1 で自動検知の区間だけ
  GET  /api/audio/<id>          mp3 そのもの（Range対応）。?rate=1.02&semi=-1 でテンポ・キーを合わせた音声
  GET  /api/routes              シートの「ルート曲→中間曲→曲名」とつなぎメモ
  GET  /api/tracks/<id>/wave    波形（ピーク値の列。初回だけ計算して保存）
  GET  /api/jacket/<id>         ジャケット画像（data/jackets/曲名.jpg があればそれ、なければ動画のサムネイル）
  POST /api/plan                {"songs": [id or 曲名...], "min_sec": 90, "chorus_grace": 15,
                                 "styles": ["fade", "cut", ...], "use_sheet": false（＝すべて自動検知）,
                                 "links": {"0": {"out": 秒, "in": 秒}}（候補の選び直し）,
                                 "match_bpm": true, "match_key": true（入る曲を出る曲に合わせる）} → 再生計画
                                 transitions[].explain（なぜここか）/ alternatives（ほかの候補）/ human（シートのメモ）
  POST /api/tracks/<id>/analyze 解析を（再）実行
  GET  /api/check               曲ごとの構成の状態（確かめ済み / シート / 自動だけ）。確かめた方がよい順
  GET  /api/check/<id>          1曲の 自動の区切り・シートの構成（音源の時刻に合わせたもの）・確かめた構成
  POST /api/check/<id>/claim    {"name"} この曲を直している印（20分・保存で外れる）。DELETE ?name= で外す
  POST /api/check/<id>          {"sections": [{"start", "label"}], "end"} → 確かめた構成を保存（学習・再生計画に使う）
  DELETE /api/check/<id>        確かめた構成を消す
  POST /api/learn               シートと確かめた構成で、区切り・同じ部分のまとめ方・サビの判定を学び直し、全曲の構成を
                                 付け直す（裏で。構成を保存したときも自動）。進み具合は GET /api/learn/status
  POST /api/check/<id>/tempo    {"bpm", "downbeat", "meter"} 人が直した拍を保存し、その曲を解析し直す（DELETE で自動に戻す）
  POST /api/feedback            ミックスを聞いた人の評価 {"songs": [...], "links": [{"chosen": 特徴, "rating": "good"|"bad",
                                 "better": 特徴|null, "others": [特徴...]}]} → data/feedback.jsonl に保存し、重みを学び直す
                                 links[].reasons = 「微妙」の理由（linkmodel.REASONS のキー）。戻り値の id で、あとから理由を足せる
  POST /api/feedback/<id>/reasons  {"k": つなぎ目, "reasons": [...]} → 送ったあとの「微妙」に理由を足す
  GET  /api/feedback            評価の件数と、いま使っている重み（手で決めた値 or 学習した値）、「微妙」の理由の集計
  POST /api/render              /api/plan と同じ指定で、できたミックスを mp3 に書き出してダウンロード
                                 （同じ指定なら data/cache/mix/ に作ったものを使い回す）
  GET  /api/contribute          学習データの提供の同意・送信待ちの数。POST {"share": bool} で同意を変える
  POST /api/inquiry             問い合わせ {"text", "email", "category", "context"} → 開発者のシート（backend/contribute.py）
  POST /api/add/file            multipart: file（音源）, title, artist, route（JSON） → 裏で 読み込み → DB登録 → 解析 → ルート追加
  POST /api/add/guess           multipart: file → 埋め込みの曲名・アーティスト（ファイル名からの推測）
  GET  /api/settings            設定（リンクからの追加・スプレッドシート）と、リンクからの追加の注意書き
  POST /api/settings            {"link_import": true, "sheet_id": URL, ...} → 保存
  POST /api/add/lookup          {"url": YouTube / Spotify / Apple Music} → 動画の題名・長さと、曲名・アーティストの候補（ダウンロードはしない）
                                 アルバム・プレイリストのリンクなら {"collection": {...}, "tracks": [{title, artist, duration, url, existing}]}
  POST /api/add/batch           {"tracks": [{"url": 曲のリンク, "title", "artist"}]} → まとめて受け付け（YouTube の検索は1曲ずつ裏で）
                                 ※ リンクからの追加（lookup・/api/add・/api/add/batch）は設定で有効にしたときだけ（無効なら 403）
  POST /api/add                 {"url", "title", "artist", "route": [1曲目, 2曲目, 3曲目] | null}
                                 → 裏で ダウンロード → DB登録 → 解析 → ルート追加。進み具合は GET /api/add
  POST /api/routes              {"chain": [1曲目, 2曲目, 3曲目]} → 画面からルートを足す（DB の routes）
  DELETE /api/routes/<id>       画面で足したルートを消す（シートのルートは消せない）
  GET  /api/survey              アンケートの質問と、選択肢ごとに合う曲の数
  POST /api/survey              {"answers": {"tempo": "fast", "mood": "any", ...}} → 最初の曲の候補 3〜5曲（roots）
  GET  /api/next?after=ID&exclude=ID,ID  直前の曲からつながりやすい順の、次の曲のおすすめ（全曲から）
  GET  /api/bridges?from=ID     別のジャンルの曲へのブリッジ候補（テンポ・キー・ノリ（16分音符の打撃の型）の近さ）
  GET  /api/bridges/list        登録した橋・評価から学んだ重み・ジャンルごとの曲数
  POST /api/bridges             橋として登録 {from, to, out?, in?, rating?, memo?}   DELETE /api/bridges/ID
  POST /api/tracks/ID/genres    画面でジャンルを付ける {genres}
  POST /api/set                 ジャンルをまたぐセットの曲順 {blocks: [{genre, n}], start?}
"""
import json
import re
from pathlib import Path

import hmac
import os

from flask import Flask, Response, abort, jsonify, redirect, request, send_file

from .config import ANALYSIS_DIR, DATA_DIR

from .db import add_route, connect, delete_route, list_routes
from .library import load_analysis, analyze_track
from .mixplan import build_plan, AUTO_ROLE, ROLE_JA
from . import linkmodel

STATIC = Path(__file__).resolve().parent / "static"
JACKET_DIR = DATA_DIR / "jackets"   # ここに「曲名.jpg」を置くとジャケットとして使う
IMG_EXT = (".jpg", ".jpeg", ".png", ".webp")


def _video_id(row):
    sid = row["source_id"] or ""
    return sid[3:] if sid.startswith("yt:") else None


def _jacket_file(title):
    if not title:
        return None
    safe = re.sub(r'[\\/:*?"<>|]', "_", title)
    for name in {title, safe}:
        for ext in IMG_EXT:
            p = JACKET_DIR / f"{name}{ext}"
            if p.exists():
                return p
    return None
app = Flask(__name__, static_folder=str(STATIC), static_url_path="/static")

# 共有用のパスワード。環境変数 AUTODJ_PASSWORD を設定したときだけ、画面と API にパスワードをかける
# （ユーザー名は何でもよい）。設定しなければ今まで通り。
_PASSWORD = os.environ.get("AUTODJ_PASSWORD") or None


@app.before_request
def _require_password():
    if not _PASSWORD:
        return None
    a = request.authorization
    if a and a.password and hmac.compare_digest(a.password.encode(), _PASSWORD.encode()):
        return None
    return Response("AutoDJ: パスワードが必要です", 401, {"WWW-Authenticate": 'Basic realm="AutoDJ", charset="UTF-8"'})


def _sheet():
    try:
        from .sheet import load_cached
        return load_cached()
    except FileNotFoundError:
        return {}, {"songs": {}, "routes": []}


def _sections(row, analysis, structure):
    sheet = structure.get(row["title"])
    if sheet:
        secs = sheet["sections"]
        if analysis:
            # シートの秒数は計測した動画の時刻なので、取り込んだ音源の時刻に合わせる
            from .align import aligned_sections
            secs, _ = aligned_sections(sheet, analysis)
        return ("check" if sheet.get("source") == "check" else "sheet"), [
            {"role": s["role"], "label": s["label"], "start": s["start"], "end": s["end"]}
                         for s in secs]
    if analysis:
        return "auto", [{"role": AUTO_ROLE.get(s["role"], "other"),
                         "label": ROLE_JA.get(AUTO_ROLE.get(s["role"], "other")),
                         "start": s["start"], "end": s["end"],
                         "confidence": s.get("boundary_confidence")} for s in analysis["structure"]["sections"]]
    return None, []


@app.get("/")
def index():
    return send_file(STATIC / "index.html")


@app.get("/classic")
def classic():
    """以前の仮UI（区間の確認・デバッグ用）"""
    return send_file(STATIC / "classic.html")


@app.get("/api/tracks")
def tracks():
    con = connect()
    structure, _ = _sheet()
    from .bridges import track_genres
    tgen = track_genres(con)
    try:    # 体感 BPM（速い曲を半分で拾っているもの。アンケートと同じ値）
        from . import recommend
        feel = {p["id"]: round(p["bpm"]) for p in recommend.library(con)[1] if p.get("bpm_doubled")}
    except Exception:
        feel = {}
    out = []
    for r in con.execute("""SELECT t.*, s.name AS set_name FROM tracks t
                            LEFT JOIN sets s ON t.set_id = s.id ORDER BY t.id"""):
        g = tgen.get(r["id"], {})
        out.append({"id": r["id"], "title": r["title"], "genre": r["genre"], "set": r["set_name"],
                    "genres": sorted(g.get("genres", ())), "genres_from": g.get("from"),
                    "bpm": r["bpm"], "feel_bpm": feel.get(r["id"]), "key": r["key_name"], "camelot": r["camelot"],
                    "duration": r["duration"], "analyzed": r["analyzed_at"] is not None,
                    "has_sheet_structure": r["title"] in structure,
                    "artist": r["artist"], "video_id": _video_id(r),
                    "jacket": f"/api/jacket/{r['id']}" if (_jacket_file(r["title"]) or _video_id(r)) else None,
                    # video = 動画のサムネイル（16:9 の上下に黒帯があるので画面側で拡大して切り取る）
                    "jacket_kind": "file" if _jacket_file(r["title"]) else ("video" if _video_id(r) else None),
                    "file_exists": Path(r["file_path"]).exists()})
    return jsonify(out)


@app.get("/api/tracks/<int:tid>")
def track(tid):
    con = connect()
    r = con.execute("SELECT * FROM tracks WHERE id=?", (tid,)).fetchone()
    if r is None:
        abort(404)
    a = load_analysis(tid)
    structure, _ = _sheet()
    if request.args.get("auto"):          # 自動検知の構造だけを見る（シートの手入力を使わない）
        structure = {}
    src, sections = _sections(r, a, structure)
    return jsonify({
        "id": tid, "title": r["title"], "duration": a["duration"] if a else r["duration"],
        "bpm": a["tempo"]["bpm"] if a else None, "tempo_stable": a["tempo"]["stable"] if a else None,
        "key": a["key"] if a else None, "bars": a["bars"] if a else [],
        "structure_source": src, "sections": sections,
        "bar_energy": a["structure"].get("bar_energy", []) if a else [],
    })


@app.get("/vj")
def vj_page():
    """VJ（DJ の後ろに流す映像）。プロジェクターや2つ目の画面に出す。再生は元の画面と同期する"""
    return send_file(STATIC / "vj.html")


@app.get("/api/tracks/<int:tid>/vj")
def track_vj(tid):
    """VJ 用の解析データ（軽くしたもの）: 拍・小節・構成・小節ごとの勢い/打楽器/低音/声/和音・ノリ・キー"""
    import numpy as np
    con = connect()
    r = con.execute("SELECT * FROM tracks WHERE id=?", (tid,)).fetchone()
    a = load_analysis(tid) if r else None
    if a is None:
        abort(404)
    structure, _ = _sheet()
    _, sections = _sections(r, a, structure)
    bd = (a.get("structure") or {}).get("bar_data") or {}
    n = len(a.get("bars") or [])

    def norm(v):
        v = np.asarray(v, float)
        if v.size == 0:
            return []
        lo, hi = np.percentile(v, 5), np.percentile(v, 95)
        return [round(float(x), 3) for x in np.clip((v - lo) / (hi - lo + 1e-9), 0, 1)]

    def per_bar(k):
        v = bd.get(k)
        if not v:
            return []
        x = np.asarray(v, float)
        return norm(x.reshape(len(x), -1).mean(axis=1))
    chroma = [[round(float(c), 2) for c in row] for row in (bd.get("chroma") or [])]
    return jsonify({
        "id": tid, "title": r["title"], "artist": r["artist"], "bpm": a["tempo"]["bpm"],
        "beats": [round(b, 3) for b in a.get("beats") or []], "bars": [round(b, 3) for b in a.get("bars") or []],
        "sections": sections, "key": {k: a["key"].get(k) for k in ("name", "camelot", "mode", "tonic")},
        "groove": a["tempo"].get("groove"),
        "energy": norm((a.get("structure") or {}).get("bar_energy") or [])[:n],
        "perc": per_bar("perc"), "low": per_bar("low"), "vocal": per_bar("vocal4"), "chroma": chroma,
        "jacket": f"/api/jacket/{tid}" if (_jacket_file(r["title"]) or _video_id(r)) else None,
    })


@app.get("/api/audio/<int:tid>")
def audio(tid):
    r = connect().execute("SELECT file_path FROM tracks WHERE id=?", (tid,)).fetchone()
    if r is None or not Path(r["file_path"]).exists():
        abort(404)
    rate = float(request.args.get("rate", 1.0))
    semi = int(request.args.get("semi", 0))
    path = r["file_path"]
    if abs(rate - 1) > 1e-4 or semi:
        # BPM・キーを合わせた音声（初回だけ数秒かけて作り、以後は使い回す）
        from .audio_fx import processed
        if not (0.5 <= rate <= 2.0 and -6 <= semi <= 6):
            abort(400)
        path = processed(path, tid, rate, semi)
    # conditional=True で Range リクエスト（途中から読む）に対応
    return send_file(path, conditional=True, mimetype="audio/mpeg")


@app.get("/api/jacket/<int:tid>")
def jacket(tid):
    r = connect().execute("SELECT * FROM tracks WHERE id=?", (tid,)).fetchone()
    if r is None:
        abort(404)
    p = _jacket_file(r["title"])
    if p:
        return send_file(p, max_age=3600)
    vid = _video_id(r)
    if vid:
        return redirect(f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg")
    abort(404)


def wave_peaks(path, n=600, sr=4000):
    """mp3 全体を n 個の区間に分け、各区間の最大振幅（0〜1）を返す"""
    import librosa
    import numpy as np
    y, _ = librosa.load(str(path), sr=sr, mono=True)
    if len(y) == 0:
        return []
    edges = np.linspace(0, len(y), n + 1).astype(int)
    peaks = np.array([np.abs(y[a:b]).max() if b > a else 0.0 for a, b in zip(edges[:-1], edges[1:])])
    peaks = peaks / (peaks.max() + 1e-9)
    return [round(float(x), 3) for x in peaks]


@app.get("/api/tracks/<int:tid>/wave")
def wave(tid):
    r = connect().execute("SELECT file_path FROM tracks WHERE id=?", (tid,)).fetchone()
    if r is None or not Path(r["file_path"]).exists():
        abort(404)
    f = Path(r["file_path"])
    cache = ANALYSIS_DIR / f"{tid}.wave.json"
    if cache.exists():
        c = json.loads(cache.read_text())
        if c.get("mtime") == f.stat().st_mtime:
            return jsonify(c)
    c = {"mtime": f.stat().st_mtime, "peaks": wave_peaks(f)}
    cache.write_text(json.dumps(c))
    return jsonify(c)


@app.get("/api/routes")
def routes():
    """シートの「曲リスト」のルート ＋ 画面で足したルート（DB）"""
    con = connect()
    titles = {r["title"]: r["id"] for r in con.execute("SELECT id, title FROM tracks")}
    _, lst = _sheet()
    out, seen = [], set()
    rows = [{**rt, "source": "sheet"} for rt in lst.get("routes", [])]
    rows += [{"root": r["root"], "middle": r["middle"], "leaf": r["leaf"], "memo": "", "link_mid_leaf": None,
              "link_root_mid": None, "source": "app", "route_id": r["id"]} for r in list_routes(con)]
    for rt in rows:
        chain = [x for x in (rt["root"], rt["middle"], rt["leaf"]) if x]
        if rt["source"] == "app" and tuple(chain) in seen:
            continue                          # シートにもある流れは1つにまとめる
        seen.add(tuple(chain))
        out.append({**rt, "chain": chain, "available": all(c in titles for c in chain),
                    "missing": [c for c in chain if c not in titles]})
    return jsonify(out)


@app.post("/api/routes")
def routes_add():
    body = request.get_json(force=True) or {}
    con = connect()
    try:
        rid, new = add_route(con, body.get("chain") or [])
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"ok": True, "id": rid, "new": new})


@app.delete("/api/routes/<int:rid>")
def routes_delete(rid):
    if not delete_route(connect(), rid):
        abort(404)
    return jsonify({"ok": True})


# ---------- アンケート → 最初の曲、そのあとは全曲からおすすめ ----------
@app.get("/api/survey")
def survey():
    from . import recommend
    _, profs = recommend.library()
    return jsonify({"questions": recommend.questions(profs), "counts": recommend.choice_counts(profs), "n_songs": len(profs)})


@app.post("/api/survey")
def survey_answer():
    from . import recommend
    body = request.get_json(force=True) or {}
    answers = body.get("answers") or {}
    _, profs = recommend.library()
    return jsonify({"roots": recommend.pick_roots(answers, profs, seed=str(body.get("seed") or "")[:40] or None), "n_exact": recommend.n_exact(answers, profs),
                    "counts": recommend.choice_counts(profs, answers), "n_songs": len(profs)})


@app.get("/api/sync")
def sync_status():
    """シートとの自動同期のようす（version が変わったら画面は曲の一覧を読み直す）"""
    from . import autosync, sheetpush
    return jsonify({**autosync.status(), "push": sheetpush.status()})


@app.post("/api/sync")
def sync_now():
    from . import autosync
    return jsonify(autosync.run_once())


# ---------------------------------------------------------------- 構成を確かめる（backend/checks.py）
def _auto_sections(a):
    from .sheet import ROLE
    ja = {v: k for k, v in ROLE.items()}
    out = []
    for s in a["structure"]["sections"]:
        role = AUTO_ROLE.get(s["role"], "other")
        out.append({"start": s["start"], "end": s["end"], "role": role, "label": ja.get(role, "その他"),
                    "confidence": s.get("boundary_confidence"), "chorus_prob": s.get("chorus_prob"),
                    # 同じ部分（同じグループ）の区間には同じ記号。ラベルを直すとき、同じ部分にまとめて反映できる
                    "group": s.get("group"), "group_similarity": s.get("group_similarity")})
    return out


def _learn_value(a, chorus_threshold=0.5):
    """直してもらうと学習がどれだけ伸びそうか（0〜1）。自動の判定が迷っている所が多い曲ほど高い
    （能動学習の考え方: 自信のある所を直してもらっても、モデルはあまり変わらない）
      - 区切り: 自信（boundary_confidence）が 0.5 に近いほど迷っている
      - サビ: サビの確率がしきい値に近い区間が多いほど迷っている
      - 役割: 役割の確率（role_prob）が低いほど迷っている"""
    secs = a["structure"].get("sections") or []
    if len(secs) < 2:
        return 0.0
    bc = [s.get("boundary_confidence") for s in secs[1:] if s.get("boundary_confidence") is not None]
    b_unc = sum(1 - abs(2 * c - 1) for c in bc) / len(bc) if bc else 0.5
    cp = [s.get("chorus_prob") for s in secs if s.get("chorus_prob") is not None]
    c_unc = sum(max(0.0, 1 - abs(p - chorus_threshold) / 0.25) for p in cp) / len(cp) if cp else 0.5
    rp = [s.get("role_prob") for s in secs if s.get("role_prob") is not None]
    r_unc = sum(1 - p for p in rp) / len(rp) if rp else 0.5
    return round((b_unc + c_unc + r_unc) / 3, 3)


@app.get("/api/check")
def check_list():
    """曲ごとの構成の状態（確かめ済み / シート / 自動だけ）と、確かめた方がよい順"""
    from . import checks
    con = connect()
    structure, _ = _sheet()
    rs = linkmodel.reason_summary()["songs"]
    from .analysis import chorus_model
    cm = chorus_model.load_model()
    cthr = cm.get("threshold", 0.5) if cm else 0.5
    out = []
    for r in con.execute("SELECT id, title, analyzed_at FROM tracks ORDER BY id"):
        a = load_analysis(r["id"]) if r["analyzed_at"] else None
        if a is None:
            continue
        c = checks.load(r["id"])
        s = structure.get(r["title"])
        status = "check" if s and s.get("source") == "check" else "sheet" if s else "auto"
        confs = [x.get("boundary_confidence") for x in a["structure"]["sections"][1:] if x.get("boundary_confidence") is not None]
        flags = {k: v for k, v in (rs.get(str(r["id"])) or rs.get(r["id"]) or {}).items() if k in linkmodel.ANALYSIS_REASONS}
        out.append({"id": r["id"], "title": r["title"], "status": status,
                    "learn_value": _learn_value(a, cthr),
                    "tempo_checked": checks.load_tempo(r["id"]) is not None,
                    "tempo_stable": a["tempo"].get("stable"),
                    "checked_at": c.get("checked_at") if c and status == "check" else None,
                    "vs_auto": c.get("vs_auto") if c and status == "check" else None,
                    "unsure": sum(1 for x in confs if x < 0.5), "mean_conf": round(sum(confs) / len(confs), 3) if confs else None,
                    "flags": flags})
    # 確かめた方がよい順: 「微妙」で拍・区切りの理由が付いた曲 → 自動だけの曲のうち、直すと学習がいちばん伸びる曲
    # （自動の判定に迷いが多い曲）→ シート → 確かめ済み
    order = {"auto": 1, "sheet": 2, "check": 3}
    out.sort(key=lambda x: (0 if x["flags"] and x["status"] != "check" else order[x["status"]], -x["learn_value"], x["title"]))
    from .claims import all_claims
    cl = all_claims()
    for x in out:
        x["claim"] = cl.get(x["id"])
    done = sum(1 for x in out if x["status"] != "auto")
    return jsonify({"songs": out, "labels": checks.LABELS, "progress": {"total": len(out), "done": done, "left": len(out) - done},
                    "reasons": {k: v["label"] for k, v in linkmodel.REASONS.items()}})


@app.post("/api/check/<int:tid>/claim")
def check_claim(tid):
    """{"name"} この曲を直している印を付ける（付け直しも同じ）。ほかの人が作業中なら other にその名前"""
    from .claims import claim
    try:
        return jsonify(claim(tid, (request.get_json(force=True) or {}).get("name")))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@app.delete("/api/check/<int:tid>/claim")
def check_unclaim(tid):
    from .claims import release
    return jsonify({"ok": release(tid, request.args.get("name"))})


@app.get("/api/check/<int:tid>")
def check_get(tid):
    """1曲の構成: 自動の区切り・シート（音源の時刻に合わせたもの）・確かめたもの"""
    from . import checks
    con = connect()
    r = con.execute("SELECT * FROM tracks WHERE id=?", (tid,)).fetchone()
    a = load_analysis(tid) if r else None
    if a is None:
        return jsonify({"error": "未解析の曲です"}), 404
    # シートの版（確かめた構成で上書きされる前のもの）を、音源の時刻に合わせて出す
    from .align import aligned_sections
    from .sheet import SHEET_DIR
    p = SHEET_DIR / "structure.json"
    raw = json.loads(p.read_text(encoding="utf-8")).get(r["title"]) if p.exists() else None
    sheet_secs = None
    if raw:
        secs, off = aligned_sections(raw, a)
        sheet_secs = {"sections": [{"start": x["start"], "label": x["label"], "role": x["role"]} for x in secs],
                      "end": (raw["end"] + off) if raw.get("end") else None, "offset": off}
    c = checks.load(tid)
    from . import relearn
    return jsonify({"id": tid, "title": r["title"], "duration": a["duration"], "bpm": a["tempo"]["bpm"],
                    "bars": a["bars"], "music_end": a.get("music_end"),
                    "beats": a.get("beats") or [], "meter": a.get("meter", 4),
                    "tempo": {"bpm": a["tempo"]["bpm"], "stable": a["tempo"].get("stable"),
                              "source": a["tempo"].get("source", "auto"),
                              "candidates": a["tempo"].get("candidates"),
                              "checked": checks.load_tempo(tid, r["source_id"])},
                    "reanalyzing": relearn.status()["reanalyzing"].get(tid),
                    "analyzed_at": r["analyzed_at"],
                    "auto": _auto_sections(a), "sheet": sheet_secs,
                    "check": c if c and c.get("source_id") == r["source_id"] else None,
                    "labels": checks.LABELS})


@app.post("/api/check/<int:tid>")
def check_save(tid):
    """{"sections": [{"start": 秒, "label": "サビ"}, ...], "end": 秒} → 保存（学習・再生計画に使う）"""
    from . import checks
    body = request.get_json(force=True) or {}
    try:
        entry = checks.save(tid, body.get("sections"), body.get("end"))
    except (ValueError, RuntimeError) as e:
        return jsonify({"error": str(e)}), 400
    except KeyError:
        abort(404)
    from . import autosync, contribute, relearn
    autosync.bump()          # 画面に「曲の一覧（構成あり）」を読み直してもらう
    contribute.on_check(entry)               # 「送ってよい」を選んだ人だけ、開発者に送る
    from .claims import release
    release(tid)                             # 「作業中」の印を外す
    # 直した構成を正解に加えて、裏で学び直す（区切り・同じ部分のまとめ方・サビ → 全曲の構成を付け直す）
    if app.config.get("AUTO_LEARN", True):
        relearn.request_learn(f"「{entry['title']}」の構成を保存")
    return jsonify({"ok": True, "check": entry, "tsv": checks.tsv(entry), "learning": relearn.status()["running"]})


@app.post("/api/check/<int:tid>/tempo")
def check_tempo_save(tid):
    """{"bpm": 128, "downbeat": 小節頭の時刻, "meter": 4} → 保存して、その曲をその拍で解析し直す（裏で）"""
    from . import checks, relearn
    body = request.get_json(force=True) or {}
    try:
        entry = checks.save_tempo(tid, body.get("bpm"), body.get("downbeat"), body.get("meter", 4))
    except (ValueError, RuntimeError) as e:
        return jsonify({"error": str(e)}), 400
    except KeyError:
        abort(404)
    from . import contribute
    contribute.on_tempo(entry)
    if app.config.get("AUTO_LEARN", True):
        relearn.request_reanalyze(tid)
    return jsonify({"ok": True, "tempo": entry, "reanalyzing": True})


@app.delete("/api/check/<int:tid>/tempo")
def check_tempo_delete(tid):
    """直した拍を消して、自動の拍で解析し直す"""
    from . import checks, relearn
    ok = checks.delete_tempo(tid)
    if ok and app.config.get("AUTO_LEARN", True):
        relearn.request_reanalyze(tid)
    return jsonify({"ok": ok, "reanalyzing": ok})


def _err(e):
    return e.args[0] if e.args else str(e)


@app.get("/api/bridges")
def bridges_api():
    """?from=ID → 別のジャンルの曲へのブリッジ候補（登録した橋が先。テンポ・キー・ノリの近さ）。&limit=10 &to_genre=Rock &all=1（同じジャンルの曲も）"""
    from .bridges import bridges
    try:
        return jsonify(bridges(int(request.args["from"]), limit=int(request.args.get("limit", 10)),
                               to_genre=request.args.get("to_genre") or None,
                               same_genre=request.args.get("all") == "1"))
    except (KeyError, ValueError) as e:
        return jsonify({"error": f"ブリッジ候補を出せません: {_err(e)}"}), 400


@app.get("/api/bridges/list")
def bridges_list():
    """登録した橋の一覧と、評価から学んだ重み・ジャンルごとの曲数"""
    from . import bridges as br
    con = connect()
    return jsonify({"bridges": br.list_bridges(con), "model": br.model(con),
                    "genres": [{"genre": g, "n": n} for g, n in br.genre_counts(con)]})


@app.post("/api/bridges")
def bridges_register():
    """{from, to, out?, in?, rating?(1〜5), memo?, source?} → 橋として登録（同じ組は上書き）"""
    from . import bridges as br
    b = request.get_json(force=True) or {}
    try:
        r = br.register(b["from"], b["to"], out_sec=b.get("out"), in_sec=b.get("in"), rating=b.get("rating"),
                        memo=str(b.get("memo") or "")[:500], source=b.get("source", "manual"))
    except (KeyError, ValueError, TypeError) as e:
        return jsonify({"error": f"登録できません: {_err(e)}"}), 400
    return jsonify({"bridge": r, "model": br.model()})


@app.delete("/api/bridges/<int:bid>")
def bridges_delete(bid):
    from . import bridges as br
    try:
        br.delete(bid)
    except KeyError as e:
        return jsonify({"error": _err(e)}), 404
    return jsonify({"ok": True, "model": br.model()})


@app.post("/api/tracks/<int:tid>/genres")
def set_track_genres(tid):
    """{genres: ["Rock", ...] | "Rock, Funk"} → 画面で付けたジャンル（空でシート・取り込み時のジャンルに戻す）"""
    from . import bridges as br
    try:
        g = br.set_genres(tid, (request.get_json(force=True) or {}).get("genres"))
    except KeyError as e:
        return jsonify({"error": _err(e)}), 404
    except ValueError as e:
        return jsonify({"error": _err(e)}), 400
    return jsonify({"id": tid, "genres": sorted(g["genres"]), "genres_from": g["from"]})


@app.get("/api/genre_suggest")
def genre_suggest_free():
    """?artist=&tag= → まだ追加していない曲のジャンルのおすすめ（曲の情報・同じアーティスト・よく使うジャンル）"""
    from .genreguess import suggest
    return jsonify(suggest(tag=request.args.get("tag") or None, artist=request.args.get("artist") or None))


@app.get("/api/tracks/<int:tid>/genre_suggest")
def genre_suggest_api(tid):
    """この曲のジャンルのおすすめ（曲の情報 → 同じアーティスト → よく使う × 音の似ている曲）"""
    from .genreguess import suggest
    try:
        return jsonify(suggest(tid))
    except (KeyError, ValueError) as e:
        return jsonify({"error": _err(e)}), 400


@app.post("/api/set")
def build_set_api():
    """{blocks: [{genre, n}, ...], start?: ID} → 「ジャンルAのブロック → 橋 → ジャンルBのブロック」の曲順"""
    from .bridges import build_set
    b = request.get_json(force=True) or {}
    try:
        return jsonify(build_set(b.get("blocks") or [], start=b.get("start")))
    except (KeyError, ValueError, TypeError) as e:
        return jsonify({"error": _err(e)}), 400


@app.get("/api/learn/history")
def learn_history():
    """学び直すたびの採点の記録（1曲ずつ外した採点）"""
    from .learn import load_history
    return jsonify({"history": load_history()})


@app.get("/api/learn/status")
def learn_status():
    from . import relearn
    return jsonify(relearn.status())


@app.post("/api/learn/chorus")
@app.post("/api/learn")
def learn_api():
    """確かめた構成とシートで、区切り・同じ部分のまとめ方・サビの判定を学び直し、全曲の構成を付け直す（裏で1分ほど）。
    進み具合は GET /api/learn/status"""
    from . import relearn
    started = relearn.request_learn("画面の「学び直す」")
    return jsonify({"ok": True, "started": started, "status": relearn.status()})


@app.delete("/api/check/<int:tid>")
def check_delete(tid):
    from . import checks
    ok = checks.delete(tid)
    from . import autosync
    autosync.bump()
    return jsonify({"ok": ok})


@app.get("/api/structure_draft/<int:tid>")
def structure_draft(tid):
    """自動解析の区切りを、シートの「構成」タブに貼れる TSV で（メモは「下書き」）"""
    from .teamsheet import draft_rows, to_tsv
    try:
        rows = draft_rows(tid)
    except (KeyError, RuntimeError) as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"tsv": to_tsv(rows), "rows": len(rows)})


@app.get("/api/next")
def next_songs():
    from . import recommend
    try:
        exclude = [int(x) for x in (request.args.get("exclude") or "").split(",") if x.strip()]
        try:    # アンケートの答え（JSON）。あれば2・3曲目もその希望に寄せる
            answers = json.loads(request.args.get("answers") or "{}")
            answers = answers if isinstance(answers, dict) else {}
        except ValueError:
            answers = {}
        return jsonify(recommend.recommend_next(int(request.args["after"]), exclude, answers=answers))
    except (KeyError, ValueError) as e:
        return jsonify({"error": f"おすすめを出せません: {e.args[0] if e.args else e}"}), 400


# ---------- 設定 ----------
@app.get("/api/settings")
def settings_get():
    from . import settings
    return jsonify({"settings": settings.load(), "link_notice": settings.LINK_NOTICE})


@app.post("/api/settings")
def settings_save():
    from . import autosync, settings
    try:
        s = settings.save(request.get_json(force=True) or {})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if s["sheet_id"] or s["structure_sheet_id"]:
        autosync.start()
    return jsonify({"settings": s, "link_notice": settings.LINK_NOTICE})


# ---------- 問い合わせ・学習データの提供（backend/contribute.py） ----------
def _is_local():
    """この PC の画面からのアクセスか（--share で同じ Wi-Fi の人が開いているときは False）"""
    return request.remote_addr in ("127.0.0.1", "::1")


@app.get("/api/contribute")
def contribute_status():
    from . import contribute
    return jsonify({**contribute.status(), "can_change": _is_local()})


@app.post("/api/contribute")
def contribute_set():
    """{"share": true|false} 直した構成・評価を開発者に送るか。決められるのは この PC の持ち主だけ
    （--share で開いているほかの人が押すと、全員の分の同意になってしまうので）"""
    from . import contribute
    if not _is_local():
        return jsonify({"error": "データを送るかどうかは、AutoDJ を動かしている PC の画面でだけ変えられます"}), 403
    return jsonify({**contribute.set_share(bool((request.get_json(force=True) or {}).get("share"))), "can_change": True})


@app.post("/api/inquiry")
def inquiry():
    """{"text", "email"（任意）, "category", "context": {画面・曲など}} → 開発者のシートへ"""
    from . import contribute
    b = request.get_json(force=True) or {}
    try:
        rid = contribute.inquiry(b.get("text"), b.get("email"), b.get("category"), b.get("context"))
    except (ValueError, RuntimeError) as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"ok": True, "id": rid, **contribute.status()})


# ---------- 曲を追加（手元のファイル） ----------
def _save_upload(f):
    import uuid
    from . import addsong
    name = Path(f.filename or "").name
    if Path(name).suffix.lower() not in addsong.AUDIO_EXT:
        raise ValueError(f"音源ファイル（{' '.join(addsong.AUDIO_EXT)}）を選んでください")
    d = addsong.AUDIO_DIR / addsong.INCOMING
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{uuid.uuid4().hex}{Path(name).suffix.lower()}"
    f.save(p)
    return p, name


@app.post("/api/add/guess")
def add_guess():
    from . import addsong
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "ファイルがありません"}), 400
    try:
        p, name = _save_upload(f)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    try:
        title, artist = addsong.guess_from_file(p, name)
        tag = addsong.genre_tag(p)
    finally:
        p.unlink(missing_ok=True)
    from .genreguess import suggest
    return jsonify({"title": title, "artist": artist, "genre_tag": tag,
                    "genre_suggest": suggest(tag=tag, artist=artist)["items"][:5]})


@app.post("/api/add/file")
def add_file():
    from . import addsong
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "ファイルがありません"}), 400
    try:
        route = json.loads(request.form["route"]) if request.form.get("route") else None
        p, name = _save_upload(f)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    try:
        genres = request.form.get("genres") or ""
        genres = json.loads(genres) if genres.startswith("[") else genres
        job = addsong.submit_file(p, request.form.get("title"), request.form.get("artist"), route,
                                  filename=name, keep=False, genres=genres)
    except ValueError as e:
        p.unlink(missing_ok=True)
        return jsonify({"error": str(e)}), 400
    return jsonify(job), 202


# ---------- 曲を追加（リンク。設定で有効にしたときだけ） ----------
@app.post("/api/add/lookup")
def add_lookup():
    from . import addsong
    url = ((request.get_json(force=True) or {}).get("url") or "").strip()
    try:
        return jsonify(addsong.lookup(url))
    except PermissionError as e:
        return jsonify({"error": str(e), "link_disabled": True}), 403
    except (ValueError, RuntimeError) as e:
        return jsonify({"error": str(e)}), 400


@app.post("/api/add")
def add_song():
    from . import addsong
    b = request.get_json(force=True) or {}
    try:
        job = addsong.submit(b.get("url") or "", b.get("title"), b.get("artist"), b.get("route"), genres=b.get("genres"))
    except PermissionError as e:
        return jsonify({"error": str(e), "link_disabled": True}), 403
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(job), 202


@app.post("/api/add/batch")
def add_batch():
    from . import addsong
    b = request.get_json(force=True) or {}
    try:
        jobs = addsong.submit_many(b.get("tracks") or [])
    except PermissionError as e:
        return jsonify({"error": str(e), "link_disabled": True}), 403
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"jobs": jobs}), 202


@app.get("/api/add")
def add_jobs():
    from . import addsong
    return jsonify({"jobs": addsong.jobs()})


def _plan_from(body):
    songs = body.get("songs") or []
    if len(songs) < 2:
        raise ValueError("2曲以上選んでください")
    return build_plan(songs, min_sec=float(body.get("min_sec", 90)), use_sheet=body.get("use_sheet", True),
                      chorus_grace=float(body.get("chorus_grace", 15)), styles=body.get("styles"),
                      links=body.get("links"), match_bpm=body.get("match_bpm", True),
                      match_key=body.get("match_key", True), explore=bool(body.get("explore", False)))


@app.post("/api/plan")
def plan():
    body = request.get_json(force=True)
    try:
        p = _plan_from(body)
    except (KeyError, RuntimeError, ValueError) as e:
        return jsonify({"error": str(e)}), 400
    for it in p["items"]:
        q = f"?rate={it['rate']:.5f}&semi={it['semitones']}" if (it.get("rate", 1.0) != 1.0 or it.get("semitones")) else ""
        it["audio_url"] = f"/api/audio/{it['track_id']}{q}"
        it.pop("file", None)
    return jsonify(p)


MIX_DIR = DATA_DIR / "cache" / "mix"


@app.post("/api/render")
def render_mix():
    """画面で聞いたのと同じミックスを mp3 にする（つなぎ位置・繋ぎ方・BPM/キー合わせもそのまま）"""
    import hashlib
    from .render import render
    body = request.get_json(force=True) or {}
    try:
        p = _plan_from(body)
    except (KeyError, RuntimeError, ValueError) as e:
        return jsonify({"error": str(e)}), 400
    # 同じ計画なら作り直さない（計画の中身と、使う音源の更新時刻から名前を決める）
    sig = json.dumps({"items": [[it["file"], it["start"], it["end"], it.get("rate"), it.get("semitones")] for it in p["items"]],
                      "trans": [[t["out"], t["in"], t.get("overlap_beats"), t.get("style")] for t in p["transitions"]],
                      "mtime": [Path(it["file"]).stat().st_mtime if Path(it["file"]).exists() else 0 for it in p["items"]]},
                     sort_keys=True)
    MIX_DIR.mkdir(parents=True, exist_ok=True)
    out = MIX_DIR / f"{hashlib.sha1(sig.encode()).hexdigest()[:16]}.mp3"
    if not out.exists():
        try:
            made, cue = render(p, out)
        except (OSError, RuntimeError, ValueError) as e:
            return jsonify({"error": f"書き出せませんでした: {e}"}), 500
        if made != out:      # ffmpeg が無いときは wav になる
            out = made
    name = "AutoDJ_" + "_".join(re.sub(r'[\\/:*?"<>|\s]+', "", it["title"])[:20] for it in p["items"]) + out.suffix
    return send_file(out, as_attachment=True, download_name=name,
                     mimetype="audio/mpeg" if out.suffix == ".mp3" else "audio/wav")


@app.post("/api/feedback")
def feedback():
    body = request.get_json(force=True) or {}
    links = [l for l in (body.get("links") or []) if isinstance(l, dict) and l.get("chosen")]
    if not links:
        return jsonify({"error": "評価がありません"}), 400
    allowed = set(linkmodel.FEATURES)
    clean = lambda f: {k: float(v) for k, v in (f or {}).items() if k in allowed} if f else None   # noqa: E731
    entry = {"songs": body.get("songs") or [], "auto": bool(body.get("auto", True)), "source": body.get("source", "ui"),
             "links": [{"k": l.get("k"), "rating": l.get("rating") if l.get("rating") in ("good", "bad") else None,
                        "chosen": clean(l["chosen"]), "better": clean(l.get("better")),
                        "others": [clean(o) for o in (l.get("others") or [])[:6] if o],
                        "rival": clean(l.get("rival")),
                        "reasons": linkmodel.clean_reasons(l.get("reasons")),
                        "out": l.get("out"), "in": l.get("in"), "style": l.get("style"),
                        "kind": l.get("kind"), "better_kind": l.get("better_kind")} for l in links]}
    saved = linkmodel.record(entry)
    from . import contribute
    contribute.on_feedback(saved)            # 「送ってよい」を選んだ人だけ、開発者に送る
    res = linkmodel.learn() if app.config.get("AUTO_LEARN", True) else {"saved": False}
    return jsonify({"ok": True, "id": saved["id"], "learned": res.get("saved", False), "model": linkmodel.model_info(),
                    "message": res.get("message")})


@app.post("/api/feedback/<fid>/reasons")
def feedback_reasons(fid):
    """送ったあとの「微妙」に理由を足す {"k": つなぎ目の番号, "reasons": ["beat", "in", ...]}"""
    body = request.get_json(force=True) or {}
    try:
        linkmodel.add_reasons(fid, body.get("k"), body.get("reasons"))
    except KeyError:
        return jsonify({"error": "その評価が見つかりません"}), 404
    from . import contribute
    contribute.on_reasons(fid, body.get("k"), linkmodel.clean_reasons(body.get("reasons")))
    res = linkmodel.learn() if app.config.get("AUTO_LEARN", True) else {"saved": False}
    return jsonify({"ok": True, "learned": res.get("saved", False), "model": linkmodel.model_info()})


@app.get("/api/feedback")
def feedback_summary():
    return jsonify({"model": linkmodel.model_info(), "weights": linkmodel.current_weights(),
                    "default": linkmodel.DEFAULT_WEIGHTS, "labels": linkmodel.FEATURE_JA,
                    "reasons": {k: v["label"] for k, v in linkmodel.REASONS.items()},
                    "reason_summary": linkmodel.reason_summary()})


@app.post("/api/tracks/<int:tid>/analyze")
def analyze(tid):
    try:
        r = analyze_track(tid, force=True)
    except (KeyError, RuntimeError) as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"ok": True, "bpm": r["tempo"]["bpm"], "key": r["key"]["name"]})


def main():
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=5050)
    p.add_argument("--share", action="store_true",
                   help="同じ Wi-Fi / LAN の人も開けるようにする（だれでも曲の追加・構成の書き換えができるので、信頼できるネットで）")
    a = p.parse_args()
    print(f"AutoDJ: http://localhost:{a.port}  （終了は Ctrl+C）")
    if a.share:
        for ip in _lan_ips():
            print(f"  同じネットの人はこちら: http://{ip}:{a.port}")
        print("  パスワード: " + ("あり（AUTODJ_PASSWORD）。ユーザー名は何でもよい" if _PASSWORD else
                               "なし（かけるなら AUTODJ_PASSWORD=合言葉 を付けて起動）"))
        _keep_awake()
    from . import autosync, settings
    if autosync.INTERVAL_MIN > 0 and settings.sheet_configured():
        print(f"シートを {autosync.INTERVAL_MIN:g} 分ごとに取り込みます（AUTODJ_SYNC_MIN=0 で止める）")
        autosync.start()
    from . import contribute
    contribute.start()                       # 送れなかった問い合わせ・学習データを送り直す
    app.run(host="0.0.0.0" if a.share else "127.0.0.1", port=a.port, debug=False, threaded=True)


def _keep_awake():
    """共有中に Mac がスリープしてみんなが使えなくならないように（AutoDJ を閉じると元に戻る。ふたを閉じたときは眠る）"""
    import subprocess
    import sys
    if sys.platform == "darwin":
        try:
            subprocess.Popen(["caffeinate", "-i", "-s", "-w", str(os.getpid())])
            print("  共有しているあいだ、この Mac はスリープしません")
        except OSError:
            pass


def _lan_ips():
    """この PC の LAN の IP アドレス（ほかの人に伝える URL 用）"""
    import socket
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))      # 実際には送らない。外向きに使うアドレスを知るだけ
        ips.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return ips or ["（この PC の IP アドレス）"]


if __name__ == "__main__":
    main()
