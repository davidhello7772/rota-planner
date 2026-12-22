// The form of a task, in a drawer: one skeleton for every kind of task, so they
// read alike: Name · Area · When · Who · How many people? · the buttons.
//
//   editUsualTask: a usual task of a month or of the typical month (Tasks & Areas,
//                  pages/tasks-usual.js): its weekdays, parts of the day, priority.
//   editEventTask: a task of an event or of an event type (pages/tasks-event.js
//                  `openSubjectTask`, from the board and from the rota): which days of
//                  the event, its times (each with its own number of people), printed
//                  on the main rota or not; a new one can start from an existing task.
//
// An existing task's form offers "Copy or move…": it closes, and the window of
// copytasks.js opens with that task ticked.
//
// Two rotas, two words: the rota to FILL (Build) always has every task; the
// PRINTED main rota has an event's tasks only if the event says so, and a task
// can answer differently from the rest of its event. The event's own printout
// always has them all.
import { chipChoice, field, formError, groupedSelect, numberInput, openDrawer, segmented, select, textInput, toggle } from './components.js';
import { fill, h } from './dom.js';
import { icon } from './icons.js';
import { api } from './api.js';
import { openCopyTasks } from './copytasks.js';
import { hint } from './help.js';
import { openBoard } from './ui.js';
import { errorText, PERIOD_LABELS, PRIORITY_LABELS, WEEKDAYS } from './setup.js';
import { skillSelect } from './skills.js';

/**
 * The choices of the Area list: the areas in use, and the task's own area even
 * when archived ("Kitchen (archived)"), so that saving never moves it elsewhere.
 * `own`: { id, name } of the task's area when it is archived and may be missing
 * from `areas` (the month's Set up data lists only the areas in use), else null.
 */
function areaOptions(areas, ownId, own = null) {
  const options = areas.filter((a) => !a.archived || a.id === ownId)
    .map((a) => ({ value: a.id, label: a.archived ? `${a.name} (archived)` : a.name }));
  if (own && !options.some((o) => o.value === own.id)) options.push({ value: own.id, label: `${own.name} (archived)` });
  return options;
}

/** The buttons at the bottom: what acts on the task at the left, Cancel and Save at the right. */
const footer = (left, close, submit, isNew) => [...left, h('span', { class: 'spacer' }),
  h('button', { class: 'btn', type: 'button', onclick: close }, 'Cancel'),
  h('button', { class: 'btn primary', type: 'button', onclick: submit }, isNew ? 'Add task' : 'Save')];

/**
 * "Copy or move…": closes the form (what was typed in it is not saved) and opens the
 * window with this task ticked. `copyFrom`: { scope, from } (copytasks.js); `ids`:
 * the task's ids (every time of a task in several).
 */
const copyButton = (copyFrom, ids, close) => h('button', { class: 'btn ghost', type: 'button',
  title: 'Copy it or move it elsewhere on the board; changes not saved in this form are dropped', onclick: () => {
    close();
    openCopyTasks({ ...copyFrom, ticked: ids });
  } }, 'Copy or move…');

// ---- A usual task -----------------------------------------------------------------

/**
 * "During events: Weekend retreat: 2 people · Winter festival: not needed": what the
 * month's events (or the event types) say for the task, as the program words it
 * (`during`, sent with the task); each name opens the board on that event or type.
 * Nothing for a new task.
 */
function duringLine(during, close) {
  if (!during) return null;
  const go = (item) => () => {
    close();
    openBoard(item.kind === 'type' ? { side: 'typical', typeId: item.id } : { side: 'month', eventId: item.id });
  };
  return h('p', { class: 'field-hint' },
    during.items.length ? [h('span', {}, during.title), ' ', during.items.map((item, index) => [index ? ' · ' : null,
      h('button', { class: 'link', type: 'button', onclick: go(item) }, item.text)])] : null,
    during.hint ? [during.items.length ? ' ' : null, during.hint] : null);
}

/**
 * The form of a usual task (`task` null: a new one, in `areaId`). `areas`: those of its
 * configuration (archived ones flagged); `subtitle`: "For December 2026".
 * `save(path, body, message)`: sends a change of the configuration (`saveConfig`), a promise.
 * `copyFrom`: { scope, from: 'usual' } to offer "Copy or move…" (not for an archived task), or null.
 */
export function editUsualTask({ task, areaId = null, areas, subtitle, save, copyFrom = null }) {
  const t = task || { name: '', area_id: areaId, skill_id: null, start: '', end: '', time_label: '',
    hours: 0, headcount: { default: 1 }, priority: 'normal' };
  const name = textInput(t.name, { autofocus: true });
  const area = select(areaOptions(areas, t.area_id), t.area_id);
  const start = h('input', { class: 'input', type: 'time', value: t.start || '' });
  const end = h('input', { class: 'input', type: 'time', value: t.end || '' });
  const hours = numberInput(t.hours || '', { min: 0, max: 24, step: 0.25 });
  const label = textInput(t.time_label, { placeholder: 'e.g. 10:00–15:00 at weekends, or Done by 9 am' });
  // Parts of the day: several can be ticked; "Any time" stands alone.
  let partsTouched = false;
  const parts = chipChoice(Object.entries(PERIOD_LABELS).map(([value, text]) => ({ value, label: text })), t.periods || ['morning'], {
    label: 'Parts of the day',
    onchange: (chosen, clicked) => {
      partsTouched = true;
      if (clicked === 'anytime' && chosen.includes('anytime')) parts.setValue(['anytime']);
      else if (clicked !== 'anytime') parts.setValue(chosen.filter((v) => v !== 'anytime'));
    },
  });
  const skill = skillSelect(t.skill_id);
  const priority = segmented(Object.entries(PRIORITY_LABELS).map(([value, text]) => ({ value, label: text })), t.priority, { label: 'Priority' });

  // How many people, per weekday.
  const counts = {};
  const countInput = (key, value) => {
    counts[key] = numberInput(value || '', { min: 0, max: 30, step: 1, placeholder: '0', 'aria-label': key });
    return counts[key];
  };
  const usual = (key) => t.headcount[key] ?? t.headcount.default ?? 0;
  const everyDay = numberInput('', { min: 0, max: 30, step: 1, placeholder: '–', 'aria-label': 'Same every day' });
  everyDay.addEventListener('input', () => WEEKDAYS.forEach(([key]) => { counts[key].value = everyDay.value; }));
  const table = h('table', { class: 'count-table' },
    h('thead', {}, h('tr', {}, WEEKDAYS.map(([, text]) => h('th', {}, text)), h('th', {}, 'All days'))),
    h('tbody', {}, h('tr', {},
      WEEKDAYS.map(([key]) => h('td', {}, countInput(key, usual(key) || ''))),
      h('td', {}, everyDay))));

  // The program says how long the times make, and which parts of the day they cover.
  let asked = 0;
  const syncHours = async () => {
    const mine = (asked += 1);
    let answer;
    try {
      answer = await api.post('/api/tasks/times', { start: start.value, end: end.value });
    } catch { return; }  // the hours and parts stay as they are; saving says what is wrong, if anything
    if (mine !== asked) return;  // the times changed again meanwhile
    if (answer.hours !== null) hours.value = answer.hours;
    // A new task: tick the parts of the day its times cover, until ticked by hand.
    if (!task && !partsTouched && answer.periods) parts.setValue(answer.periods);
  };
  start.addEventListener('change', syncHours);
  end.addEventListener('change', syncHours);

  const payload = (extra = {}) => {
    const headcount = Object.fromEntries(Object.entries(counts).map(([key, input]) => [key, input.value]).filter(([, v]) => v !== ''));
    return {
      task: { id: t.id, name: name.value, area_id: area.value, start: start.value, end: end.value, hours: hours.value,
        time_label: label.value, periods: parts.getValue(), skill_id: skill.value || null, priority: priority.getValue(),
        headcount, archived: t.archived || false, ...extra },
    };
  };
  const attempt = async (path, body, message) => {
    try {
      await save(path, body, message);
      drawer.close();
    } catch (error) {
      formError(drawer.panel.querySelector('.drawer-body'), errorText(error));
    }
  };

  const drawer = openDrawer({ changes: true,
    title: task ? task.name : 'New task',
    subtitle,
    body: [
      field('Name', name),
      field('Area', area),
      h('h3', { class: 'form-section' }, 'When'),
      h('div', { class: 'form-grid three' }, field('Starts', start), field('Ends', end), field('Hours counted', hours, 'From the times; change it if needed')),
      field('Other times or note', label),
      h('div', { class: 'field' }, h('span', { class: 'field-label' }, 'Parts of the day'), parts,
        h('span', { class: 'field-hint' }, 'Morning until 14:00, afternoon 14:00–17:00, evening after 17:00. Someone must be free for every part ticked. "Any time": only a whole day away blocks someone.')),
      h('h3', { class: 'form-section' }, 'Who'),
      field('Skill needed', skill),
      h('div', { class: 'field' }, h('span', { class: 'field-label' }, 'Priority'), priority,
        h('span', { class: 'field-hint' }, 'When people are short, essential tasks are filled first and optional ones left open.')),
      h('h3', { class: 'form-section' }, 'How many people?'),
      table,
      h('p', { class: 'field-hint' }, 'Single days can be changed on the rota itself.'),
      duringLine(task?.during, () => drawer.close()),
    ],
    actions: footer([
      task ? h('button', { class: 'btn ghost', type: 'button', onclick: () => attempt('tasks/duplicate', { id: t.id }, 'Task duplicated') }, 'Duplicate') : null,
      task ? h('button', { class: 'btn ghost', type: 'button',
        onclick: () => attempt('tasks/save', payload({ archived: !t.archived }), t.archived ? 'Task restored' : 'Task archived') },
      t.archived ? 'Restore' : 'Archive') : null,
      task && copyFrom && !t.archived ? copyButton(copyFrom, [t.id], () => drawer.close()) : null,
    ], () => drawer.close(), () => attempt('tasks/save', payload(), 'Task saved'), !task),
  });
}

// ---- A task of an event or of an event type ------------------------------------------

/** Is the task printed on the main rota: like the rest of its event, or yes / no for itself. */
const ownChoice = (task) => (task.on_month_rota === true ? 'yes' : task.on_month_rota === false ? 'no' : 'follow');
const OWN_VALUE = { follow: null, yes: true, no: false };

function printOptions(followsYes) {
  return [
    { value: 'follow', label: `Like the event (${followsYes ? 'yes' : 'no'})` },
    { value: 'yes', label: 'Yes' },
    { value: 'no', label: 'No' },
  ];
}

const PRINT_HELP = 'Every task is on the rota to fill (Build) and on the event’s own printout. This only decides the printed main rota.';

/** Is the task cut into several times (each filled on its own). */
export const isCut = (task) => (task.times?.length || 1) > 1;

/** "14:00–17:00 (2) · 17:00–19:00 (1)": the times of a task in several, each with its people. */
export const timesText = (task) => task.times.map((t) => `${t.time || 'any time'} (${t.people})`).join(' · ');

/** "2 people are placed on 19:00–20:00: …": what saving does to a time taken away that has people on it. */
function removedText(time) {
  const who = time.placed === 1 ? '1 person is' : `${time.placed} people are`;
  return `${who} placed on ${time.time || 'this time'}: saving takes them off (Undo puts them back).`;
}

const EMPTY = { name: '', start: '', end: '', skill_id: null, people: 1, event_days: 'all', on_month_rota: null };

/**
 * "Start from": a list of the tasks a new one can start from, filled when the program
 * sends them (`query`: { scope, event?, type? }, see /api/tasks/starting-points). Until
 * then, or if they cannot be had, it offers only "A new task (empty)". `apply(fields)`:
 * fields to put in the form, null for an empty one.
 */
function startFrom(query, apply) {
  const empty = { value: '', label: 'A new task (empty)' };
  const list = groupedSelect([empty], '');
  let chosen = new Map();
  list.addEventListener('change', () => apply(chosen.get(list.value) || null));
  const params = new URLSearchParams(Object.entries(query).filter(([, v]) => v));
  api.get(`/api/tasks/starting-points?${params}`).then((answer) => {
    if (!list.isConnected) return;  // the form was closed meanwhile
    chosen = new Map();
    const groups = answer.groups.map((group, g) => ({ label: group.label, options: group.tasks.map((task, i) => {
      chosen.set(`${g}:${i}`, task.fields);
      return { value: `${g}:${i}`, label: task.label };
    }) }));
    list.replaceChildren(...groupedSelect([empty, ...groups], '').children);
  }).catch(() => {});  // nothing to start from: the list keeps its first choice
  return field('Start from', list, 'The form is filled in from it; change what differs. Nothing is saved until “Add task”.');
}

/**
 * The drawer with every detail of one task of an event or of an event type (`task`
 * null: a new one), as the program sends it (`times`: one line per time, `placed`:
 * people on it). `areas`: those of its scope, archived ones flagged; `areaId`: the
 * area a new task starts with (else the first one). `subtitle`: "For Weekend retreat",
 * "For every Retreat". `startFrom`: the query of "Start from" (a new task only), or null.
 * `forType`: { name, has } when the task can be kept for the event's type too ("Also
 * for every new Retreat"; `has`: the type has a task of this name), else null.
 * `save(fields, { forType })` and `remove()` return promises; a failed save shows its
 * message in the form. `copyFrom`: { scope, from } of its event or type, to offer
 * "Copy or move…" (an existing task only), or null.
 */
export function editEventTask({ task, subtitle, areas, eventDays, followsYes, oneDay = false, areaId = null,
  startFrom: query = null, forType = null, save, remove, copyFrom = null }) {
  const live = areas.filter((a) => !a.archived);
  const firstArea = live.some((a) => a.id === areaId) ? areaId : live[0]?.id;
  const t = task || { ...EMPTY, area_id: firstArea };
  const name = textInput(t.name, { autofocus: true, placeholder: 'e.g. Hot chocolate' });
  const own = task?.area_archived ? { id: task.area_id, name: task.area } : null;
  const area = select(areaOptions(task ? areas : live, t.area_id, own), t.area_id);
  // Hours are worked out from the times; a task in one time without times can still count some.
  const hours = numberInput(t.start && t.end ? '' : (t.hours || ''), { min: 0, max: 24, step: 0.25, placeholder: 'From the times' });
  const hoursField = field('Hours counted', hours, 'Empty: from the times');
  const skill = skillSelect(t.skill_id);
  const days = segmented(Object.entries(eventDays).map(([value, label]) => ({ value, label })), t.event_days, { label: 'Which days' });
  const printed = segmented(printOptions(followsYes), ownChoice(t), { label: 'Printed on the main rota' });
  const also = forType ? toggle(task && forType.has ? `Also change it in the ${forType.name} type` : `Also for every new ${forType.name}`, false) : null;

  // The times: each line is a time as the server sent it (`placed`: people on it), or a new one.
  // Its number of people is beside it while there are several; with one, under "How many people?".
  const makeRow = (time) => {
    const row = { time,
      start: h('input', { class: 'input', type: 'time', value: time.start || '' }),
      end: h('input', { class: 'input', type: 'time', value: time.end || '' }),
      people: numberInput(time.people ?? 1, { min: 1, max: 30, step: 1 }),
      remove: h('button', { class: 'btn ghost icon-only small', type: 'button', title: 'Remove this time' }, icon('close')) };
    row.remove.addEventListener('click', () => removeRow(row));
    return row;
  };
  const given = task?.times?.length ? task.times
    : [{ id: task?.id, start: t.start, end: t.end, people: t.people, time: t.time, placed: 0 }];
  let rows = given.map(makeRow);
  const removed = [];  // times the server sent, taken away in this form
  const timesList = h('div', { class: 'times-list' });
  const removedNote = h('div', { class: 'times-removed', 'aria-live': 'polite' });
  const addTime = h('button', { class: 'btn small', type: 'button' }, icon('plus'), 'Add another time');
  const peoplePart = h('div', { class: 'field' });
  const peopleLabel = oneDay ? 'People' : 'People each day';
  const drawTimes = () => {
    const several = rows.length > 1;
    rows.forEach((row, index) => {
      const n = index + 1;
      row.start.setAttribute('aria-label', several ? `Time ${n} starts` : 'Starts');
      row.end.setAttribute('aria-label', several ? `Time ${n} ends` : 'Ends');
      row.people.setAttribute('aria-label', several ? `People for time ${n}` : peopleLabel);
      row.remove.setAttribute('aria-label', `Remove time ${n}`);
    });
    timesList.classList.toggle('single', !several);
    fill(timesList,
      h('div', { class: 'time-row time-head', 'aria-hidden': 'true' },
        h('span', {}, 'Starts'), h('span', {}), h('span', {}, 'Ends'), several ? [h('span', {}, 'People'), h('span', {})] : null),
      rows.map((row, index) => h('div', { class: 'time-row', role: 'group', 'aria-label': several ? `Time ${index + 1}` : 'Time' },
        row.start, h('span', { class: 'time-dash', 'aria-hidden': 'true' }, '–'), row.end,
        several ? [row.people, row.remove] : null)));
    hoursField.hidden = several;
    fill(peoplePart, several
      ? h('p', { class: 'field-hint' }, 'Each time has its own number, beside it above.')
      : [h('span', { class: 'field-label' }, peopleLabel), rows[0].people]);
    fill(removedNote, removed.filter((row) => row.time.placed > 0)
      .map((row) => h('p', { class: 'field-hint times-warning' }, removedText(row.time))));
  };
  const removeRow = (row) => {
    const at = rows.indexOf(row);
    rows.splice(at, 1);
    if (row.time.id) removed.push(row);
    drawTimes();
    (rows.length > 1 ? rows[Math.min(at, rows.length - 1)].remove : addTime).focus();
  };
  addTime.addEventListener('click', () => {
    const last = rows.at(-1);
    const row = makeRow({ start: last?.end.value || '', end: '', people: last ? last.people.value : 1 });
    rows.push(row);
    drawTimes();
    row.end.focus();
  });
  drawTimes();

  /** Put ready-made fields in the form ("Start from"); null: as a new, empty task. */
  const apply = (fields) => {
    const f = fields || { ...EMPTY, area_id: firstArea, hours: null, times: [{ start: '', end: '', people: 1 }] };
    name.value = f.name;
    if (f.area_id && [...area.options].some((o) => o.value === f.area_id)) area.value = f.area_id;
    skill.value = f.skill_id && [...skill.options].some((o) => o.value === f.skill_id) ? f.skill_id : '';
    skill.dispatchEvent(new Event('change'));  // the list remembers it (see skillSelect)
    hours.value = f.hours ?? '';
    days.setValue(f.event_days in eventDays ? f.event_days : 'all');
    printed.setValue(ownChoice(f));
    rows = f.times.map(makeRow);
    drawTimes();
  };

  const submit = async () => {
    try {
      await save({ id: t.id, name: name.value, area_id: area.value, hours: rows.length === 1 ? hours.value : '',
        skill_id: skill.value || null, event_days: oneDay ? 'all' : days.getValue(),
        on_month_rota: OWN_VALUE[printed.getValue()],
        times: rows.map((row) => ({ id: row.time.id, start: row.start.value, end: row.end.value, people: row.people.value })) },
      { forType: Boolean(also?.input.checked) });
      drawer.close();
    } catch (error) {
      formError(drawer.panel.querySelector('.drawer-body'), errorText(error));
    }
  };
  const drawer = openDrawer({ changes: true,
    title: task ? task.name : 'New task', subtitle,
    body: [
      !task && query ? startFrom(query, apply) : null,
      field('Name', name),
      field('Area', area),
      h('h3', { class: 'form-section' }, 'When'),
      oneDay ? null : h('div', { class: 'field' }, h('span', { class: 'field-label' }, 'Which days of the event'), days),
      h('div', { class: 'field' }, timesList,
        h('div', {}, addTime),
        h('span', { class: 'field-hint' }, 'Cut a long task into shorter shifts. Each time is filled on its own; the rota shows the name once.'),
        removedNote),
      hoursField,
      h('h3', { class: 'form-section' }, 'Who'),
      field('Skill needed', skill),
      h('h3', { class: 'form-section' }, 'How many people?'),
      peoplePart,
      h('div', { class: 'field' }, h('span', { class: 'field-label' }, 'Printed on the main rota?'), printed,
        h('span', { class: 'field-hint' }, PRINT_HELP)),
      also ? h('div', { class: 'field' }, h('div', { class: 'toggle-line' }, also, hint('alsoForType')),
        h('span', { class: 'field-hint' }, 'Events already planned keep theirs.')) : null,
    ],
    actions: footer([
      task && remove ? h('button', { class: 'btn ghost danger', type: 'button',
        onclick: async () => { if (await remove() !== false) drawer.close(); } }, 'Remove') : null,
      task && copyFrom ? copyButton(copyFrom, [task.id, ...(task.times || []).map((time) => time.id)], () => drawer.close()) : null,
    ], () => drawer.close(), submit, !task),
  });
}
