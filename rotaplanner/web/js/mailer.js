// Optional: e-mailing each person their schedule (mail.py decides everything;
// this shows it). The line and set-up window for Settings; the window that writes to
// everyone (Publish, the S window, after publishing) and the one that writes to one
// person (the finder, the Build panel). Addresses are those kept with the people
// (People screen); a list given here adds some, sent to the program on this computer only.
import { api, monthPath } from './api.js';
import { badge, explain, field, formError, openDialog, readFileBase64, segmented, statusLine, textInput, toggle } from './components.js';
import { fill, h } from './dom.js';
import { icon } from './icons.js';
import { errorText, loadSetup, saveSetup } from './setup.js';
import { setSession, setUi, state } from './state.js';
import { toast } from './ui.js';
import { needPen } from './actions.js';
import { notVerified, scriptSteps, whyAnyone } from './googlescript.js';

/** Whether e-mail is set up, for the screens that offer it (asked once per visit). */
export async function loadMailInfo() {
  try {
    setSession({ mailInfo: await api.get('/api/mail') });
  } catch {
    setSession({ mailInfo: { configured: false } });
  }
}

// ---- Settings › Schedules by e-mail › Sending from Rota Planner ---------------

/**
 * The set-up window: how to send (a Google script, or a mail server with an app
 * password), tested before it counts as set up. Built once: choosing the other
 * way only shows the other part, so nothing typed is lost.
 */
function openMailSetup(info, onChange) {
  let method = info.method || 'script';
  // -- through a Google script
  const url = textInput(info.url || '', { spellcheck: false, autocomplete: 'off', placeholder: 'https://script.google.com/macros/s/…/exec' });
  const scriptName = textInput(info.method === 'script' ? info.name : '', { placeholder: 'Rota – name of the centre', autocomplete: 'off' });
  const result = h('div', { class: 'form-part', role: 'status' });
  let asked = null;
  const steps = h('div', { class: 'form-part' });
  const showSteps = () => {
    if (asked) return;  // asked for once, when this way of sending is first looked at
    asked = api.post('/api/mail/script', {});
    fill(steps, scriptSteps({ account: 'Signed in to the Google account that sends (best one made for the rota)',
      last: 'Paste that address below, and send a test.', texts: asked,
      onError: (error) => { asked = null; fill(steps); formError(result, errorText(error)); } }));
  };
  const scriptPart = h('div', { class: 'form-part' },
    h('p', {}, 'Rota Planner sends from your own Google account, through a small script you put there once. No app password is needed, and nothing is sent before you press Send in Publish.'),
    h('h3', { class: 'form-section' }, 'Once, at Google (about five minutes)'),
    steps,
    explain('What is this script?',
      'A few lines of program that run in your own Google account, and nowhere else. They let Rota Planner send the schedules from your address without an app password.',
      'The script answers only Rota Planner: every request is signed with a key kept on this computer. It can only send a plain message to one person at a time, with their calendar file. It cannot read your mail, keeps no address, and stops at 400 messages a day. Like any message you send, each one is kept in the account’s Sent folder.'),
    notVerified('“Send email as you” and “See your primary Google Account email address” (to tell you which address sends).'),
    whyAnyone(),
    h('h3', { class: 'form-section' }, 'The script'),
    field('Address of your Google script', url, 'It ends in /exec. With several computers set up, one script serves them all: paste the same address on each.'),
    h('div', { class: 'form-grid' }, field('Name people see', scriptName)));
  // -- through a mail server
  const address = textInput(info.method === 'smtp' ? info.address : '', { type: 'email', placeholder: 'rota@example.org', autocomplete: 'off' });
  const name = textInput(info.method === 'smtp' ? info.name : '', { placeholder: 'Rota – name of the centre', autocomplete: 'off' });
  const password = h('input', { class: 'input', type: 'password', autocomplete: 'off', spellcheck: false,
    placeholder: info.has_password && info.method === 'smtp' ? 'Kept · paste a new one to replace it' : 'abcd efgh ijkl mnop' });
  const host = textInput(info.host, { autocomplete: 'off', spellcheck: false });
  const port = h('input', { class: 'input num', type: 'number', min: 1, max: 65535, value: info.port });
  const serverPart = h('div', { class: 'form-part' },
    h('p', {}, 'Rota Planner sends from a Gmail or Google Workspace account, with an app password. Nothing is sent before you press Send in Publish.'),
    h('h3', { class: 'form-section' }, 'Before you start, at Google'),
    h('ol', { class: 'steps-list' },
      h('li', {}, 'The account needs 2-Step Verification (Google Account › Security).'),
      h('li', {}, 'Signed in to that account, open myaccount.google.com/apppasswords, type a name such as “Rota Planner”, and copy the 16-letter code Google shows.')),
    explain('What is an app password?',
      'A 16-letter code that lets one program send e-mail from the account. It is not the account’s password, and it cannot open or change the account’s settings.',
      'You can cancel it at any time on the same Google page. If Google does not offer that page, your organisation does not allow app passwords: send through a Google script instead.'),
    h('h3', { class: 'form-section' }, 'The account'),
    h('div', { class: 'form-grid' }, field('Address that sends', address), field('Name people see', name)),
    field('App password', password, 'Kept on this computer only. Never shown again, never in a backup copy or sent to the other computers.'),
    h('details', { class: 'explain' }, h('summary', {}, 'Another provider than Gmail'),
      h('div', { class: 'form-grid' }, field('Mail server', host), field('Port', port, '587, or 465'))));
  const show = () => {
    scriptPart.hidden = method !== 'script';
    serverPart.hidden = method !== 'smtp';
    if (method === 'script') showSteps();
  };
  const body = h('div', { class: 'form-part setup-window' },
    segmented([{ value: 'script', label: 'A Google script' }, { value: 'smtp', label: 'A mail server' }], method,
      { label: 'How to send', onchange: (value) => { method = value; fill(result); show(); } }),
    scriptPart, serverPart, result,
    h('p', { class: 'faint' }, 'When you send, names and shifts travel through Google (or the mail provider you chose). People’s addresses are never kept: you give the list each time.'));
  show();
  const test = h('button', { class: 'btn primary', type: 'button' }, 'Save and send a test');
  const remove = h('button', { class: 'btn ghost danger', type: 'button', hidden: !info.has_password }, 'Remove');
  const dialog = openDialog({
    title: 'Sending from Rota Planner', wide: true,
    body: [body],
    actions: [remove, h('span', { class: 'spacer' }), h('button', { class: 'btn', type: 'button', onclick: () => dialog.close() }, 'Cancel'), test],
  });
  test.onclick = async () => {
    test.disabled = true;
    fill(result, h('p', { class: 'muted' }, method === 'script' ? 'Asking your Google script… (up to half a minute the first time)' : 'Connecting to the mail server…'));
    try {
      const account = method === 'script' ? { method: 'script', url: url.value, name: scriptName.value }
        : { address: address.value, name: name.value, password: password.value, host: host.value, port: port.value };
      await api.post('/api/mail/save', { account });
      const answer = await api.post('/api/mail/test', {});
      dialog.close();
      toast(`It works: a test message was sent to ${answer.sent_to}`);
      onChange(answer);
    } catch (error) {
      // The account may be saved even though the test failed: show why, and offer Remove.
      fill(result);
      formError(result, errorText(error));
      try {
        const now = await api.get('/api/mail');
        remove.hidden = !now.has_password;
        onChange(now);
      } catch { /* keep what is shown */ }
    }
    test.disabled = false;
  };
  remove.onclick = async () => {
    try {
      const answer = await api.post('/api/mail/remove', {});
      dialog.close();
      toast('Sending from Rota Planner is off');
      onChange(answer);
    } catch (error) {
      formError(result, errorText(error));
    }
  };
}

/** The line in Settings: off, on, or set up but not working, with what to do. */
export function mailLine() {
  const box = h('div', { class: 'status-block' }, statusLine({ iconName: 'message', title: 'Sending from Rota Planner', text: 'Loading…' }));
  const show = (info) => {
    setSession({ mailInfo: info });
    const change = (label) => h('button', { class: 'btn', type: 'button', onclick: () => openMailSetup(info, show) }, label);
    if (info.configured) {
      const sendTest = h('button', { class: 'btn', type: 'button', onclick: async () => {
        sendTest.disabled = true;
        try {
          const answer = await api.post('/api/mail/test', {});
          toast(`It works: a test message was sent to ${answer.sent_to}`);
          show(answer);
        } catch (error) {
          toast(errorText(error), { tone: 'bad' });
          api.get('/api/mail').then(show).catch(() => {});
        }
        sendTest.disabled = false;
      } }, 'Send a test');
      fill(box, statusLine({ iconName: 'message', title: 'Sending from Rota Planner', state: ['On', 'ok'],
        text: `Sends from ${info.address}. “E-mail…” beside a person’s schedule writes to them (Publish, the S window, Build); “E-mail everyone…” to all who have shifts. Their calendar file goes with it unless you untick it.`,
        actions: [sendTest, change('Change…')] }));
    } else if (info.has_password) {
      fill(box, statusLine({ iconName: 'message', title: 'Sending from Rota Planner', state: ['Not working', 'warn'],
        text: info.method === 'script' ? 'A Google script is saved but its test did not work. Open it to see why, try again, or remove it.'
          : `An account is saved (${info.address}) but its test did not work. Open it to see why, try again, or remove it.`,
        actions: [change('Fix…')] }));
    } else {
      fill(box, statusLine({ iconName: 'message', title: 'Sending from Rota Planner', state: ['Off'],
        text: 'Optional. Today you copy each message into your own e-mail. With a Google account, Rota Planner can send them itself, to one person or to everyone, with their calendar file if you wish.',
        actions: [change('Set up…')] }));
    }
  };
  api.get('/api/mail').then(show).catch((error) => formError(box, errorText(error)));
  return box;
}

// ---- Sending: shared pieces ---------------------------------------------------------

const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** "Attach the calendar file": remembered on this computer, on unless unticked once. */
const calendarToggle = (label) => toggle(label, state.ui.mailCalendar !== false, (e) => setUi({ mailCalendar: e.target.checked }));
const withCalendar = () => state.ui.mailCalendar !== false;

/** What the printouts say while the rota is not published: what is sent may still change. */
function phaseNotice(phase) {
  if (!phase || phase.published) return null;
  return h('div', { class: 'notice warn' }, icon('alert'),
    h('span', {}, `The rota is not published yet (printouts say “${phase.print_says}”): what people receive may still change.`));
}

/** Ask the program how the sending goes until it is done; returns how to stop asking. */
function watchSending(draw) {
  let timer = 0;
  let stopped = false;
  const tick = async () => {
    try {
      const status = await api.get('/api/mail/status');
      if (stopped) return;
      draw(status);
      if (status.done) return;
    } catch { /* the next tick tries again */ }
    if (!stopped) timer = setTimeout(tick, 700);
  };
  timer = setTimeout(tick, 400);
  return () => { stopped = true; clearTimeout(timer); };
}

/** After a sending: the finder's "E-mailed" marks are asked for again. */
const afterSending = () => setSession({ schedules: null });

// ---- One person ---------------------------------------------------------------------

const ONE_WORDS = {
  invalid: ['This does not look like an e-mail address yet.', false, ''],
  new: ['A new address.', true, 'Keep it for next time'],
  recognised: ['Their address (recognised from their replies).', true, 'Keep it with them'],
  changed: ['Different from the address kept for them.', true, 'Keep this one instead'],
};

/** E-mail one person their schedule: at the address kept, or one typed now (kept if wished). */
export async function openMailOne(personId) {
  const month = state.month;
  if (!month) return;
  let data;
  try {
    data = await api.get(monthPath(month.id, `/personal?person=${encodeURIComponent(personId)}`));
  } catch (error) {
    toast(errorText(error), { tone: 'bad' });
    return;
  }
  const address = textInput(data.email, { type: 'email', autocomplete: 'off', spellcheck: false, placeholder: 'name@example.org' });
  const said = h('p', { class: 'field-hint', 'aria-live': 'polite' });
  const keep = toggle('Keep it for next time', false);
  const result = h('div', { class: 'form-part', role: 'status' });
  const send = h('button', { class: 'btn primary', type: 'button' }, icon('message'), 'Send');
  const typed = () => address.value.trim();
  const showKeep = (shown, label = '', on = false) => {
    keep.hidden = !shown;
    keep.lastChild.textContent = label;
    keep.input.checked = on;
  };

  // What the address typed is (theirs, new, another one, someone else's) comes from the program.
  let asked = 0;
  let timer = 0;
  const describe = async () => {
    const mine = (asked += 1);
    const text = typed();
    said.classList.remove('warn-text');
    send.disabled = !text;  // an empty field never sends to the address kept behind it
    if (!text) {
      said.textContent = data.email ? `Type the address of ${data.full}.` : `No address is kept for ${data.full}: type it.`;
      showKeep(false);
      return;
    }
    if (data.email && text.toLowerCase() === data.email) {
      said.textContent = 'Their address, kept with them (People).';
      showKeep(false);
      return;
    }
    let answer;
    try {
      answer = await api.post('/api/people/emails/check', { person_id: personId, address: text });
    } catch {
      return;
    }
    if (mine !== asked) return;
    if (answer.state === 'other') {
      said.textContent = `This is the address kept for ${answer.owner}.`;
      said.classList.add('warn-text');
      showKeep(true, `Keep it for ${data.full} instead`, false);
      return;
    }
    const [words, shown, label] = ONE_WORDS[answer.state] || ONE_WORDS.invalid;
    said.textContent = words;
    if (answer.state === 'changed') said.classList.add('warn-text');
    showKeep(shown && !(answer.state === 'recognised' && !answer.keep), label, answer.keep);
  };
  address.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(describe, 300); });
  address.addEventListener('keydown', (event) => { if (event.key === 'Enter') { event.preventDefault(); send.click(); } });

  let stop = null;
  const dialog = openDialog({
    title: `E-mail ${data.full}’s schedule`, changes: true,
    subtitle: `${month.title} · from ${state.session.mailInfo?.address || 'the account set up in Settings'}`,
    body: [
      phaseNotice(month.phase),
      data.mailed ? h('p', { class: 'muted' }, 'Already e-mailed this version: sending again is fine.') : null,
      field('To', address), said, keep,
      data.shifts ? calendarToggle('Attach their calendar file')
        : h('p', { class: 'faint' }, 'No shift this month: the message says so, with no calendar file.'),
      h('details', { class: 'explain' }, h('summary', {}, 'The message'), h('pre', { class: 'finder-text' }, data.message)),
      result],
    actions: [h('span', { class: 'spacer' }), h('button', { class: 'btn', type: 'button', onclick: () => dialog.close() }, 'Cancel'), send],
    onClose: () => { clearTimeout(timer); stop?.(); },
  });
  describe();
  address.focus();
  address.select();

  send.onclick = async () => {
    send.disabled = true;
    fill(result, h('p', { class: 'muted' }, state.session.mailInfo?.method === 'script'
      ? 'Sending through your Google script… (up to half a minute the first time)' : 'Sending…'));
    try {
      needPen();  // another computer edits: say so, send nothing
      const started = await api.post(monthPath(month.id, '/mail/one'), {
        person_id: personId, address: typed(), keep: !keep.hidden && keep.input.checked,
        calendar: Boolean(data.shifts) && withCalendar() });
      stop = watchSending((status) => {
        if (!status.done) return;
        afterSending();
        if (status.sent) {
          if (started.keep) loadSetup().catch(() => {});  // kept once sent: the People screen shows it
          dialog.close();
          toast(`${data.full}’s schedule was sent to ${started.to}${started.keep ? ' (address kept)' : ''}`);
        } else {
          send.disabled = false;
          fill(result);
          formError(result, status.problem || status.failed[0]?.reason || 'The message was not sent.');
        }
      });
    } catch (error) {
      send.disabled = false;
      fill(result);
      formError(result, errorText(error));
    }
  };
}

// ---- Everyone -----------------------------------------------------------------------

const MATCH_WORDS = {
  recognised: ['Recognised', 'ok'], name: ['By name', 'ok'], check: ['Check', 'warn'],
  unknown: ['Not found', 'bad'], duplicate: ['Twice', ''],
};
const STATUS_WORDS = {
  recognised: 'Same as kept', new: 'New', changed: 'Different from the one kept', other: 'Kept for someone else',
};
const WHO = [
  { value: 'all', label: 'Everyone with shifts' },
  { value: 'changed', label: 'Only where shifts changed' },
  { value: 'new', label: 'Only those not e-mailed yet' },
];

/** E-mail everyone concerned their schedule, at the addresses kept with them. */
export function openMailer({ who: firstWho = 'all' } = {}) {
  const month = state.month;
  if (!month) return;
  let who = WHO.some((w) => w.value === firstWho) ? firstWho : 'all';
  const body = h('div', { class: 'mailer' });
  const actions = h('div', { class: 'mailer-actions' });
  let stop = null;
  let sending = false;
  const dialog = openDialog({
    title: `E-mail the schedules of ${month.title}`, wide: true,
    subtitle: 'One message per person, with their shifts. Nothing is sent before the last step.',
    body: [body], actions: [actions],
    onClose: () => { stop?.(); if (sending) toast('The sending goes on: Rota Planner finishes it by itself.'); },
  });
  const buttons = (...items) => fill(actions, h('span', { class: 'spacer' }), ...items);
  const closeButton = () => h('button', { class: 'btn', type: 'button', onclick: () => dialog.close() }, 'Close');

  // Step 1: who to write to, the calendar file, and how many messages that makes
  const stepWho = () => {
    const summary = h('div', { class: 'mailer-summary', role: 'status' }, h('p', { class: 'muted' }, 'Counting…'));
    const go = h('button', { class: 'btn primary', type: 'button', disabled: true }, 'Next');
    let asked = 0;
    const refresh = async () => {
      const mine = (asked += 1);
      go.disabled = true;
      let plan;
      try {
        plan = await api.post(monthPath(month.id, '/mail/plan'), { who });
      } catch (error) {
        if (mine === asked) fill(summary, h('p', { class: 'form-error' }, errorText(error)));
        return;
      }
      if (mine !== asked) return;  // a newer choice is being worked out
      const missing = plan.without_address;
      fill(summary,
        h('p', {}, h('strong', {}, `${plural(plan.count, 'message')} to send`)),
        missing.length ? h('div', { class: 'notice warn' }, icon('alert'), h('span', {},
          `No address for ${missing.length}, who get no message: ${missing.slice(0, 30).join(', ')}${missing.length > 30 ? ', …' : ''}`,
          h('br'), 'Add their addresses, or send theirs by hand.'))
          : h('p', { class: plan.concerned ? 'ok-text' : 'muted' }, plan.concerned ? 'Everyone concerned has an address.' : 'Nobody to write to with this choice.'),
        h('div', { class: 'card-actions' }, h('button', { class: 'btn', type: 'button', onclick: stepList }, 'Add addresses from a list…')));
      go.textContent = plan.count ? `Next: send ${plural(plan.count, 'message')}` : 'Next';
      go.disabled = !plan.count;
      go.onclick = () => stepConfirm(plan);
    };
    fill(body,
      h('h3', { class: 'form-section' }, 'Who to write to'),
      segmented(WHO, who, { label: 'Who to write to', onchange: (value) => { who = value; refresh(); } }),
      calendarToggle('Attach each person’s calendar file'),
      summary);
    buttons(closeButton(), go);
    refresh();
  };

  // Adding addresses: a list of names and addresses, checked, then kept with the people confirmed
  const text = h('textarea', { class: 'input textarea', rows: 7,
    placeholder: 'Paste names and addresses: a table copied from a sheet (the availability form’s replies work as they are),\nor one per line, such as: Ana Berg <ana@example.org>' });
  const file = h('input', { type: 'file', accept: '.csv,.tsv,.txt,.xlsx', class: 'file' });
  let list = null;  // what was given, sent again to keep the addresses

  const stepList = () => {
    fill(body,
      h('p', { class: 'muted' }, 'Each address is recognised, or found by the name. You see them all, and only those you confirm are kept with the person (People screen), to send them their schedule.'),
      field('Names and addresses', text), field('Or a file (CSV or Excel)', file));
    buttons(h('button', { class: 'btn', type: 'button', onclick: stepWho }, 'Back'),
      h('button', { class: 'btn primary', type: 'button', onclick: checkList }, 'Check the list'));
  };

  const checkList = async () => {
    list = { text: text.value };
    if (file.files[0]) {
      list.file = await readFileBase64(file.files[0]);
      list.filename = file.files[0].name;
    }
    try {
      stepMatch(await api.post('/api/people/emails/preview', list));
    } catch (error) {
      formError(body, errorText(error));
    }
  };

  const stepMatch = (preview) => {
    const rows = preview.rows.map((row) => ({ ...row }));
    const everyone = new Map(preview.everyone.map((p) => [p.id, p]));
    const go = h('button', { class: 'btn primary', type: 'button' });
    const count = () => {
      const n = rows.filter((r) => r.keep && r.person_id).length;
      go.textContent = n ? `Keep ${plural(n, 'address', 'addresses')}` : 'Keep';
      go.disabled = !n;
    };
    const statusText = (row) => (row.email_status ? STATUS_WORDS[row.email_status] : '—');
    const showStatus = (row, cell) => {
      cell.textContent = statusText(row);
      cell.className = row.email_status === 'changed' || row.email_status === 'other' ? 'warn-text' : 'muted';
    };

    // A person chosen by hand: what the address is for them, and whether to keep it, come from the program.
    const personSelect = (row, tick, nowCell) => h('select', { class: 'select', 'aria-label': `Person for ${row.name || row.address}`,
      onchange: async (e) => {
        const chosen = e.target.value || null;
        row.person_id = chosen;
        row.email_status = '';
        row.keep = false;
        tick.checked = false;
        showStatus(row, nowCell);
        count();
        if (!chosen) return;
        try {
          const answer = await api.post('/api/people/emails/check', { person_id: chosen, address: row.address });
          if (row.person_id !== chosen) return;  // chosen again meanwhile
          row.email_status = answer.state === 'invalid' ? '' : answer.state;
          row.keep = answer.keep;
          tick.checked = row.keep;
          showStatus(row, nowCell);
          count();
        } catch { /* left unticked */ }
      } },
    h('option', { value: '' }, '— nobody —'),
    row.suggestions.length ? h('optgroup', { label: 'Suggested' }, row.suggestions.map((id) => h('option', { value: id, selected: id === row.person_id },
      everyone.get(id)?.name || id))) : null,
    h('optgroup', { label: 'Everyone' }, preview.everyone.map((p) => h('option', { value: p.id, selected: !row.suggestions.length && p.id === row.person_id }, p.name))));

    const table = (part) => h('div', { class: 'table-scroll' }, h('table', { class: 'table compact' },
      h('thead', {}, h('tr', {}, h('th', {}, 'Keep'), h('th', {}, 'In the list'), h('th', {}, 'Address'), h('th', {}, 'Person'), h('th', {}, 'Now'))),
      h('tbody', {}, part.map((row) => {
        const tick = h('input', { type: 'checkbox', checked: row.keep, 'aria-label': `Keep the address of ${row.name || row.address}`,
          onchange: (e) => { row.keep = e.target.checked && Boolean(row.person_id); e.target.checked = row.keep; count(); } });
        const now = h('span', {});
        showStatus(row, now);
        return h('tr', {},
          h('td', {}, tick),
          h('td', {}, row.name || '—', ' ', badge(...MATCH_WORDS[row.match])),
          h('td', { class: 'muted' }, row.address),
          h('td', {}, row.match === 'recognised' ? everyone.get(row.person_id)?.name : personSelect(row, tick, now)),
          h('td', {}, now));
      }))));

    const counts = { recognised: 0, name: 0, check: 0, unknown: 0, duplicate: 0 };
    rows.forEach((r) => { counts[r.match] += 1; });
    const same = (r) => r.match === 'recognised' && r.email_status === 'recognised' && !r.keep;
    fill(body,
      h('p', { class: 'muted' }, `${plural(rows.length, 'address', 'addresses')}: ${counts.recognised} recognised, ${counts.name} found by name, ${counts.check} to check, ${counts.unknown} not found`
        + (counts.duplicate ? `, ${counts.duplicate} given twice` : '') + '.'),
      table(rows.filter((r) => !same(r))),
      rows.some(same) ? h('details', { class: 'version-history' }, h('summary', {}, `${rows.filter(same).length} already kept`), table(rows.filter(same))) : null);
    buttons(h('button', { class: 'btn', type: 'button', onclick: stepList }, 'Back'), go);
    go.onclick = async () => {
      go.disabled = true;
      try {
        const done = await saveSetup('people/emails/save', { ...list,
          rows: rows.filter((r) => r.keep && r.person_id).map((r) => ({ row: r.row, person_id: r.person_id })) });
        toast(`${plural(done.kept, 'address', 'addresses')} kept with the people`);
        list = null;
        text.value = '';
        file.value = '';
        stepWho();
      } catch (error) {
        go.disabled = false;
        formError(body, errorText(error));
      }
    };
    count();
  };

  // Step 2: the last look before sending
  const stepConfirm = (plan) => {
    const { phase } = plan;
    const calendar = withCalendar();
    fill(body,
      h('p', {}, h('strong', {}, plural(plan.count, 'message')), ` will be sent from ${state.session.mailInfo?.address || 'the account'}, each with the person’s shifts`
        + (calendar ? ' and their calendar file.' : ', without a calendar file.')),
      phaseNotice(phase),
      phase.published && phase.changes ? h('p', { class: 'muted' }, `${phase.changes} change${phase.changes === 1 ? '' : 's'} since version ${phase.version}: changed shifts are marked “(changed)” in the messages.`) : null,
      h('p', { class: 'muted' }, 'A sent message cannot be taken back.'));
    buttons(h('button', { class: 'btn', type: 'button', onclick: stepWho }, 'Back'), closeButton(),
      h('button', { class: 'btn primary', type: 'button', onclick: async (e) => {
        const go = e.currentTarget;  // after an await, the event no longer knows its button
        go.disabled = true;
        try {
          needPen();  // another computer edits: say so, send nothing
          stepProgress(await api.post(monthPath(month.id, '/mail/send'), { who, calendar }));
        } catch (error) {
          go.disabled = false;
          formError(body, errorText(error));
        }
      } }, icon('message'), `Send ${plural(plan.count, 'message')} now`));
  };

  // Step 3: progress, then the report
  const stepProgress = (first) => {
    sending = true;
    const draw = (s) => {
      const finished = s.sent + s.failed.length;
      fill(body,
        h('p', {}, s.done ? h('strong', {}, `${s.sent} of ${s.total} sent.`) : `Sending… ${finished} of ${s.total}`),
        h('div', { class: 'progress', role: 'progressbar', 'aria-valuemin': '0', 'aria-valuemax': String(s.total), 'aria-valuenow': String(finished) },
          h('span', { style: { width: `${s.total ? Math.round((finished / s.total) * 100) : 0}%` } })),
        s.problem ? h('p', { class: 'form-error' }, s.problem) : null,
        s.done && s.stopped ? h('p', { class: 'warn-text' }, `Stopped: ${s.total - finished} not sent.`) : null,
        s.failed.length ? [h('h3', { class: 'form-section' }, `Not sent (${s.failed.length})`),
          h('ul', { class: 'summary-list' }, s.failed.map((f) => h('li', {}, h('strong', {}, f.name), ` · ${f.reason}`)))] : null,
        s.done && !s.failed.length && !s.problem && !s.stopped ? h('p', { class: 'ok-text' }, 'Everyone has their schedule.') : null);
      if (s.done) {
        sending = false;
        buttons(closeButton());
        afterSending();
        loadMailInfo();
      }
    };
    buttons(h('button', { class: 'btn', type: 'button', onclick: () => api.post('/api/mail/stop', {}).catch(() => {}) }, 'Stop'));
    draw(first);
    if (!first.done) stop = watchSending(draw);
  };

  stepWho();
}
