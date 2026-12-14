/*
 * Rota Planner's sending of schedules, from your own Google account.
 *
 * Rota Planner shows you this script with a key made for you, and the steps to
 * set it up at script.google.com (Deploy > New deployment > Web app,
 * "Execute as: Me", "Who has access: Anyone").
 *
 * It answers only requests signed with the key below, and does only this: it
 * sends a plain message to one person at a time, with their calendar file,
 * from your address. It cannot read your mail, and keeps nothing: no address,
 * no message. It stops at MAX_A_DAY messages a day.
 * It asks Google to "send e-mail as you" and to know your address, nothing else.
 *
 * Before the first deployment, run "authorise" once (the Run button) and allow
 * what Google asks.
 */
var KEY = '__ROTA_PLANNER_KEY__';
var VERSION = 1;
var MAX_BODY = 4 * 1024 * 1024;
var MAX_A_DAY = 400;      // the script's own limit, whatever Google allows the account
var MAX_AT_ONCE = 10;     // messages in one request
var ADDRESS = /^[^\s@<>,;:"()\[\]\\]{1,64}@[^\s@<>,;:"()\[\]\\]{1,190}\.[^\s@<>,;:"()\[\]\\.]{2,24}$/;
// Never in an address: what cannot be seen, and the wide look-alikes of "@" and ",".
var NOT_IN_ADDRESS = /[\u0000-\u0020\u007f-\u00a0\u2000-\u200f\u2028-\u202f\ufeff\uff00-\uffef]/;
var CALENDAR_NAME = /^[A-Za-z0-9 ._-]{1,80}\.ics$/;
var MAX_CALENDAR = 200000;
var REMEMBERED_SECONDS = 6 * 3600; // a message asked for twice (no answer the first time) is sent once

/* One gesture, already checked at the door (door.gs, below). */
function handle(op, fields) {
  if (op === 'hello') {
    return { ok: true, version: VERSION, now: Date.now(), address: Session.getEffectiveUser().getEmail(), left: left() };
  }
  if (op === 'send') return send(fields.messages, String(fields.name || ''));
  return null;
}

/* Run once from the editor, so that Google asks you to allow the script (tick every line). */
function authorise() {
  MailApp.getRemainingDailyQuota();
  Session.getEffectiveUser().getEmail();
  Logger.log('Rota Planner: all allowed.');
  return 'ok';
}

/* The day's count, kept by the script (Script Properties): {day, sent}. */
function today() {
  var day = new Date().toISOString().slice(0, 10), kept = null;
  try {
    kept = JSON.parse(PropertiesService.getScriptProperties().getProperty('sent') || 'null');
  } catch (err) {
    kept = null;
  }
  return kept && kept.day === day && typeof kept.sent === 'number' ? kept : { day: day, sent: 0 };
}

/* How many messages can still go today: Google's count for the account, and the script's own. */
function left() {
  return Math.max(0, Math.min(MailApp.getRemainingDailyQuota(), MAX_A_DAY - today().sent));
}

function line(text, most) {
  return String(text || '').replace(/[\r\n\t]+/g, ' ').slice(0, most);
}

/*
 * Each message to one person: {id, to, subject, text, calendar, calendar_name}.
 * Answers, in the same order, "sent", "bad_address", "quota" or "failed".
 * Nothing of a message is kept or written anywhere, nor said back: only its
 * ``id`` (a number made at random for this sending) is remembered for a few
 * hours, so that the same message asked for again is not sent twice.
 */
function send(messages, name) {
  if (!Array.isArray(messages) || !messages.length || messages.length > MAX_AT_ONCE) return { error: 'bad_request' };
  var lock = LockService.getScriptLock();
  if (!lock.tryLock(20000)) return { error: 'busy' };
  var count = null;
  try {
    count = today();
    var room = Math.min(MailApp.getRemainingDailyQuota(), MAX_A_DAY - count.sent), results = [];
    var cache = CacheService.getScriptCache();
    var address = function (to) { return ADDRESS.test(to) && !NOT_IN_ADDRESS.test(to) && to.length <= 254; };
    messages.forEach(function (message) {
      if (!message || typeof message !== 'object' || typeof message.to !== 'string' || !address(message.to) ||
          typeof message.text !== 'string' || !message.text || message.text.length > 20000) {
        results.push(message && typeof message.to === 'string' && !address(message.to) ? 'bad_address' : 'failed');
        return;
      }
      var calendar = typeof message.calendar === 'string' ? message.calendar : '';
      if (calendar.length > MAX_CALENDAR) {
        results.push('failed'); // never sent without the file it should carry
        return;
      }
      var id = typeof message.id === 'string' && /^[0-9a-f]{16}$/.test(message.id) ? 'm' + message.id : '';
      if (id && cache.get(id)) {
        results.push('sent'); // already, when it was first asked for
        return;
      }
      if (room < 1) {
        results.push('quota');
        return;
      }
      var options = { to: message.to, subject: line(message.subject, 150) || 'Rota', body: message.text };
      if (line(name, 80)) options.name = line(name, 80);
      try {
        if (calendar) {
          var file = String(message.calendar_name);
          options.attachments = [Utilities.newBlob(calendar, 'text/calendar', CALENDAR_NAME.test(file) ? file : 'rota.ics')];
        }
        MailApp.sendEmail(options);
        room -= 1;
        count.sent += 1;
        if (id) cache.put(id, '1', REMEMBERED_SECONDS);
        results.push('sent');
      } catch (err) {
        // Google's limit reached meanwhile, or this message refused: which one is asked of Google, not read in its words.
        results.push(MailApp.getRemainingDailyQuota() < 1 ? 'quota' : 'failed');
      }
    });
    return { ok: true, results: results, left: Math.max(0, room) };
  } finally {
    if (count) PropertiesService.getScriptProperties().setProperty('sent', JSON.stringify(count));  // whatever happened after
    lock.releaseLock();
  }
}
