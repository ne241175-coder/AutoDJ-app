"""AutoDJ コマンドライン（Phase 0〜1）。

使い方:
  python -m backend.cli ingest URL [URL...] -g J-pop -s "set01"     YouTubeから取り込み
  python -m backend.cli add FILE [FILE...] -g Rock -s "set01"        手元ファイルを取り込み
  python -m backend.cli analyze --all | --set set01 | ID [ID...]     解析（-f で再解析）
  python -m backend.cli list [--set set01]                           一覧
  python -m backend.cli show ID                                      解析結果の詳細
  python -m backend.cli tag ID -g "J-pop,Rock"                       ジャンル変更
  python -m backend.cli evaluate truth.json                          手付け正解と比較
  python -m backend.cli genres                                       使えるジャンル
  python -m backend.cli feedback                                     集まった評価と、いまの重み
  python -m backend.cli learn-links [--memos] [--reset]              評価から、つなぎ目の点数の重みを学習
  python -m backend.cli genre ID ['Rock, Funk']                      ジャンルのおすすめを見る・付ける（--evaluate で答え合わせ）
  python -m backend.cli add-song ファイル|URL [--title 曲名] [-g ジャンル] [--route A B C]   曲を1曲追加して解析（画面の「曲を追加」と同じ。
                                                                     URL は設定でリンクからの追加を有効にしたときだけ）
  python -m backend.cli import-from ~/dev/AutoDJ [--dry-run]                以前の AutoDJ のデータと設定を引き継ぐ
  python -m backend.cli routes [--delete ID]                         画面で足したルートの一覧・削除
"""
import argparse
import sys
from pathlib import Path

from .config import GENRES
from .db import connect, normalize_genres


def _fmt_time(sec):
    return f"{int(sec // 60)}:{sec % 60:04.1f}"


def cmd_ingest(a):
    from .ingest import ingest_urls
    for tid, title, new in ingest_urls(a.urls, a.genre, a.set, playlist=a.playlist):
        print(f"[{tid}] {'追加' if new else '既存'}: {title}")


def cmd_add(a):
    from .ingest import ingest_files
    for tid, title, new in ingest_files(a.files, a.genre, a.set, copy=not a.no_copy):
        print(f"[{tid}] {'追加' if new else '既存'}: {title}")


def cmd_analyze(a):
    from .library import analyze_track
    con = connect()
    if a.all:
        ids = [r["id"] for r in con.execute("SELECT id FROM tracks ORDER BY id")]
    elif a.set:
        ids = [r["id"] for r in con.execute(
            "SELECT t.id FROM tracks t JOIN sets s ON t.set_id=s.id WHERE s.name=? ORDER BY t.id", (a.set,))]
    else:
        ids = a.ids
    if not ids:
        print("対象の曲がありません")
        return
    for i, tid in enumerate(ids, 1):
        title = con.execute("SELECT title FROM tracks WHERE id=?", (tid,)).fetchone()
        print(f"({i}/{len(ids)}) [{tid}] {title['title'] if title else '?'}")
        try:
            r = analyze_track(tid, con=con, force=a.force, verbose=True)
            print(f"   → {r['tempo']['bpm']} BPM / {r['key']['name']} ({r['key']['camelot']}) / "
                  f"{len(r['structure']['sections'])} セクション / {r['elapsed_sec']}s")
            if r["structure"].get("notice"):
                print(f"   ⚠ {r['structure']['notice']}（show {tid} で確認してください）")
        except Exception as e:  # 1曲の失敗で全体を止めない
            print(f"   × 失敗: {e}")


def cmd_list(a):
    con = connect()
    q = """SELECT t.*, s.name AS set_name FROM tracks t LEFT JOIN sets s ON t.set_id=s.id"""
    rows = con.execute(q + (" WHERE s.name=?" if a.set else "") + " ORDER BY t.id",
                       (a.set,) if a.set else ()).fetchall()
    print(f"{'ID':>3}  {'BPM':>6}  {'Key':<10} {'Cam':<4} {'Genre':<14} {'Set':<8} Title")
    for r in rows:
        print(f"{r['id']:>3}  {r['bpm'] or '-':>6}  {r['key_name'] or '-':<10} {r['camelot'] or '-':<4} "
              f"{r['genre']:<14} {r['set_name'] or '-':<8} {r['title']}")


def cmd_show(a):
    from .library import load_analysis
    r = load_analysis(a.id)
    if r is None:
        print("未解析です（analyze を実行してください）")
        return
    t, k, st = r["tempo"], r["key"], r["structure"]
    print(f"長さ {_fmt_time(r['duration'])}  音の開始 {r['music_start']}s")
    print(f"BPM {t['bpm']}  {'固定テンポ（等間隔グリッド）' if t['stable'] else '可変テンポ（揺れに追従）'}"
          f"  一致度 {t['grid_consistency']}  候補 {t['candidates']}")
    if t.get("uncertain_beat_ranges"):
        print(f"  拍が不確かな区間: {t['uncertain_beat_ranges']}")
    print(f"拍子 {r['meter']}/4  小節頭の確信度 {r['downbeat_confidence']}  小節数 {len(r['bars'])}")
    print(f"Key {k['name']} ({k['camelot']})  確信度 {k['confidence']}"
          f"{'  ※相対調と紛らわしい' if k['relative_ambiguous'] else ''}  チューニング {k['tuning_cents']}c")
    print(f"  候補: " + ", ".join(f"{c['key']}({c['camelot']})" for c in k["candidates"]))
    if k["modulates"]:
        print("  転調: " + " → ".join(f"{_fmt_time(m['start'])} {m['camelot']}" for m in k["timeline"]))
    print(f"構造（フレーズ位相 {st.get('phrase_offsets')}）")
    for s in st["sections"]:
        grid = "16" if s["on_grid16"] else "8" if s["on_grid8"] else "4" if s["on_grid4"] else "-"
        bar = "█" * int(round(s["energy"] * 10))
        print(f"  bar {s['start_bar']:>3}-{s['end_bar']:<3} {_fmt_time(s['start']):>7}  "
              f"{s['role']:<7} [{s['group']}] grid:{grid:<2} {bar}")


def cmd_tag(a):
    con = connect()
    g = normalize_genres(a.genre)
    con.execute("UPDATE tracks SET genre=? WHERE id=?", (",".join(g), a.id))
    con.commit()
    print(f"[{a.id}] ジャンル → {', '.join(g)}")


def cmd_evaluate(a):
    from .evaluate import evaluate
    print(evaluate(a.truth))


def cmd_sheet_sync(a):
    from .sheet import fetch_csv, load
    if not a.offline:
        paths = fetch_csv(a.sheet_id)
        print("取得:", ", ".join(str(p) for p in paths.values()))
    structure, lst = load()
    print(f"構成入力: {len(structure)} 曲（終了まで入力済み） / 曲リスト: {len(lst['routes'])} 行, 曲 {len(lst['songs'])} 種類")
    n = sum(1 for r in lst["routes"] if r["link_mid_leaf"])
    print(f"つなぎメモ（中間曲→曲名）の秒数を読めた行: {n}")


def cmd_sheet_import(a):
    from .teamsheet import import_new
    todo, done = import_new(dry_run=a.dry_run)
    if a.dry_run:
        print(f"--- 新しい曲 {len(todo)} 曲（--dry-run なので取り込んでいません）")
    else:
        print(f"--- {len(done)}/{len(todo)} 曲を取り込みました。続けて structure-draft で構成の下書きを出せます")


def cmd_structure_draft(a):
    from .teamsheet import draft_rows, missing_drafts, to_tsv
    if a.id:
        rows, waiting = draft_rows(a.id), []
    else:
        rows, waiting = missing_drafts()
    if waiting:
        print(f"# 解析がまだの曲（先に sheet-import）: {', '.join(waiting)}", file=sys.stderr)
    tsv = to_tsv(rows)
    if a.out:
        Path(a.out).write_text(tsv + "\n", encoding="utf-8")
    if a.copy:
        import subprocess
        subprocess.run(["pbcopy"], input=tsv.encode("utf-8"), check=True)
    if not a.out and not a.copy:
        print(tsv)
    n = len({r[0] for r in rows})
    print(f"# {n} 曲・{len(rows)} 行。シートの「構成」タブの一番下の A 列に貼ってください"
          + ("（クリップボードにコピー済み）" if a.copy else ""), file=sys.stderr)


def cmd_sheet_fetch(a):
    from .fetch_songs import fetch_all
    rows = fetch_all(only=a.only or None, dry_run=a.dry_run, reselect=a.reselect)
    ok = sum(r["status"] in ("downloaded", "already", "selected") for r in rows)
    print(f"--- {ok}/{len(rows)} 曲。選んだ動画は data/sheet/downloads.csv（違えば video_id を正しいIDに、status を manual にして再実行）")


def cmd_sheet_pick(a):
    from .fetch_songs import set_manual
    vid = set_manual(a.song, a.url)
    print(f"「{a.song}」→ 動画 {vid} を手動指定しました。sheet-fetch --only \"{a.song}\" でダウンロードできます")


def _print_genre_suggest(j):
    if j.get("genre_suggest"):
        print("  ジャンルのおすすめ: " + " / ".join(f"{x['genre']}（{x['why']}）" for x in j["genre_suggest"][:4]))
        print(f"  付けるとき: python -m backend.cli genre {j['track_id']} 'ジャンル'")


def cmd_genre(a):
    from . import bridges
    from .genreguess import evaluate, suggest
    con = connect()
    if a.evaluate:
        r = evaluate(con)
        print(f"答え合わせ（{r['n']} 曲）: おすすめ 平均逆順位 {r['mrr']}・上位3つに正解 {r['top3']}曲 ／ "
              f"よく使う順だけ {r['baseline_mrr']}・{r['baseline_top3']}曲")
        return
    if a.genres is not None:
        g = bridges.set_genres(a.id, a.genres, con)
        print(f"ジャンル: {'・'.join(sorted(g['genres'])) or '（なし）'}")
        return
    for x in suggest(a.id, con)["items"]:
        print(f"  {x['genre']:<12} {x['why']}{'（' + '・'.join(x['examples']) + '）' if x['examples'] else ''}")


def cmd_add_song(a):
    from pathlib import Path
    from . import addsong
    title, artist = a.title, a.artist
    if Path(a.url).expanduser().is_file():          # 手元のファイル
        j = addsong.submit_file(Path(a.url).expanduser(), title, artist, a.route, run_now=True, genres=a.genre)
        if j["stage"] == "error":
            raise RuntimeError(j["error"])
        print(f"[{j['track_id']}] {j['title']}: {j['message']}")
        _print_genre_suggest(j)
        return
    if not title:
        info = addsong.lookup(a.url)
        title, artist = info["title"], artist or info["artist"]
        if info.get("source"):
            src = info["source"]
            print(f"{src['name']}: {src['artist']} - {src['title']}（{src['duration'] or '?'}秒）")
        print(f"動画: {info['video_title']}（{info['channel']}・{info['duration'] or '?'}秒）→ 曲名「{title}」")
    j = addsong.submit(a.url, title, artist, a.route, run_now=True, genres=a.genre)
    if j["stage"] == "error":
        raise RuntimeError(j["error"])
    print(f"[{j['track_id']}] {title}: {j['message']}")
    _print_genre_suggest(j)


def cmd_import_from(a):
    from .migrate import run
    run(a.src, dry_run=a.dry_run, force=a.force, link=not a.no_link)


def cmd_sheet_push(a):
    from . import sheetpush
    if a.setup:
        sheetpush.save_config(*a.setup)
        print(f"保存しました: {sheetpush.CONFIG}（アプリを起動していれば、次の同期から書き足します）")
    if not sheetpush.config():
        print("まだ設定がありません: python -m backend.cli sheet-push --setup \"ウェブアプリの URL\" \"合言葉\"（sheets/autodj.gs の説明を参照）")
        return
    from .sheet import fetch_csv
    fetch_csv()
    rows = sheetpush.pending(connect())
    print(f"シートに無い曲: {len(rows)} 曲" + (f"（{', '.join(r['title'] for r in rows[:10])}{' …' if len(rows) > 10 else ''}）" if rows else ""))
    if rows and not a.dry_run:
        added = sheetpush.push_pending(limit=None if a.all else sheetpush.MAX_AUTO)
        st = sheetpush.status()
        print(f"書き足しました: {len(added)} 曲" if st["ok"] else f"失敗: {st['error']}")


def cmd_routes(a):
    from .db import delete_route, list_routes
    con = connect()
    if a.delete:
        print("消しました" if delete_route(con, a.delete) else f"ID {a.delete} のルートはありません")
        return
    rows = list_routes(con)
    if not rows:
        print("画面で足したルートはまだありません")
    for r in rows:
        print(f"{r['id']:>3}  {r['root']} → {r['middle']} → {r['leaf']}")


def cmd_plan(a):
    from .mixplan import build_plan, describe, save_plan
    plan = build_plan(a.songs, min_sec=a.min_sec, use_sheet=not a.no_sheet, chorus_grace=a.chorus_grace,
                      styles=a.styles.split(",") if a.styles else None,
                      match_bpm=not a.no_match_bpm, match_key=not a.no_match_key)
    print(describe(plan))
    if a.out:
        save_plan(plan, a.out)
        print(f"保存: {a.out}")
    if a.render:
        from .render import render
        mp3, cue = render(plan, a.render)
        print(f"書き出し: {mp3}（目次 {cue}）")


def cmd_render(a):
    import json
    from .render import render
    plan = json.load(open(a.plan, encoding="utf-8"))
    mp3, cue = render(plan, a.out)
    print(f"書き出し: {mp3}（目次 {cue}）")


def cmd_sheet_eval(a):
    from .evaluate import evaluate_sheet
    print(evaluate_sheet())


def cmd_learn(a):
    from .learn import learn
    learn(truth_json=a.truth, threshold=a.threshold, min_confidence=a.min_confidence)


def cmd_feedback(a):
    from . import linkmodel as lm
    recs = lm.load_feedback()
    n_links = sum(len(r.get("links", [])) for r in recs)
    good = sum(1 for r in recs for l in r.get("links", []) if l.get("rating") == "good")
    bad = sum(1 for r in recs for l in r.get("links", []) if l.get("rating") == "bad")
    pick = sum(1 for r in recs for l in r.get("links", []) if l.get("better"))
    print(f"評価 {len(recs)} 回分（つなぎ目 {n_links}: 良い {good} / 微妙 {bad} / 別の候補を選んだ {pick}）")
    rs = lm.reason_summary(recs)
    if rs["bad"]:
        print(f"「微妙」{rs['bad']} 件のうち理由つき {rs['with_reason']} 件: "
              + "  ".join(f"{lm.REASONS[k]['label']} {n}" for k, n in sorted(rs["counts"].items(), key=lambda x: -x[1]) if n))
        con = connect()
        titles = {r["id"]: r["title"] for r in con.execute("SELECT id, title FROM tracks")}
        sus = [(titles.get(sid, sid), r) for sid, r in rs["songs"].items() if set(r) & lm.ANALYSIS_REASONS]
        if sus:
            print("解析（拍・構成）を確かめた方がよい曲（画面の ☰ →「構成を確かめる」）: "
                  + "、".join(f"{t}（{'・'.join(lm.REASONS[k]['label'] for k in r if k in lm.ANALYSIS_REASONS)}）" for t, r in sus))
    info = lm.model_info()
    print(f"いまの重み: {'学習した値' if info['source'] == 'learned' else '手で決めた値'}")
    if info["source"] == "learned":
        m = lm.load_model()
        print(lm.describe_weights(m["weights"]))
        if m.get("accuracy"):
            acc = m["accuracy"]
            print(f"評価1回分ずつ外した答え合わせ: 学習 {acc['learned']:.0%} / 手で決めた値 {acc['default']:.0%}"
                  f"（{acc['groups']} 回分）")


def cmd_bridges(a):
    from .bridges import bridges
    from .db import connect
    con = connect()
    row = con.execute("SELECT id FROM tracks WHERE id=? OR title=?", (a.song if a.song.isdigit() else -1, a.song)).fetchone()
    if row is None:
        raise SystemExit(f"曲が見つかりません: {a.song}")
    r = bridges(row["id"], limit=a.limit)
    f = r["from"]
    print(f"{f['title']}（{'・'.join(f['genres']) or 'ジャンル不明'}・{f['groove_name'] or '-'}）から、別のジャンルへのブリッジ候補:")
    for x in r["items"]:
        print(f"  {x['score']:.2f}  {x['title']}（{'・'.join(x['new_genres']) or '-'}）  {' / '.join(x['why']) or '-'}")


def cmd_contribute_pull(a):
    from . import collected
    if a.setup:
        collected.save_admin(*a.setup)
        print(f"保存しました: {collected.ADMIN}")
    if not a.summary:
        n = collected.pull()
        print("取ってきました: " + ("、".join(f"{k} {v} 件" for k, v in n.items()) if n else "新しいものはありません"))
    s = collected.summary()
    print(f"集まった学習データ: 構成 {s['songs']} 曲・拍 {s['tempos']} 曲・つなぎの評価 {s['feedback']} 回分（{s['clients']} 人から）")
    print("→ learn・learn-links で、これも使って学び直します。良くなったら models-bundle で同梱モデルにします")


# 学び直したモデル（data/）→ 配布する同梱モデル（backend/）
BUNDLE = [("model/boundary{v}.json", "analysis/default_boundary_model{v}.json"),
          ("model/chorus{v}.json", "analysis/default_chorus_model{v}.json"),
          ("model/labels{v}.json", "analysis/default_label_params{v}.json"),
          ("model/roles{v}.json", "analysis/default_role_model{v}.json")]


def cmd_models_bundle(a):
    import shutil
    from pathlib import Path
    from .config import DATA_DIR
    backend = Path(__file__).resolve().parent
    pairs = [(DATA_DIR / s.format(v=v), backend / d.format(v=v)) for s, d in BUNDLE for v in ("", "_nostem")]
    pairs.append((DATA_DIR / "link_model.json", backend / "default_link_model.json"))
    for src, dst in pairs:
        if not src.exists():
            print(f"  ない（学習していない）: {src.relative_to(DATA_DIR)}")
            continue
        print(f"  {src.relative_to(DATA_DIR)} → backend/{dst.relative_to(backend)}")
        if not a.dry_run:
            shutil.copyfile(src, dst)
    print("（--dry-run なので書き換えていません）" if a.dry_run else "同梱モデルを書き換えました。テストを通してからコミットしてください")


def cmd_learn_links(a):
    from . import linkmodel as lm
    if a.reset:
        if lm.MODEL_PATH.exists():
            lm.MODEL_PATH.unlink()
        print("学習した重みを消しました（手で決めた値に戻ります）")
        return
    extra = lm.memo_pairs() if a.memos else []
    if a.memos:
        print(f"シートのつなぎメモから {len(extra)} ペア")
    r = lm.learn(extra_pairs=extra, min_pairs=a.min_pairs)
    if not r["saved"]:
        print(r["message"])
        return
    print(f"学習しました（ペア {r['n_pairs']}、評価 {r['n_feedback']} 回分）→ {lm.MODEL_PATH}")
    print(lm.describe_weights(r["weights"]))
    ta = r["train_agreement"]
    print(f"学習に使ったペアでの一致率: 学習 {ta['learned']:.0%} / 手で決めた値 {ta['default']:.0%}")
    if r.get("accuracy"):
        acc = r["accuracy"]
        print(f"1回分ずつ外した答え合わせ: 学習 {acc['learned']:.0%} / 手で決めた値 {acc['default']:.0%}（{acc['groups']} 回分）")


def main(argv=None):
    p = argparse.ArgumentParser(prog="autodj", description="AutoDJ（取り込み・解析）")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("ingest", help="YouTube URL から取り込み")
    s.add_argument("urls", nargs="+")
    s.add_argument("-g", "--genre", required=True, help=f"例: J-pop / 複数は 'J-pop,Rock'（{', '.join(GENRES)}）")
    s.add_argument("-s", "--set", help="セット名（約10曲の単位）")
    s.add_argument("--playlist", action="store_true", help="プレイリストURLを丸ごと取り込む")
    s.set_defaults(fn=cmd_ingest)

    s = sub.add_parser("add", help="手元の音源ファイルを取り込み")
    s.add_argument("files", nargs="+")
    s.add_argument("-g", "--genre", required=True)
    s.add_argument("-s", "--set")
    s.add_argument("--no-copy", action="store_true", help="data/audio に複製せず元の場所を参照")
    s.set_defaults(fn=cmd_add)

    s = sub.add_parser("analyze", help="解析")
    s.add_argument("ids", nargs="*", type=int)
    s.add_argument("--all", action="store_true")
    s.add_argument("--set")
    s.add_argument("-f", "--force", action="store_true", help="解析済みでもやり直す")
    s.set_defaults(fn=cmd_analyze)

    s = sub.add_parser("list", help="曲一覧")
    s.add_argument("--set")
    s.set_defaults(fn=cmd_list)

    s = sub.add_parser("show", help="解析結果の詳細")
    s.add_argument("id", type=int)
    s.set_defaults(fn=cmd_show)

    s = sub.add_parser("tag", help="ジャンルを変更")
    s.add_argument("id", type=int)
    s.add_argument("-g", "--genre", required=True)
    s.set_defaults(fn=cmd_tag)

    s = sub.add_parser("evaluate", help="手付け正解と比較して精度を出す")
    s.add_argument("truth")
    s.set_defaults(fn=cmd_evaluate)

    s = sub.add_parser("sheet-sync", help="スプレッドシートを取り込む（構成・つなぎメモ）")
    s.add_argument("--sheet-id", default=None, help="曲リストのシートの URL か ID（省略すると設定の sheet_id）")
    s.add_argument("--offline", action="store_true", help="data/sheet/*.csv を読み直すだけ")
    s.set_defaults(fn=cmd_sheet_sync)

    s = sub.add_parser("sheet-import", help="「ジャンル横断」シートの曲リストで、まだ無い曲を YouTube から取り込んで解析")
    s.add_argument("--dry-run", action="store_true", help="取り込む曲を表示するだけ")
    s.set_defaults(fn=cmd_sheet_import)

    s = sub.add_parser("structure-draft", help="構成が未入力の曲の下書き（自動解析の区切り）を、シートに貼れる形で出す")
    s.add_argument("--id", type=int, help="この曲だけ（track id）")
    s.add_argument("--out", help="TSV ファイルに書く")
    s.add_argument("--copy", action="store_true", help="クリップボードにコピー（mac）")
    s.set_defaults(fn=cmd_structure_draft)

    s = sub.add_parser("sheet-fetch", help="シートの曲を YouTube から一括取り込み（長さが合う動画を自動選択）")
    s.add_argument("--only", nargs="*", help="この曲名だけ")
    s.add_argument("--dry-run", action="store_true", help="選ぶ動画を表示するだけ")
    s.add_argument("--reselect", action="store_true", help="取り込み済みの曲も選び直す（status=manual の行は維持）")
    s.set_defaults(fn=cmd_sheet_fetch)

    s = sub.add_parser("sheet-pick", help="ある曲に使う YouTube 動画を手で指定する")
    s.add_argument("song", help="シートの曲名（例: 青成功でいいじゃない）")
    s.add_argument("url", help="YouTube の URL または動画ID")
    s.set_defaults(fn=cmd_sheet_pick)

    s = sub.add_parser("add-song", help="曲を1曲追加（ファイルの読み込み or ダウンロード → DB登録 → 解析）")
    s.add_argument("url", help="手元の音源ファイル、または（リンクからの追加を有効にしたとき）YouTube・Spotify・Apple Music の曲のリンク")
    s.add_argument("--title", help="曲名（省略すると動画の題名から推測）")
    s.add_argument("--artist")
    s.add_argument("--route", nargs=3, metavar=("1曲目", "2曲目", "3曲目"), help="曲選びに出すルート（この曲を含める）")
    s.add_argument("-g", "--genre", help="ジャンル（自由に書ける。複数は 'Rock, Funk'。省略するとおすすめを表示）")
    s.set_defaults(fn=cmd_add_song)

    s = sub.add_parser("genre", help="曲のジャンルのおすすめを見る・ジャンルを付ける")
    s.add_argument("id", type=int, nargs="?", default=0)
    s.add_argument("genres", nargs="?", help="付けるジャンル（'Rock, Funk'。'' で元に戻す）。省略するとおすすめを表示")
    s.add_argument("--evaluate", action="store_true", help="おすすめの答え合わせ（1曲ずつ隠して当てる）")
    s.set_defaults(fn=cmd_genre)

    s = sub.add_parser("import-from", help="別の AutoDJ（以前の版など）のデータと設定を引き継ぐ")
    s.add_argument("src", help="引き継ぎ元の AutoDJ のフォルダ（例: ~/dev/AutoDJ）")
    s.add_argument("--dry-run", action="store_true", help="何を写すかだけ表示する")
    s.add_argument("--force", action="store_true", help="こちらにデータがあっても上書きする")
    s.add_argument("--no-link", action="store_true", help="リンクからの追加を有効にしない")
    s.set_defaults(fn=cmd_import_from)

    s = sub.add_parser("routes", help="画面で足したルートの一覧（--delete ID で削除）")
    s.add_argument("--delete", type=int)
    s.set_defaults(fn=cmd_routes)

    s = sub.add_parser("plan", help="曲順からつなぎ位置と再生区間を決める（ファイルは切らない）")
    s.add_argument("songs", nargs="+", help="曲名 または ID（流す順）")
    s.add_argument("--min-sec", type=float, default=90.0, help="1曲を流す最低秒数（既定90）")
    s.add_argument("--chorus-grace", type=float, default=15.0, help="サビ終わりで出るときは最低秒数をこれだけ短くしてよい（既定15）")
    s.add_argument("--no-sheet", action="store_true", help="シートの構成・つなぎメモを使わず自動解析だけで決める")
    s.add_argument("--styles", help="つなぎ方をつなぎ目の順にカンマ区切りで（auto/fade/cut 例: fade,cut）")
    s.add_argument("--no-match-bpm", action="store_true", help="入る曲のテンポを出る曲に合わせない")
    s.add_argument("--no-match-key", action="store_true", help="入る曲のキーを出る曲に合わせない（移調しない）")
    s.add_argument("-o", "--out", help="計画を JSON で保存")
    s.add_argument("--render", metavar="MIX.mp3", help="そのままミックスを書き出す")
    s.set_defaults(fn=cmd_plan)

    s = sub.add_parser("render", help="計画 JSON からミックスを書き出す")
    s.add_argument("plan")
    s.add_argument("-o", "--out", default="mix.mp3")
    s.set_defaults(fn=cmd_render)

    s = sub.add_parser("bridges", help="別のジャンルの曲へのブリッジ候補（テンポ・キー・ノリの近さ）")
    s.add_argument("song", help="曲名か ID")
    s.add_argument("--limit", type=int, default=10)
    s.set_defaults(fn=cmd_bridges)
    s = sub.add_parser("sheet-eval", help="シートの構成を正解として自動構造解析を採点")
    s.set_defaults(fn=cmd_sheet_eval)

    s = sub.add_parser("learn", help="シートの構成（と truth.json）を正解に、区切り確率モデルを学習する")
    s.add_argument("--truth", help="truth.json（任意。シートの構成に加えて使う）")
    s.add_argument("--threshold", type=float, default=None,
                   help="この確率未満の区切りは採らない（既定: 答え合わせで一番良い値を自動で選ぶ）")
    s.add_argument("--min-confidence", type=float, default=0.0,
                   help="信頼度（正解の見込み）がこれ未満の区切りを捨てる。例 0.75（既定0 = 捨てない）")
    s.set_defaults(fn=cmd_learn)

    s = sub.add_parser("feedback", help="集まった評価と、いま使っている重みを表示")
    s.set_defaults(fn=cmd_feedback)

    s = sub.add_parser("learn-links", help="評価から、つなぎ目の点数の重みを学習する")
    s.add_argument("--memos", action="store_true", help="シートのつなぎメモもお手本に加える")
    s.add_argument("--min-pairs", type=int, default=3)
    s.add_argument("--reset", action="store_true", help="学習した重みを消して、手で決めた値に戻す")
    s.set_defaults(fn=cmd_learn_links)

    s = sub.add_parser("contribute-pull", help="（開発者）ほかの人から集まった学習データを、受付のシートから取ってくる")
    s.add_argument("--setup", nargs=2, metavar=("URL", "合言葉"), help="受付のウェブアプリの URL と取り出しの合言葉を保存する")
    s.add_argument("--summary", action="store_true", help="取ってこないで、手元にある分の数だけ出す")
    s.set_defaults(fn=cmd_contribute_pull)

    s = sub.add_parser("models-bundle", help="（開発者）学び直したモデルを、配布する同梱モデル（backend/）にする")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_models_bundle)

    s = sub.add_parser("sheet-push", help="アプリにあってシートの曲リストに無い曲を、シートに書き足す")
    s.add_argument("--setup", nargs=2, metavar=("URL", "合言葉"), help="シートのウェブアプリの URL と合言葉を保存する")
    s.add_argument("--dry-run", action="store_true", help="書き足す曲を表示するだけ")
    s.add_argument("--all", action="store_true", help=f"{20} 曲より多くても書き足す（ふつうは止める）")
    s.set_defaults(fn=cmd_sheet_push)

    s = sub.add_parser("genres", help="使えるジャンル一覧")
    s.set_defaults(fn=lambda a: print(", ".join(GENRES)))

    a = p.parse_args(argv)
    try:
        a.fn(a)
    except (ValueError, KeyError, FileNotFoundError, FileExistsError, RuntimeError, PermissionError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
