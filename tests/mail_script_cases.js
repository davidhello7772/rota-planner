// The Google script that sends the schedules (rotaplanner/scripts/mail.gs), run
// by Node against stand-ins for Google's services. Run by test_appscript.py
// when Node is installed:
//
//     node mail_script_cases.js <the script, its key filled in> <signed requests.json>
'use strict';
const fs = require('fs'), crypto = require('crypto'), vm = require('vm'), assert = require('assert');

let room = 100, refuse = null, props = {};
const sent = [], cache = {};
const sandbox = {
  Logger: { log() {} },
  MailApp: {
    getRemainingDailyQuota: () => room,
    sendEmail(options) {
      // One person, nobody in copy, nothing but what the script allows.
      assert.deepStrictEqual(Object.keys(options).filter((k) => !['to', 'subject', 'body', 'name', 'attachments'].includes(k)), []);
      if (refuse && options.to === refuse) throw new Error('Invalid email: ' + options.to);
      if (room < 1) throw new Error('Service invoked too many times for one day: email.');
      room -= 1;
      sent.push(options);
    },
  },
  Session: { getEffectiveUser: () => ({ getEmail: () => 'rota@example.org' }) },
  Utilities: {
    Charset: { UTF_8: 'UTF-8' },
    computeHmacSha256Signature: (value, key) => Array.from(crypto.createHmac('sha256', Buffer.from(key, 'utf8'))
      .update(Buffer.from(value, 'utf8')).digest()).map((b) => (b > 127 ? b - 256 : b)),
    newBlob: (text, type, name) => ({ text, type, name }),
  },
  CacheService: { getScriptCache: () => ({ get: (key) => cache[key] || null, put: (key, value) => { cache[key] = value; } }) },
  LockService: { getScriptLock: () => ({ tryLock: () => true, releaseLock() {} }) },
  PropertiesService: { getScriptProperties: () => ({
    getProperty: (key) => (key in props ? props[key] : null),
    setProperty: (key, value) => { props[key] = value; },
  }) },
  ContentService: { MimeType: { JSON: 'json' }, createTextOutput: (text) => ({ setMimeType: () => text }) },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), sandbox);
const g = sandbox;
const list = (answer) => Array.from(answer.results).join(',');
const to = (address, more) => Object.assign({ to: address, subject: 'Your shifts', text: 'Hello,\nyour shifts.' }, more || {});

assert.strictEqual(g.authorise(), 'ok');
let r = g.handle('hello', {});
assert.strictEqual(r.address, 'rota@example.org');
assert.strictEqual(r.version, 1);
assert.strictEqual(r.left, 100);

// One message each, with the calendar file, from the name given.
r = g.send([to('ana@example.org', { calendar: 'BEGIN:VCALENDAR', calendar_name: 'Ana B - rota December 2026.ics' }), to('ben@example.org')], 'Rota – Demo');
assert.strictEqual(list(r), 'sent,sent');
assert.strictEqual(r.left, 98);
assert.strictEqual(sent.length, 2);
assert.strictEqual(sent[0].to, 'ana@example.org');
assert.strictEqual(sent[0].name, 'Rota – Demo');
assert.strictEqual(sent[0].attachments.length, 1);
assert.strictEqual(sent[0].attachments[0].type, 'text/calendar');
assert.strictEqual(sent[0].attachments[0].name, 'Ana B - rota December 2026.ics');
assert.strictEqual(sent[1].attachments, undefined);
assert.strictEqual(JSON.parse(props.sent).sent, 2);

// Never several people in one message, never a header slipped in, never another kind of file.
sent.length = 0;
r = g.send([to('ana@example.org, eve@example.org'), to('ana@example.org\nBcc: eve@example.org'), to('Ana <ana@example.org>'), to('not an address'),
  to('ben@example.org', { subject: 'Hello\r\nBcc: eve@example.org', calendar: 'x', calendar_name: '../../evil.exe', cc: 'eve@example.org', bcc: 'eve@example.org' })], 'Rota\nBcc: eve@example.org');
assert.strictEqual(list(r), 'bad_address,bad_address,bad_address,bad_address,sent');
assert.strictEqual(sent.length, 1);
assert.strictEqual(sent[0].subject, 'Hello Bcc: eve@example.org');  // one line: a subject, not a header
assert.strictEqual(sent[0].name, 'Rota Bcc: eve@example.org');
assert.strictEqual(sent[0].attachments[0].name, 'rota.ics');
assert.strictEqual(sent[0].cc, undefined);
assert.strictEqual(sent[0].bcc, undefined);

// What is not a message, too many at once, too long.
assert.strictEqual(g.send([], '').error, 'bad_request');
assert.strictEqual(g.send('x', '').error, 'bad_request');
assert.strictEqual(g.send(new Array(11).fill(to('ana@example.org')), '').error, 'bad_request');
assert.strictEqual(list(g.send([null, to('ana@example.org', { text: '' }), to('ana@example.org', { text: 'x'.repeat(20001) })], '')), 'failed,failed,failed');

// A calendar far too long: not sent without it. The same message asked for twice: sent once.
sent.length = 0;
assert.strictEqual(list(g.send([to('ana@example.org', { calendar: 'x'.repeat(g.MAX_CALENDAR + 1) })], '')), 'failed');
const twice = [to('ana@example.org', { id: '0123456789abcdef' }), to('ben@example.org', { id: 'fedcba9876543210' })];
assert.strictEqual(list(g.send(twice, '')), 'sent,sent');
assert.strictEqual(list(g.send(twice.concat([to('cleo@example.org', { id: '00000000000000aa' })]), '')), 'sent,sent,sent');
assert.strictEqual(sent.map((m) => m.to).join(','), 'ana@example.org,ben@example.org,cleo@example.org');
assert.strictEqual(list(g.send([to('ana@example.org', { id: 'not a number' }), to('ana@example.org', { id: 'not a number' })], '')), 'sent,sent');  // no number: sent as asked
assert.strictEqual(sent.length, 5);
assert(!Object.keys(cache).some((key) => key.includes('@')));  // only the numbers are remembered

// What cannot be seen in an address, and the wide look-alikes of "@" and ",": refused.
assert.strictEqual(list(g.send([to('ana\u0000@example.org'), to('ana\uff20example.org'), to('ana@example.org\uff0ceve@example.org'),
  to('ana\u200b@example.org')], '')), 'bad_address,bad_address,bad_address,bad_address');
// A calendar file name that is not text: made text (or the usual one), and the message still goes.
sent.length = 0;
assert.strictEqual(list(g.send([to('ana@example.org', { calendar: 'BEGIN:VCALENDAR', calendar_name: ['a.ics'] }),
  to('ben@example.org', { calendar: 'BEGIN:VCALENDAR', calendar_name: { x: 1 } })], '')), 'sent,sent');
assert.strictEqual(sent[0].attachments[0].name, 'a.ics');
assert.strictEqual(typeof sent[0].attachments[0].name, 'string');
assert.strictEqual(sent[1].attachments[0].name, 'rota.ics');

// An address Google turns down does not stop the others, and is not said back.
sent.length = 0;
refuse = 'ana@example.org';
r = g.send([to('ana@example.org'), to('ben@example.org')], '');
assert.strictEqual(list(r), 'failed,sent');
assert(!JSON.stringify(r).includes('ana@'));
refuse = null;

// Google's limit for the day.
room = 1;
r = g.send([to('ana@example.org'), to('ben@example.org')], '');
assert.strictEqual(list(r), 'sent,quota');
assert.strictEqual(r.left, 0);
assert.strictEqual(g.handle('hello', {}).left, 0);

// The script's own limit, whatever Google allows; a new day starts again.
room = 5000;
props.sent = JSON.stringify({ day: new Date().toISOString().slice(0, 10), sent: g.MAX_A_DAY - 1 });
assert.strictEqual(list(g.send([to('ana@example.org'), to('ben@example.org')], '')), 'sent,quota');
props.sent = JSON.stringify({ day: '2020-01-01', sent: 9999 });
assert.strictEqual(list(g.send([to('ana@example.org')], '')), 'sent');
assert.strictEqual(JSON.parse(props.sent).sent, 1);

// Nothing of a message is kept by the script: only the day's count.
assert.deepStrictEqual(Object.keys(props), ['sent']);
assert(!JSON.stringify(props).includes('@'));

// ---- Through the door (doPost), with signed requests -------------------------------
room = 100;
props = {};
for (const { request, expect } of JSON.parse(fs.readFileSync(process.argv[3], 'utf8'))) {
  const answer = JSON.parse(g.doPost({ postData: { contents: JSON.stringify(request) } }));
  for (const key of Object.keys(expect)) {
    assert.strictEqual(JSON.stringify(answer[key]), JSON.stringify(expect[key]), request.op + ': ' + key + ' in ' + JSON.stringify(answer).slice(0, 200));
  }
}
console.log('ok');
