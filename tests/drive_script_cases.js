// The Google script itself (rotaplanner/scripts/drive.gs), run by Node against
// stand-ins for Google's services: the cases the script has to get right, which
// the Python stand-in (appscript_fake.py) cannot show. Run by test_appscript.py
// when Node is installed:
//
//     node drive_script_cases.js <the script, its key filled in> <signed requests.json>
//
// The stand-in Drive can be made awkward: a file hidden from its listing for a
// while (`hide`), in trouble (`failUpdate`), binned or gone for good.
'use strict';
const fs = require('fs'), crypto = require('crypto'), vm = require('vm'), assert = require('assert');

const FOLDER = 'application/vnd.google-apps.folder';
let clock = Date.now() - 3600 * 1000, calls = [], failUpdate = false, props = {};
const hide = new Set(), store = [], cache = {};
const stamp = () => new Date(clock += 1000).toISOString();
const find = (id) => {
  const file = store.find((f) => f.id === id && !f.gone);
  if (!file) throw new Error('File not found: ' + id);
  return file;
};
const told = (file) => ({ id: file.id, modifiedTime: file.modifiedTime, size: String(file.text.length), trashed: file.trashed });

const Drive = { Files: {
  create(resource, blob) {
    calls.push('create');
    if (resource.parents && find(resource.parents[0]).trashed) throw new Error('The folder is in the bin');
    const file = { id: 'id' + store.length + 'xxxxxxxxxxxx', name: resource.name, mimeType: resource.mimeType,
      parents: resource.parents || [], trashed: false, modifiedTime: stamp(), text: blob ? blob.text : '' };
    store.push(file);
    return told(file);
  },
  get(id) { calls.push('get'); const file = find(id); return { id: file.id, trashed: file.trashed }; },
  update(resource, id, blob) {
    calls.push('update');
    if (failUpdate) throw new Error('Backend error');
    const file = find(id);
    Object.assign(file, resource);
    if (blob) { file.text = blob.text; file.modifiedTime = stamp(); }
    return told(file);
  },
  remove(id) { calls.push('remove'); find(id).gone = true; },
  list(options) {
    calls.push('list');
    if (!options.q) return { files: [] };
    const parent = /'([^']+)' in parents/.exec(options.q)[1];
    const files = store.filter((f) => !f.gone && !f.trashed && !hide.has(f.id) && f.parents.includes(parent))
      .sort((a, b) => b.modifiedTime.localeCompare(a.modifiedTime))
      .map((f) => ({ id: f.id, name: f.name, modifiedTime: f.modifiedTime, size: String(f.text.length) }));
    return { files };
  },
} };

const fetched = (url) => {
  const file = store.find((f) => f.id === decodeURIComponent(/files\/([^?]+)/.exec(url)[1]) && !f.gone);
  return { getResponseCode: () => (file ? 200 : 404), getContentText: () => file.text };
};
const sandbox = {
  Drive, Logger: { log() {} },
  Utilities: {
    Charset: { UTF_8: 'UTF-8' },
    computeHmacSha256Signature: (value, key) => Array.from(crypto.createHmac('sha256', Buffer.from(key, 'utf8'))
      .update(Buffer.from(value, 'utf8')).digest()).map((b) => (b > 127 ? b - 256 : b)),  // signed bytes, as Google gives them
    newBlob: (text) => ({ text }),
  },
  UrlFetchApp: {
    fetch(url) { calls.push('fetch'); return /files\?/.test(url) ? { getResponseCode: () => 200 } : fetched(url); },
    fetchAll(requests) {
      calls.push('fetchAll(' + requests.length + ')');
      // The script's own access goes to Google Drive, and nowhere else.
      requests.forEach((r) => { assert(r.url.startsWith('https://www.googleapis.com/drive/v3/files/')); assert.strictEqual(r.headers.Authorization, 'Bearer token'); });
      return requests.map((r) => fetched(r.url));
    },
  },
  ScriptApp: { getOAuthToken: () => 'token' },
  CacheService: { getScriptCache: () => ({ get: (key) => cache[key] || null, put: (key, value) => { cache[key] = value; } }) },
  LockService: { getScriptLock: () => ({ tryLock: () => true, releaseLock() {} }) },
  PropertiesService: { getScriptProperties: () => ({
    getProperties: () => { calls.push('props'); return { ...props }; },
    setProperties: (values) => { calls.push('setProps'); Object.assign(props, values); },
    deleteProperty: (key) => { calls.push('delProp'); delete props[key]; },
  }) },
  ContentService: { MimeType: { JSON: 'json' }, createTextOutput: (text) => ({ setMimeType: () => text }) },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), sandbox);
const g = sandbox;

const A = 'rota-c-0123456789ab.rpsync', B = 'rota-c-ba9876543210.rpsync', P = 'pen-c-0123456789ab.rpsync';
const big = (text) => text.repeat(2000);  // too large to be kept by the script: a file in Drive
const names = (answer) => answer.files.map((f) => f.name).sort().join(',');
const version = (answer, name) => { const f = answer.files.find((x) => x.name === name); return f.id + '|' + f.modified + '|' + f.size; };
const same = (a, b) => assert.strictEqual(JSON.stringify(Object.keys(a).sort().map((k) => [k, a[k]])), JSON.stringify(Object.keys(b).sort().map((k) => [k, b[k]])));
const inDrive = () => store.filter((f) => !f.gone && !f.trashed && f.mimeType !== FOLDER).map((f) => f.name).sort().join(',');
const asked = (work) => { calls = []; const answer = work(); return [answer, calls.join(' ')]; };
const all = () => g.listing(g.index(false), {}, '');
let r, did;

// ---- Files in Drive ----------------------------------------------------------
assert.strictEqual(g.authorise(), 'ok');
r = g.check();
assert.strictEqual(r.ok, true);
assert.strictEqual(r.version, 2);
assert.strictEqual(inDrive(), '');  // the trial file is gone
assert.strictEqual(store.filter((f) => f.mimeType === FOLDER).length, 1);
[r, did] = asked(all);
assert.strictEqual(r.files.length, 0);
assert.strictEqual(did, 'props');  // a quiet look asks nothing of Drive

[r, did] = asked(() => g.write(A, big('QUFB'), {}));
assert.strictEqual(names(r), A);
same(r.contents, {});  // its own file is not sent back
assert.strictEqual(did, 'props create props setProps');
const first = version(r, A);
[r, did] = asked(() => g.write(A, big('QkJC'), { [A]: first }));
assert.notStrictEqual(version(r, A), first);
assert.strictEqual(store.filter((f) => f.name === A).length, 1);  // in place
assert.strictEqual(did, 'props update props setProps');

r = all();
same(r.contents, { [A]: big('QkJC') });  // to a computer that has nothing
const known = { [A]: version(r, A) };
[r, did] = asked(() => g.listing(g.index(false), known, ''));
same(r.contents, {});  // to one that has it
assert.strictEqual(did, 'props');
assert.strictEqual(g.read(A).data, big('QkJC'));

// Put in the bin by hand: the next write makes a new file.
store.find((f) => f.name === A).trashed = true;
r = g.write(A, big('Q0ND'), known);
assert.strictEqual(inDrive(), A);
assert.strictEqual(names(r), A);

// Gone for good: reading says so and takes it off the list; writing makes it again.
store.filter((f) => f.name === A).forEach((f) => { f.gone = true; });
assert.strictEqual(g.read(A).error, 'not_found');
assert.strictEqual(all().files.length, 0);
assert.strictEqual(names(g.write(A, big('RERE'), {})), A);

// Drive in trouble while the file is there: said, and nothing is made twice.
failUpdate = true;
assert.throws(() => g.write(A, big('RUVF'), {}), /Backend error/);
failUpdate = false;
assert.strictEqual(store.filter((f) => f.name === A && !f.gone && !f.trashed).length, 1);

// A look in Drive just after a write that Drive does not show yet: the file stays on the list.
clock = Date.now() - 5000;
g.write(B, big('bmV3'), {});
hide.add(store.find((f) => f.name === B).id);
g.check();
assert.strictEqual(names(all()), [A, B].sort().join(','));
hide.clear();

// Two files of one name and no list kept: the newest counts, the other is removed.
clock = Date.now() - 3600 * 1000;
const folder = props.folder;
store.push({ id: 'older0xxxxxxxxxxxx', name: B, mimeType: 'text/plain', parents: [folder], trashed: false,
  modifiedTime: new Date(Date.now() - 7200 * 1000).toISOString(), text: big('b2xk') });
delete props.index;
assert.strictEqual(all().contents[B], big('bmV3'));
assert.strictEqual(store.filter((f) => f.name === B && !f.gone && !f.trashed).length, 1);

// Removed for good, and off the list; removing what is not there is fine.
r = g.remove(B, {});
assert.strictEqual(names(r), A);
assert(store.filter((f) => f.name === B).every((f) => f.gone));
assert.strictEqual(names(g.remove(B, {})), A);

// ---- Very small files (the pen's notes): kept by the script itself ---------------
[r, did] = asked(() => g.write(P, 'cGVu', {}));
assert.strictEqual(names(r), [A, P].sort().join(','));
assert.strictEqual(inDrive(), A);  // not a file in Drive
assert.strictEqual(did, 'props props setProps fetchAll(1)');  // no question to Drive for the note (the other's file comes along)
const note = version(r, P);
r = g.write(P, 'aGVsZA==', { [A]: version(r, A), [P]: note });
assert.notStrictEqual(version(r, P), note);
assert.strictEqual(all().contents[P], 'aGVsZA==');
[r, did] = asked(() => g.read(P));
assert.strictEqual(r.data, 'aGVsZA==');
assert.strictEqual(did, 'props');
g.check();  // a look in Drive leaves it alone
assert.strictEqual(all().contents[P], 'aGVsZA==');

// It grows: a file in Drive from then on. Small again: back with the script, the file removed.
g.write(P, big('QUFB'), {});
assert.strictEqual(inDrive(), [A, P].sort().join(','));
assert(!props['n:' + P]);
assert.strictEqual(all().contents[P], big('QUFB'));
g.write(P, 'cGVu', {});
assert.strictEqual(inDrive(), A);
assert.strictEqual(props['n:' + P], 'cGVu');

// The folder binned by hand: a new one at the next write; the note, the script's own, stays.
store.find((f) => f.id === folder).trashed = true;
store.filter((f) => f.parents.includes(folder)).forEach((f) => { f.trashed = true; });
r = g.write(A, big('RkZG'), {});
assert.notStrictEqual(props.folder, folder);
assert.strictEqual(names(r), [A, P].sort().join(','));

r = g.remove(P, {});
assert.strictEqual(names(r), A);
assert(!props['n:' + P]);
assert.strictEqual(g.read(P).error, 'not_found');
g.write(P, 'cGVu', {});
delete props['n:' + P];  // a text that is lost: the note is not there
assert.strictEqual(names(all()), A);
assert(JSON.stringify(props).length < 9000);  // what one Script Property may hold

// ---- Through the door (doPost), with signed requests -------------------------------
props = {};
store.length = 0;
for (const { request, expect } of JSON.parse(fs.readFileSync(process.argv[3], 'utf8'))) {
  const answer = JSON.parse(g.doPost({ postData: { contents: JSON.stringify(request) } }));
  for (const key of Object.keys(expect)) {
    assert.strictEqual(JSON.stringify(answer[key]), JSON.stringify(expect[key]), request.op + ': ' + key + ' in ' + JSON.stringify(answer).slice(0, 200));
  }
}
assert.strictEqual(JSON.parse(g.doGet()).error, 'use_post');
console.log('ok');
