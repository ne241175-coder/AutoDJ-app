/**
 * AutoDJ の「問い合わせ・学習データの受付」用 Apps Script（開発者のスプレッドシートに入れる。チームの曲リストのシートとは別）。
 *
 * 受け取るもの（AutoDJ の backend/contribute.py が送る）
 *   inquiry   問い合わせ → 「問い合わせ」タブに1行
 *   check / tempo / feedback / reasons   学習データ（使う人が「送ってよい」を選んだときだけ）
 *             → 中身は Google ドライブのフォルダ「AutoDJ 受付データ」に JSON で保存し、「学習データ」タブに1行
 *
 * 入れ方（最初の1回だけ）
 *   1. 新しいスプレッドシートを作り、「拡張機能」→「Apps Script」→ このファイルの中身を貼って保存
 *   2. 関数「setup」を選んで ▶ 実行 → 許可 → 出てきた「取り出しの合言葉」を控える（開発者だけが使う。配布しない）
 *   3. 右上「デプロイ」→「新しいデプロイ」→ 種類「ウェブアプリ」、実行ユーザー「自分」、アクセス「全員」→ デプロイ
 *   4. ウェブアプリの URL を、AutoDJ の backend/contribute_endpoint.txt に書いて配布する
 *   （問い合わせが届いたら、このシートの持ち主の Gmail に知らせる。最初に関数「testNotify」を ▶ 実行して
 *    メールを送る許可を出す。止めるときは NOTIFY を false に）
 *   5. 集まったデータを取り出すとき（開発者の PC で）:
 *        python -m backend.cli contribute-pull --setup "URL" "取り出しの合言葉"   （最初の1回）
 *        python -m backend.cli contribute-pull
 *   （このファイルを書き換えたら「デプロイを管理」→ 編集 → バージョン「新バージョン」で出し直す。URL は変わらない）
 */

const INQ = '問い合わせ';
const DATA = 'データ';
const FOLDER = 'AutoDJ 受付データ';
const INQ_HEAD = ['受け付けた日時', '受付番号', '種類', '内容', '返信先（任意）', '画面・曲', 'バージョン', '使う人の番号', '対応'];
const DATA_HEAD = ['受け付けた日時', '受付番号', '種類', '曲名', 'アーティスト', '概要', 'バージョン', '使う人の番号', 'ファイル'];
const KINDS = ['check', 'tempo', 'feedback', 'reasons'];
const NOTIFY = true;                     // 問い合わせが届いたらメールで知らせる
const NOTIFY_PER_HOUR = 20;              // 知らせるメールは 1時間にこれまで（いたずらで受信箱が埋まらないように）
const MAX_BYTES = 3 * 1024 * 1024;       // 1件の大きさの上限
const PER_HOUR = 300;                    // 1人（client）あたり 1時間に受け付ける件数

function setup() {
  const ss = SpreadsheetApp.getActive();
  sheet_(INQ, INQ_HEAD);
  sheet_(DATA, DATA_HEAD);
  folder_();
  const props = PropertiesService.getScriptProperties();
  let key = props.getProperty('ADMIN_KEY');
  if (!key) {
    key = Utilities.getUuid().replace(/-/g, '');
    props.setProperty('ADMIN_KEY', key);
  }
  const msg = `取り出しの合言葉: ${key}\n（開発者だけが使います。配布するファイルには入れないでください）\n\n` +
    '次に「デプロイ」→「新しいデプロイ」→ ウェブアプリ（実行: 自分 / アクセス: 全員）でデプロイしてください。';
  try {
    SpreadsheetApp.getUi().alert('AutoDJ 受付', msg, SpreadsheetApp.getUi().ButtonSet.OK);
  } catch (e) {
    Logger.log(msg);
  }
  return ss.getUrl();
}

function sheet_(name, head) {
  const ss = SpreadsheetApp.getActive();
  let sh = ss.getSheetByName(name);
  if (!sh) sh = ss.insertSheet(name);
  if (sh.getLastRow() === 0 && head.length) {
    sh.appendRow(head);
    sh.setFrozenRows(1);
    sh.getRange(1, 1, 1, head.length).setFontWeight('bold').setBackground('#1f2a44').setFontColor('#ffffff');
  }
  return sh;
}

function folder_() {
  const it = DriveApp.getFoldersByName(FOLDER);
  return it.hasNext() ? it.next() : DriveApp.createFolder(FOLDER);
}

function json_(o) {
  return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON);
}

function str_(v, n) {
  return String(v == null ? '' : v).slice(0, n || 200);
}

function doPost(e) {
  const raw = e && e.postData ? e.postData.contents : '';
  if (!raw || raw.length > MAX_BYTES) return json_({ ok: false, error: '大きすぎるか、空です' });
  let item;
  try {
    item = JSON.parse(raw);
  } catch (err) {
    return json_({ ok: false, error: 'JSON が読めません' });
  }
  const kind = str_(item.kind, 20);
  const client = str_(item.client, 40).replace(/[^\w-]/g, '');
  const id = str_(item.id, 40).replace(/[^\w-]/g, '');
  const p = item.payload || {};
  if (!client || !id || (kind !== 'inquiry' && KINDS.indexOf(kind) < 0)) return json_({ ok: false, error: '形が違います' });

  // 送りすぎの防止（同じ人から 1時間に PER_HOUR 件まで）
  const cache = CacheService.getScriptCache();
  const ck = 'n_' + client;
  const n = Number(cache.get(ck) || 0);
  if (n >= PER_HOUR) return json_({ ok: false, error: 'しばらく時間をおいてください' });
  cache.put(ck, String(n + 1), 3600);

  const lock = LockService.getScriptLock();
  if (!lock.tryLock(30000)) return json_({ ok: false, error: '混んでいます（あとで送り直します）' });
  try {
    const now = new Date();
    if (kind === 'inquiry') {
      const sh = sheet_(INQ, INQ_HEAD);
      if (seen_(sh, id)) return json_({ ok: true, dup: true });
      sh.appendRow([now, id, str_(p.category, 40), str_(p.text, 4000), str_(p.email, 200),
        str_(JSON.stringify(p.context || {}), 1000), str_(item.app_version, 20), client, '']);
      notify_(id, p);
      return json_({ ok: true, id: id });
    }
    const sh = sheet_(DATA, DATA_HEAD);
    if (seen_(sh, id)) return json_({ ok: true, dup: true });
    const file = folder_().createFile(`${kind}_${id}.json`, raw, MimeType.PLAIN_TEXT);
    let summary = '';
    if (kind === 'check') summary = `${(p.sections || []).length} 区間`;
    if (kind === 'tempo') summary = `${(p.tempo || {}).bpm || '?'} BPM`;
    if (kind === 'feedback') summary = ((p.entry || {}).links || []).map((l) => l.rating === 'good' ? '良い' : l.rating === 'bad' ? '微妙' : '-').join(' ');
    if (kind === 'reasons') summary = (p.reasons || []).join(', ');
    sh.appendRow([now, id, kind, str_(p.title), str_(p.artist), summary, str_(item.app_version, 20), client, file.getId()]);
    return json_({ ok: true, id: id });
  } finally {
    lock.releaseLock();
  }
}

function seen_(sh, id) {
  const n = sh.getLastRow() - 1;
  if (n < 1) return false;
  const from = Math.max(2, sh.getLastRow() - 200);      // 送り直しの重複は、最近の行だけ見れば足りる
  return sh.getRange(from, 2, sh.getLastRow() - from + 1, 1).getValues().some((r) => r[0] === id);
}

/** 開発者が集まったデータを取り出す: ?key=合言葉&after=行番号&limit=件数 → {items: [{row, kind, data}], next} */
function doGet(e) {
  const q = (e && e.parameter) || {};
  const key = PropertiesService.getScriptProperties().getProperty('ADMIN_KEY');
  if (!key || q.key !== key) return json_({ ok: false, error: '合言葉が違います' });
  const sh = sheet_(DATA, DATA_HEAD);
  const after = Math.max(1, Number(q.after || 1));
  const limit = Math.min(50, Math.max(1, Number(q.limit || 20)));
  const last = sh.getLastRow();
  if (last <= after) return json_({ ok: true, items: [], next: after, done: true });
  const n = Math.min(limit, last - after);
  const rows = sh.getRange(after + 1, 1, n, 9).getValues();
  const items = rows.map((r, i) => {
    let data = null;
    try {
      data = JSON.parse(DriveApp.getFileById(String(r[8])).getBlob().getDataAsString('UTF-8'));
    } catch (err) {
      data = null;
    }
    return { row: after + 1 + i, kind: r[2], data: data };
  });
  return json_({ ok: true, items: items, next: after + n, done: after + n >= last });
}

// ---------- 問い合わせの通知 ----------
function notify_(id, p) {
  if (!NOTIFY) return;
  try {
    const cache = CacheService.getScriptCache();
    const n = Number(cache.get('notify_n') || 0);
    if (n >= NOTIFY_PER_HOUR) return;
    cache.put('notify_n', String(n + 1), 3600);
    const to = Session.getEffectiveUser().getEmail();      // このシート（ウェブアプリ）の持ち主
    if (!to) return;
    const ctx = p.context || {};
    const body = [
      `種類: ${str_(p.category, 40) || '-'}`,
      `返信先: ${str_(p.email, 200) || '（なし）'}`,
      `画面: ${str_(ctx.screen, 40) || '-'}　曲: ${(ctx.songs || []).slice(0, 5).join('、') || '-'}`,
      '',
      str_(p.text, 4000),
      '',
      `受付番号 ${id}`,
      `一覧: ${SpreadsheetApp.getActive().getUrl()}`,
    ].join('\n');
    MailApp.sendEmail({ to: to, subject: `[AutoDJ] 問い合わせ: ${str_(p.category, 40) || 'その他'}`, body: body,
      replyTo: /^[^\s@]+@[^\s@]+$/.test(str_(p.email, 200)) ? str_(p.email, 200) : undefined });
  } catch (e) {
    // 知らせられなくても、問い合わせはシートに残っている
  }
}

/** 最初に1回 ▶ 実行: メールを送る許可を出し、自分にテストのメールを送る */
function testNotify() {
  notify_('test', { category: 'テスト', text: 'AutoDJ の問い合わせの通知のテストです。届いていれば設定は完了です。', email: '', context: { screen: 'test' } });
  return Session.getEffectiveUser().getEmail();
}
