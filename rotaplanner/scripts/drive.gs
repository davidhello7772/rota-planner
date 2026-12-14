/*
 * Rota Planner's meeting place in Google Drive.
 *
 * Rota Planner shows you this script with a key made for you, and the steps to
 * set it up at script.google.com (Deploy > New deployment > Web app,
 * "Execute as: Me", "Who has access: Anyone").
 *
 * It answers only requests signed with the key below, and does only this: in
 * its own folder "Rota Planner sync", it lists, reads, writes and deletes the
 * files Rota Planner's computers leave there for one another (the smallest,
 * which say who is editing, it keeps itself, in its Script Properties). They
 * are sealed with your pairing code: Google sees names, sizes and times only.
 * It asks Google for access to the files it created itself, nothing else
 * (Google's Drive service, "Drive" in appsscript.json, keeps to that), and to
 * "connect to an external service": it only ever connects to Google Drive, to
 * read back those files.
 *
 * Before the first deployment, run "authorise" once (the Run button) and allow
 * what Google asks.
 */
var KEY = '__ROTA_PLANNER_KEY__';
var VERSION = 2;
var FOLDER_NAME = 'Rota Planner sync';
var FOLDER_TYPE = 'application/vnd.google-apps.folder';
var NAME = /^(rota|pen)-c-[0-9a-f]{12}\.rpsync$/;
var MAX_CHARS = 34 * 1024 * 1024; // a sealed file of 25 MB, in base64
var MAX_BODY = 36 * 1024 * 1024;
var MAX_FILES = 60;
var FRESH_MS = 5 * 60 * 1000;
// To be quick: a file that changed comes along with the list of the files, up
// to this size (in base64) and this much in all; the rest is asked for one by one.
var WITH_ONE = 3 * 1024 * 1024;
var WITH_ALL = 6 * 1024 * 1024;
var LAG_MS = 2 * 60 * 1000; // Drive may take a moment to show a file just written
var FIELDS = 'id,modifiedTime,size,trashed';
// A very small file (the pen's notes: who edits, said again every minute) is
// kept by the script itself, next to its list: much quicker than a file in Drive.
var NOTE = 'note';
var NOTE_CHARS = 6000;
var FILES = 'https://www.googleapis.com/drive/v3/files/';

function doPost(e) {
  var request;
  try {
    if (!e || !e.postData || e.postData.contents.length > MAX_BODY) return answer({ error: 'bad_request' });
    request = JSON.parse(e.postData.contents);
  } catch (err) {
    return answer({ error: 'bad_request' });
  }
  var refused = checked(request);
  if (refused) return answer(refused);
  var fields;
  try {
    fields = JSON.parse(request.body);
  } catch (err) {
    return answer({ error: 'bad_request' });
  }
  if (!fields || typeof fields !== 'object') return answer({ error: 'bad_request' });
  try {
    // What the computer that asks already has (name: version): not sent again.
    var known = fields.known && typeof fields.known === 'object' ? fields.known : {};
    var name = String(fields.name || '');
    if (request.op === 'hello') return answer({ ok: true, version: VERSION, now: Date.now() });
    if (request.op === 'check') return answer(check());
    if (request.op === 'list') return answer(listing(index(false), known, ''));
    if (!NAME.test(name)) return answer({ error: 'bad_request' });
    if (request.op === 'read') return answer(read(name));
    if (request.op === 'write') return answer(write(name, String(fields.data || ''), known));
    if (request.op === 'delete') return answer(remove(name, known));
    return answer({ error: 'bad_request' });
  } catch (err) {
    var text = String((err && err.message) || err);
    if (/too many times|rate limit|try again later/i.test(text)) return answer({ error: 'busy' });
    // Google's messages are in the account's language: the scope's address says it in any.
    if (/googleapis\.com\/auth|permission|authori[sz]|access denied/i.test(text)) return answer({ error: 'denied', message: text.slice(0, 150) });
    return answer({ error: 'failed', message: text.slice(0, 150) });
  }
}

function doGet() {
  return answer({ error: 'use_post' });
}

function answer(value) {
  return ContentService.createTextOutput(JSON.stringify(value)).setMimeType(ContentService.MimeType.JSON);
}

/* Null when the request is signed with the key, recent, and not seen before. */
function checked(request) {
  if (!request || typeof request.op !== 'string' || typeof request.body !== 'string' ||
      typeof request.nonce !== 'string' || typeof request.mac !== 'string' || typeof request.ts !== 'number')
    return { error: 'bad_request' };
  // The script as published (its key not filled in) never answers.
  if (KEY === '__ROTA_PLANNER' + '_KEY__') return { error: 'forbidden' };
  var expected = hex(Utilities.computeHmacSha256Signature(
    request.op + '\n' + request.ts + '\n' + request.nonce + '\n' + request.body, KEY, Utilities.Charset.UTF_8));
  if (!same(request.mac, expected)) return { error: 'forbidden' };
  if (Math.abs(Date.now() - request.ts) > FRESH_MS) return { error: 'stale', now: Date.now() };
  if (!/^[0-9a-f]{32}$/.test(request.nonce)) return { error: 'bad_request' };
  var cache = CacheService.getScriptCache();
  if (cache.get('n' + request.nonce)) return { error: 'forbidden' };
  cache.put('n' + request.nonce, '1', 900);
  return null;
}

/* Compares the whole signature, whatever differs first. */
function same(given, expected) {
  if (given.length !== expected.length) return false;
  var diff = 0;
  for (var i = 0; i < expected.length; i++) diff |= given.charCodeAt(i) ^ expected.charCodeAt(i);
  return diff === 0;
}

function hex(bytes) {
  return bytes.map(function (b) { return ('0' + (b & 255).toString(16)).slice(-2); }).join('');
}

/*
 * Run once from the editor, so that Google asks you to allow the script (tick
 * every line). It tries both ways of reaching Drive: an error here names what
 * is still not allowed.
 */
function authorise() {
  Drive.Files.list({ pageSize: 1, fields: 'files(id)' });
  var answer = UrlFetchApp.fetch(FILES.slice(0, -1) + '?pageSize=1&fields=files(id)', {
    headers: { Authorization: 'Bearer ' + ScriptApp.getOAuthToken() }, muteHttpExceptions: true,
  });
  if (answer.getResponseCode() !== 200) throw new Error('Drive answered ' + answer.getResponseCode());
  Logger.log('Rota Planner: all allowed.');
  return 'ok';
}

/*
 * What the script keeps (Script Properties): its folder, the list of the files
 * (name: id, when written, size) and the text of the very small ones ("n:" and
 * the name). Listing reads that list, with no question to Drive: it is quick,
 * and a file just written is always on it.
 */
function kept() {
  var all = PropertiesService.getScriptProperties().getProperties(), list = null, texts = {};
  try {
    list = JSON.parse(all.index || 'null');
  } catch (err) {
    list = null;
  }
  var whole = !!all.folder && !!list && typeof list === 'object' && !!list.files && typeof list.files === 'object';
  var files = whole ? list.files : {};
  Object.keys(files).forEach(function (name) {
    if (!files[name] || files[name].id !== NOTE) return;
    if (all['n:' + name]) texts[name] = all['n:' + name];
    else delete files[name]; // its text is lost: not there
  });
  // Texts left behind (their line of the list is gone): removed at the next look in Drive.
  var stray = Object.keys(all).filter(function (key) { return key.slice(0, 2) === 'n:' && !texts[key.slice(2)]; });
  return { folder: all.folder || '', whole: whole, files: files, texts: texts, stray: stray };
}

/* ``name``: a small file whose text changed, kept along. */
function keep(state, name) {
  var properties = { folder: state.folder, index: JSON.stringify({ files: state.files }) };
  if (name && state.texts[name]) properties['n:' + name] = state.texts[name];
  PropertiesService.getScriptProperties().setProperties(properties);
  state.whole = true;
}

/* A small file's text is no longer kept. */
function dropped(state, name) {
  delete state.texts[name];
  PropertiesService.getScriptProperties().deleteProperty('n:' + name);
}

/* One at a time: whatever changes the list. */
function locked(work) {
  var lock = LockService.getScriptLock();
  if (!lock.tryLock(20000)) throw new Error('try again later');
  try {
    return work();
  } finally {
    lock.releaseLock();
  }
}

/* The folder and the list; ``look``: checked against Drive (also when there is none yet). */
function index(look) {
  var state = kept();
  if (state.whole && !look) return state;
  return locked(function () {
    var now = kept();
    if (now.whole && !look) return now;
    now = looked(now);
    keep(now);
    return now;
  });
}

function alive(id) {
  if (!id) return false;
  try {
    return !Drive.Files.get(id, { fields: 'id,trashed' }).trashed;
  } catch (err) {
    return false;
  }
}

function entry(file, chars) {
  return { id: file.id, modified: Date.parse(file.modifiedTime) || Date.now(), size: Number(file.size) || chars || 0 };
}

/*
 * The list as Drive has it (the folder made if it is not there), put together
 * with the one kept: of two, the later written counts, and a file written a
 * moment ago stays even if Drive does not show it yet.
 */
function looked(state) {
  var folder = alive(state.folder) ? state.folder
    : Drive.Files.create({ name: FOLDER_NAME, mimeType: FOLDER_TYPE }, null, { fields: 'id' }).id;
  var before = state.files, files = {}, texts = {}, token = null;
  do {
    var page = Drive.Files.list({
      q: "'" + folder + "' in parents and trashed = false", orderBy: 'modifiedTime desc', pageSize: 100, pageToken: token,
      fields: 'nextPageToken,files(id,name,modifiedTime,size)',
    });
    (page.files || []).forEach(function (file) {
      if (!NAME.test(file.name)) return;
      if (files[file.name]) erase(file.id); // an older one of the same name (newest first: the first one counts)
      else files[file.name] = entry(file);
    });
    token = page.nextPageToken;
  } while (token);
  Object.keys(before).forEach(function (name) {
    var was = before[name], found = files[name], small = !!was && was.id === NOTE;
    if (!NAME.test(name) || !was || typeof was.id !== 'string') return;
    if (!small && folder !== state.folder) return; // it was in the folder that is gone
    if (found ? was.modified > found.modified : small || Date.now() - was.modified < LAG_MS) {
      if (found && found.id !== was.id) erase(found.id); // an older one in Drive
      files[name] = was;
      if (small) texts[name] = state.texts[name];
    } else if (small) {
      dropped(state, name);
    }
  });
  (state.stray || []).forEach(function (key) { PropertiesService.getScriptProperties().deleteProperty(key); });
  return { folder: folder, whole: true, files: files, texts: texts };
}

/* Those files' texts, asked of Drive all at once, with the script's own access (the files it created). */
function fetched(ids) {
  if (!ids.length) return [];
  var token = ScriptApp.getOAuthToken();
  return UrlFetchApp.fetchAll(ids.map(function (id) {
    return { url: FILES + encodeURIComponent(id) + '?alt=media', headers: { Authorization: 'Bearer ' + token }, muteHttpExceptions: true };
  })).map(function (got) {
    var code = got.getResponseCode();
    return { code: code, text: code === 200 ? got.getContentText() : '' };
  });
}

function refusal(code) {
  if (code === 404) return { error: 'not_found' };
  if (code === 429 || code >= 500) return { error: 'busy' };
  return { error: code === 401 || code === 403 ? 'denied' : 'failed', message: 'Drive answered ' + code };
}

/* Removed for good, not left in the bin. Throws if it is still there. */
function erase(id) {
  try {
    Drive.Files.remove(id);
  } catch (err) {
    if (alive(id)) Drive.Files.update({ trashed: true }, id);
  }
}

/*
 * The files (name, id, when written, size of the sealed file), with the text of
 * those the computer that asks does not have yet (``known``; never ``skip``,
 * the one it just wrote).
 */
function listing(state, known, skip) {
  var files = [], wanted = [], total = 0, contents = {};
  Object.keys(state.files).forEach(function (name) {
    var file = state.files[name], size = Math.floor(file.size * 3 / 4); // stored in base64
    files.push({ name: name, id: file.id, modified: file.modified, size: size });
    if (name === skip || file.size > WITH_ONE || known[name] === file.id + '|' + file.modified + '|' + size) return;
    if (file.id === NOTE) contents[name] = state.texts[name]; // kept here: nothing to ask of Drive
    else wanted.push(name);
  });
  wanted.sort(function (a, b) { return state.files[a].size - state.files[b].size; }); // the small ones (the pen's notes) first
  wanted = wanted.filter(function (name) { total += state.files[name].size; return total <= WITH_ALL; });
  fetched(wanted.map(function (name) { return state.files[name].id; })).forEach(function (got, i) {
    if (got.code === 200) contents[wanted[i]] = got.text;
  });
  return { ok: true, now: Date.now(), files: files, contents: contents };
}

function read(name) {
  var state = index(false), file = state.files[name];
  if (!file) return { error: 'not_found' };
  if (file.id === NOTE) return { ok: true, data: state.texts[name] };
  if (file.size > MAX_CHARS) return { error: 'too_large' };
  var got = fetched([file.id])[0];
  if (got.code === 200) return { ok: true, data: got.text };
  if (got.code === 404) forget(name, file.id);
  return refusal(got.code);
}

/* Off the list, if it is still that file. Returns the list as it is now. */
function forget(name, id) {
  return locked(function () {
    var now = kept();
    if (now.files[name] && now.files[name].id === id) {
      delete now.files[name];
      if (id === NOTE) dropped(now, name);
      keep(now);
    }
    return now;
  });
}

/* A very small file: kept by the script itself (and no longer in Drive, if it was). Returns the list, or null if it is full. */
function note(name, data) {
  var state = index(false), stale = '';
  state = locked(function () {
    var now = kept();
    if (!now.whole) now = state;
    var before = now.files[name];
    if (!before && Object.keys(now.files).length >= MAX_FILES) return null;
    if (before && before.id !== NOTE) stale = before.id;
    now.files[name] = { id: NOTE, modified: Math.max(Date.now(), before ? before.modified + 1 : 0), size: data.length };
    now.texts[name] = data;
    keep(now, name);
    return now;
  });
  if (stale) erase(stale);
  return state;
}

/* The file's content replaced in place (same file, a new revision in Drive). Answers with the list. */
function write(name, data, known) {
  if (!data || !/^[A-Za-z0-9+\/]*={0,2}$/.test(data)) return { error: 'bad_request' };
  if (data.length > MAX_CHARS) return { error: 'too_large' };
  var state, before, made = null;
  if (data.length <= NOTE_CHARS) {
    state = note(name, data);
    return state ? listing(state, known, name) : { error: 'too_large' };
  }
  state = index(false);
  before = state.files[name];
  var blob = Utilities.newBlob(data, 'text/plain', name);
  if (before && before.id !== NOTE) {
    try {
      made = Drive.Files.update({}, before.id, blob, { fields: FIELDS });
    } catch (err) {
      if (alive(before.id)) throw err; // still there: Drive is in trouble, said so
    }
    if (made && made.trashed) made = null; // put in the bin by hand: a new file
  } else if (!before && Object.keys(state.files).length >= MAX_FILES) {
    return { error: 'too_large' };
  }
  if (!made) {
    try {
      made = Drive.Files.create({ name: name, parents: [state.folder], mimeType: 'text/plain' }, blob, { fields: FIELDS });
    } catch (err) {
      if (alive(state.folder)) throw err;
      state = index(true); // the folder is gone: a new one
      made = Drive.Files.create({ name: name, parents: [state.folder], mimeType: 'text/plain' }, blob, { fields: FIELDS });
    }
  }
  var folder = state.folder;
  state = locked(function () {
    var now = kept();
    if (!now.whole || now.folder !== folder) now = { folder: folder, whole: true, files: now.folder === folder ? now.files : {}, texts: now.texts };
    if (now.files[name] && now.files[name].id === NOTE) dropped(now, name); // it grew: a file in Drive from now on
    now.files[name] = entry(made, data.length);
    keep(now);
    return now;
  });
  return listing(state, known, name);
}

/* Answers with the list. */
function remove(name, known) {
  var state = index(false), file = state.files[name];
  if (file) {
    if (file.id !== NOTE) erase(file.id);
    state = forget(name, file.id);
  }
  return listing(state, known, name);
}

/* "Test the connection": the folder is there, and a file can be written, read back and removed. */
function check() {
  var state = index(true), got;
  var made = Drive.Files.create({ name: 'check.txt', parents: [state.folder], mimeType: 'text/plain' },
    Utilities.newBlob('check', 'text/plain', 'check.txt'), { fields: 'id' });
  try {
    got = fetched([made.id])[0];
  } finally {
    erase(made.id);
  }
  if (got.code !== 200) return refusal(got.code);
  if (got.text !== 'check') return { error: 'failed', message: 'A file did not come back as it was written.' };
  return { ok: true, version: VERSION, now: Date.now() };
}
