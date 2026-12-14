
/*
 * The door, the same in each of Rota Planner's scripts: who is let in, and how
 * an answer is given. Only a request signed with KEY is answered, once, and
 * only if it was signed in the last five minutes.
 */
var FRESH_MS = 5 * 60 * 1000;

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
    return answer(handle(request.op, fields) || { error: 'bad_request' });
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
