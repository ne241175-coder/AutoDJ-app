"""使う人ごとの設定（data/settings.json）。画面の「☰ → 設定」かこのファイルを直接書き換えて変える。

link_import         YouTube・Spotify・Apple Music のリンクから曲を追加する（既定: 使わない）。
                    音は YouTube から取るので、使う人が自分の責任で、著作権と各サービスの規約を守って使う。
sheet_id            曲リストのスプレッドシート（ルート曲 → 中間曲 → 曲名。任意）
structure_sheet_id  構成入力のスプレッドシート（曲名・ラベル・開始。任意）
*_gid               それぞれのタブの gid（シートの URL の #gid= の後ろ）
extra_artists       曲リストのルート曲・中間曲のアーティスト {"曲名": "アーティスト"}

環境変数 AUTODJ_LINK_IMPORT=1 でも link_import を有効にできる（コマンドで使うとき用）。
"""
import json
import os
import re
import threading

from .config import DATA_DIR

PATH = DATA_DIR / "settings.json"
DEFAULTS = {
    "link_import": False,
    "sheet_id": "",
    "songs_gid": 0,
    "videos_gid": None,
    "structure_sheet_id": "",
    "structure_gid": 0,
    "team_songs_gid": None,
    "extra_artists": {},
}
LINK_NOTICE = ("リンクからの追加は、音を YouTube から取ります。YouTube の規約はダウンロードを認めていません。"
               "違法にアップロードされたものと知りながらダウンロードすることは、日本の法律でも禁止されています。"
               "使う場合は自分の責任で、私的な利用の範囲にとどめてください。")
_lock = threading.Lock()


def load(path=None):
    p = path or PATH
    out = dict(DEFAULTS)
    try:
        out.update(json.loads(p.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    if os.environ.get("AUTODJ_LINK_IMPORT", "").strip() in ("1", "true", "yes"):
        out["link_import"] = True
    return out


def get(key):
    return load()[key]


def sheet_id_from(text):
    """シートの URL か ID → ID（https://docs.google.com/spreadsheets/d/<ID>/edit#gid=0）"""
    text = (text or "").strip()
    m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]{20,})", text)
    if m:
        return m.group(1)
    if not text or re.fullmatch(r"[A-Za-z0-9_-]{20,}", text):
        return text
    raise ValueError("Google スプレッドシートの URL か ID として読めません")


def gid_from(text):
    """'#gid=104' / '104' / '' → 104 / None"""
    if text is None or str(text).strip() == "":
        return None
    m = re.search(r"gid=(\d+)", str(text))
    v = m.group(1) if m else str(text).strip()
    if not v.isdigit():
        raise ValueError(f"タブの gid として読めません: {text}")
    return int(v)


def save(changes, path=None):
    """画面からの変更を確かめて保存し、新しい設定を返す"""
    p = path or PATH
    clean = {}
    for k, v in (changes or {}).items():
        if k not in DEFAULTS:
            raise ValueError(f"知らない設定です: {k}")
        if k == "link_import":
            clean[k] = bool(v)
        elif k in ("sheet_id", "structure_sheet_id"):
            clean[k] = sheet_id_from(v)
        elif k.endswith("_gid"):
            clean[k] = gid_from(v)
        elif k == "extra_artists":
            if not isinstance(v, dict):
                raise ValueError("extra_artists は {\"曲名\": \"アーティスト\"} の形にしてください")
            clean[k] = {str(a): str(b) for a, b in v.items()}
    with _lock:
        cur = {}
        try:
            cur = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        cur.update(clean)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
    return load(p)


def require_link_import():
    if not load()["link_import"]:
        raise PermissionError("リンクからの追加は使わない設定になっています。使う場合は「☰ → 設定」で有効にしてください"
                              "（コマンドでは環境変数 AUTODJ_LINK_IMPORT=1）。" + LINK_NOTICE)


def sheet_configured():
    s = load()
    return bool(s["sheet_id"] or s["structure_sheet_id"])
