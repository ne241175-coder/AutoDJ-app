"""別の AutoDJ（以前の版・発表用など）のデータと設定を、この AutoDJ に引き継ぐ。

  python -m backend.cli import-from ~/dev/AutoDJ --dry-run    # 何を写すかだけ見る
  python -m backend.cli import-from ~/dev/AutoDJ              # 写す

写すもの（元のフォルダはそのまま。何も消さない・変えない）
  data/ の 音源・解析結果・DB・ジャケット・直した構成と拍・学習したモデル・ミックスの評価・シートの写し・
        音源分離などのキャッシュ（書き出したミックスと加工した音は作り直せるので写さない）
  設定  元の data/settings.json があればそれ。無ければ（設定ファイルが無かった頃の版）、元の backend/sheet.py に
        書かれたシートの場所を読んで、この版の設定にする。元の版は YouTube から取り込んでいたので、
        リンクからの追加も有効にする（--no-link で有効にしない）

DB の中の音源・解析結果の場所は、この AutoDJ の data/ を指すように書き換える。
macOS では APFS の複製（cp -c）を使うので、ディスクの容量はほとんど増えない。
"""
import ast
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

from .config import DATA_DIR

ITEMS = ["audio", "analysis", "autodj.sqlite3", "jackets", "checks", "model", "feedback.jsonl", "link_model.json",
         "sheet", "tempo_model.json", "cache/stems", "cache/feel"]
SKIP = {"incoming"}          # 取り込み途中の一時ファイル


def _size(p):
    if p.is_file():
        return p.stat().st_size
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def plan(src):
    """[(名前, 元, 先, バイト数)]（元にあるものだけ）"""
    src = Path(src).expanduser().resolve()
    sdata = src / "data"
    if not sdata.is_dir():
        raise FileNotFoundError(f"{src} に data/ がありません（AutoDJ のフォルダを指定してください）")
    if src == DATA_DIR.parent.resolve():
        raise ValueError("引き継ぎ元が、この AutoDJ 自身です")
    return [(name, sdata / name, DATA_DIR / name, _size(sdata / name)) for name in ITEMS if (sdata / name).exists()]


def _copy(a, b):
    b.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        if a.is_dir():
            b.mkdir(parents=True, exist_ok=True)
            for child in a.iterdir():
                if child.name not in SKIP and child.name != ".DS_Store":
                    _copy(child, b / child.name)
            return
        if subprocess.run(["cp", "-c", "-p", str(a), str(b)], capture_output=True).returncode == 0:
            return
    if a.is_dir():
        shutil.copytree(a, b, dirs_exist_ok=True, ignore=shutil.ignore_patterns(*SKIP, ".DS_Store"))
    else:
        shutil.copy2(a, b)


def settings_from(src):
    """元の設定。settings.json があればそれ、無ければ元の backend/sheet.py の定数から作る"""
    src = Path(src).expanduser().resolve()
    p = src / "data" / "settings.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8")), "settings.json"
    sp = src / "backend" / "sheet.py"
    if not sp.exists():
        return {}, None
    consts = {}
    for node in ast.parse(sp.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                consts[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                pass
    out = {}
    if consts.get("DEFAULT_SHEET_ID"):
        tabs = consts.get("TABS") or {}
        out.update(sheet_id=consts["DEFAULT_SHEET_ID"], songs_gid=tabs.get("songs"), videos_gid=tabs.get("videos"))
    if consts.get("STRUCTURE_SHEET_ID"):
        out.update(structure_sheet_id=consts["STRUCTURE_SHEET_ID"], structure_gid=consts.get("STRUCTURE_GID"),
                   team_songs_gid=consts.get("TEAM_SONGS_GID"))
    if consts.get("EXTRA_ARTISTS"):
        out["extra_artists"] = consts["EXTRA_ARTISTS"]
    out["link_import"] = True          # 設定ファイルの無い版は YouTube から取り込んでいた
    return out, "backend/sheet.py"


def _repoint_db(db_path, old_data):
    """DB の file_path / analysis_path を、元の data/ からこの data/ に書き換える。戻り値: 書き換えた行数"""
    con = sqlite3.connect(db_path)
    n = 0
    old = str(old_data)
    for tid, fp, ap in con.execute("SELECT id, file_path, analysis_path FROM tracks").fetchall():
        nfp = str(DATA_DIR) + fp[len(old):] if fp and fp.startswith(old) else fp
        nap = str(DATA_DIR) + ap[len(old):] if ap and ap.startswith(old) else ap
        if (nfp, nap) != (fp, ap):
            con.execute("UPDATE tracks SET file_path=?, analysis_path=? WHERE id=?", (nfp, nap, tid))
            n += 1
    con.commit()
    con.close()
    return n


def run(src, dry_run=False, force=False, link=True, log=print):
    from . import settings
    src = Path(src).expanduser().resolve()
    items = plan(src)
    conf, conf_from = settings_from(src)
    if not link:
        conf["link_import"] = False
    exists = [name for name, _, dst, _ in items if dst.exists() and (dst.is_file() or any(dst.iterdir()))]
    log(f"引き継ぎ元: {src}")
    for name, _, dst, size in items:
        log(f"  {name:<18} {size / 1e6:8.1f} MB{'  （こちらにもう有ります）' if name in exists else ''}")
    if conf:
        shown = {k: ("…" if k == "extra_artists" else v) for k, v in conf.items()}
        log(f"  設定（{conf_from} から）: {shown}")
    if dry_run:
        log("（--dry-run なので写していません）")
        return {"items": [i[0] for i in items], "settings": conf, "copied": False}
    if exists and not force:
        raise FileExistsError(f"この AutoDJ にもうデータがあります（{', '.join(exists)}）。"
                              "上書きしてよければ --force を付けてください")
    for name, a, b, _ in items:
        log(f"  写しています: {name}")
        _copy(a, b)
    n = _repoint_db(DATA_DIR / "autodj.sqlite3", src / "data") if (DATA_DIR / "autodj.sqlite3").exists() else 0
    if conf:
        settings.save({k: v for k, v in conf.items() if k in settings.DEFAULTS})
    log(f"引き継ぎました（DB の音源の場所を {n} 曲ぶん書き換え）。python -m backend.app で起動できます")
    return {"items": [i[0] for i in items], "settings": conf, "copied": True, "repointed": n}
