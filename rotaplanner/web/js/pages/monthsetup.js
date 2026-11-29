// Set up: create next month in one click, then mark what is different
// (events, closures, notes) on a calendar of the month.
import { changeMonth, createMonth } from '../actions.js';
import { api, monthPath } from '../api.js';
import { badge, changes, chipChoice, field, formError, openDialog, segmented, textInput } from '../components.js';
import { fill, formatDate, formatHours, h } from '../dom.js';
import { dateBounds, openEventSettings } from '../events.js';
import { hint } from '../help.js';
import { icon } from '../icons.js';
import { errorText, failed } from '../setup.js';
import { setMonth, setSession, setUi, state } from '../state.js';
import { openBoard, toast } from '../ui.js';

const KINDS = [
  { value: 'closed', label: 'Closed' },
  { value: 'offrota', label: 'Off-rota event' },
  { value: 'note', label: 'Note' },
];
const KIND_HELP = {
  closed: 'Nobody is needed: for the whole centre, or only the areas you choose. Some tasks can be kept (security…).',
  offrota: 'Something happening outside the rota, shown on it for information.',
  note: 'A reminder shown on the rota and on what is printed.',
};

let loading = null;  // month id being fetched, so a render does not ask twice

async function loadMonthSetup() {
  if (!state.month || loading === state.month.id) return;
  loading = state.month.id;
  try {
    setSession({ monthSetup: await api.get(monthPath(loading, '/setup')) });
  } finally {
    loading = null;
  }
}

// ---- Creating a month -----------------------------------------------------

let loadingNew = false;

async function loadNewMonth() {
  if (loadingNew) return;
  loadingNew = true;
  try {
    setSession({ newMonth: await api.get('/api/new-month') });
  } finally {
    loadingNew = false;
  }
}

async function createAndOpen(choice, source) {
  const result = await createMonth(choice.id, source);
  setMonth(await api.get(monthPath(result.id)));
  setSession({ monthSetup: null, anchor: null });
  await loadMonthSetup();
  toast(`${choice.title} created · ${result.placed} shifts filled from the regular week`);
}

function createCard(info) {
  const free = info.choices.filter((c) => !c.exists);
  if (!free.length) return null;
  let choice = free[0];
  const which = segmented(free.map((c) => ({ value: c.id, label: c.title })), choice.id, {
    label: 'Month', onchange: (id) => { choice = free.find((c) => c.id === id); button.textContent = `Create ${choice.title}`; },
  });
  const source = h('select', { class: 'select', 'aria-label': 'Tasks and areas from' },
    info.sources.map((s) => h('option', { value: s.id, selected: s.id === info.default_source },
      `${s.label} · ${s.tasks} tasks${s.id === info.default_source ? ' (same as last month)' : ''}`)));
  const button = changes(h('button', { class: 'btn primary big', type: 'button', onclick: async () => {
    button.disabled = true;
    try {
      await createAndOpen(choice, source.value);
    } catch (error) {
      button.disabled = false;
      failed(error);
    }
  } }, `Create ${choice.title}`));

  return h('section', { class: 'card create-card' },
    h('div', { class: 'create-main' },
      h('h2', {}, 'Next month'),
      free.length > 1 ? which : null,
      h('p', { class: 'muted' }, `Same tasks and areas as the month you choose below, and the regular week already filled in (${info.regulars} commitments). Then mark what is different: events, closures, availability.`),
      field('Tasks and areas from', source)),
    h('div', { class: 'create-action' }, button));
}

// ---- Events, closures and notes -------------------------------------------

function editMarker(marker, defaults = {}) {
  const setup = state.session.monthSetup;
  const first = setup.days[0].date;
  const m = marker || { kind: defaults.kind || 'closed', label: '', start: defaults.date || first, end: defaults.date || first, area_ids: [], keep_task_ids: [] };
  const help = h('p', { class: 'field-hint' }, KIND_HELP[m.kind]);
  const keepBox = h('div', {});
  const kind = segmented(KINDS, m.kind, { label: 'Kind', onchange: (value) => {
    help.textContent = KIND_HELP[value];
    keepBox.hidden = value !== 'closed';
  } });
  const label = textInput(m.label, { autofocus: true, placeholder: 'e.g. Centre closed for Christmas' });
  const { min, max } = dateBounds(setup);
  const start = h('input', { class: 'input', type: 'date', value: m.start, min, max });
  const end = h('input', { class: 'input', type: 'date', value: m.end, min, max });
  start.addEventListener('change', () => { if (end.value < start.value) end.value = start.value; });
  const areas = chipChoice(setup.areas.map((a) => ({ value: a.id, label: a.name })), m.area_ids, { label: 'Areas' });
  const keep = chipChoice(setup.tasks.map((t) => ({ value: t.id, label: t.name })), m.keep_task_ids, { label: 'Tasks kept' });
  keepBox.append(h('h3', { class: 'form-section' }, 'Tasks still needed'), keep);
  keepBox.hidden = m.kind !== 'closed';
  const save = async () => {
    try {
      const result = await changeMonth('markers/save', { marker: { id: m.id, kind: kind.getValue(), label: label.value, start: start.value,
        end: end.value, area_ids: areas.getValue(), keep_task_ids: keep.getValue() } }, undefined);
      if (result.missing_months?.length) {
        toast(`Also for ${result.missing_months.map((x) => x.title).join(' and ')}: it will be there when that month is created`);
      }
      dialog.close();
    } catch (error) {
      formError(dialog.panel.querySelector('.modal-body'), errorText(error));
    }
  };
  const remove = async () => {
    await changeMonth('markers/delete', { id: m.id }, undefined);
    dialog.close();
  };
  const dialog = openDialog({ changes: true,
    title: marker ? marker.label : 'Closure, off-rota event or note', wide: true,
    body: [kind, help, field('Label', label), h('div', { class: 'form-grid' }, field('First day', start), field('Last day', end)),
      h('h3', { class: 'form-section' }, 'Areas concerned'), h('p', { class: 'field-hint' }, 'None ticked: the whole centre.'), areas, keepBox],
    actions: [marker ? h('button', { class: 'btn ghost danger', type: 'button', onclick: remove }, 'Remove') : null,
      h('span', { class: 'spacer' }),
      h('button', { class: 'btn', type: 'button', onclick: () => dialog.close() }, 'Cancel'),
      h('button', { class: 'btn primary', type: 'button', onclick: save }, marker ? 'Save' : 'Add')],
  });
}

function editDay(day) {
  const setup = state.session.monthSetup;
  const covering = (item) => item.start <= day.date && day.date <= item.end;
  const kind = segmented([{ value: '', label: 'Automatic' }, { value: 'normal', label: 'Usual day' }, { value: 'event', label: 'Event day' }],
    day.set_by_hand ? day.day_type : '', { label: 'Kind of day' });
  const save = async () => {
    await changeMonth('daytype', { date: day.date, day_type: kind.getValue() || null }, undefined);
    dialog.close();
  };
  const dialog = openDialog({ changes: true,
    title: formatDate(day.date),
    subtitle: `${day.shifts} shifts · ${formatHours(day.hours)} of work · ${day.filled} filled`,
    body: [
      h('div', { class: 'field' }, h('span', { class: 'field-label' }, 'This day is'), kind,
        h('span', { class: 'field-hint' }, 'Automatic: an event day when an event covers it.')),
      h('h3', { class: 'form-section' }, 'On this day'),
      h('ul', { class: 'day-items' },
        setup.events.filter(covering).map((e) => h('li', {}, h('button', { class: 'link', type: 'button', onclick: () => { dialog.close(); openEventSettings(e.id); } }, `Event: ${e.name}`))),
        setup.markers.filter(covering).map((m) => h('li', {}, h('button', { class: 'link', type: 'button', onclick: () => { dialog.close(); editMarker(m); } }, `${KINDS.find((k) => k.value === m.kind).label}: ${m.label}`)))),
      h('div', { class: 'card-actions' },
        changes(h('button', { class: 'btn small', type: 'button', onclick: () => { dialog.close(); openEventSettings(null, { start: day.date }); } }, 'Add an event…')),
        h('button', { class: 'btn small', type: 'button', onclick: () => { dialog.close(); editMarker(null, { kind: 'closed', date: day.date }); } }, 'Close this day…'),
        h('button', { class: 'btn small', type: 'button', onclick: () => { dialog.close(); editMarker(null, { kind: 'note', date: day.date }); } }, 'Add a note…'),
        h('button', { class: 'btn small', type: 'button', onclick: () => {
          dialog.close();
          setUi({ view: 'day' });
          setSession({ anchor: day.date });
          window.location.hash = '#/build';
        } }, 'See this day on the rota')),
    ],
    actions: [h('button', { class: 'btn', type: 'button', onclick: () => dialog.close() }, 'Cancel'),
      h('button', { class: 'btn primary', type: 'button', onclick: save }, 'Save')],
  });
}

// ---- The month at a glance ------------------------------------------------

function calendar(setup) {
  const offset = (new Date(`${setup.days[0].date}T12:00:00`).getDay() + 6) % 7;
  const maxHours = Math.max(1, ...setup.days.map((d) => d.hours));
  const itemsOn = (iso) => [
    ...setup.events.filter((e) => e.start <= iso && iso <= e.end).map((e) => h('span', { class: ['pill', e.big ? 'event big' : 'event'] }, e.name)),
    ...setup.markers.filter((m) => m.start <= iso && iso <= m.end).map((m) => h('span', { class: ['pill', m.kind] }, m.label)),
  ];
  return h('div', { class: 'month-calendar', role: 'grid', 'aria-label': `Days of ${setup.title}` },
    ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].map((d) => h('div', { class: 'cal-head', role: 'columnheader' }, d)),
    Array.from({ length: offset }, () => h('div', { class: 'cal-blank' })),
    setup.days.map((day) => h('button', {
      type: 'button', class: ['cal-day', day.weekend && 'weekend', day.day_type === 'event' && 'event-day',
        setup.markers.some((m) => m.kind === 'closed' && !m.area_ids.length && m.start <= day.date && day.date <= m.end) && 'closed'],
      onclick: () => editDay(day), 'aria-label': `${formatDate(day.date)}, ${day.shifts} shifts`,
    },
    h('span', { class: 'cal-num' }, day.day, day.set_by_hand ? h('span', { class: 'faint', title: 'Kind of day set by hand' }, ' ✎') : null),
    h('span', { class: 'cal-items' }, itemsOn(day.date)),
    h('span', { class: 'cal-load' },
      h('span', { class: 'cal-bar' }, h('span', { style: { width: `${Math.round((day.hours / maxHours) * 100)}%` } })),
      h('span', {}, `${day.shifts} · ${Math.round(day.hours)} h`)))));
}

function balance(setup) {
  // Whether the people can give what the month needs is judged by the program (totals.balance).
  const { hours_needed: needed, hours_available: available, balance: tone, hours_short: short, people, replied } = setup.totals;
  return h('div', { class: 'tiles setup-tiles' },
    h('div', { class: 'tile' }, h('span', { class: 'tile-value' }, `${Math.round(needed)} h`), h('span', { class: 'tile-label' }, 'of work to cover')),
    h('div', { class: ['tile', tone] },
      h('span', { class: 'tile-value' }, `${Math.round(available)} h`),
      h('span', { class: 'tile-label' }, `people can give${short ? ` — ${short} h short` : ''}`, hint('target'))),
    h('a', { class: 'tile', href: '#/availability' }, h('span', { class: 'tile-value' }, `${replied}/${people}`), h('span', { class: 'tile-label' }, 'availability replies')));
}

/** A card listing items, each a line (`render`); "+ `addLabel`" is the last line, adding to it. */
function listSection(title, items, empty, render, addLabel, onAdd, focusKey) {
  return h('section', { class: 'card' },
    h('div', { class: 'card-title' }, h('h2', {}, title)),
    items.length ? null : h('p', { class: 'faint' }, empty),
    h('ul', { class: 'item-list' }, items.map(render),
      h('li', {}, changes(h('button', { class: 'item item-add', type: 'button', dataset: { focusId: `add-${focusKey}` }, onclick: onAdd },
        icon('plus'), addLabel)))));
}

/** An event in the list: its line opens Event settings; "3 tasks →" (or "Add its tasks →") shows them in Tasks & Areas. */
function eventRow(event, range) {
  const n = event.tasks.length;
  return h('li', { class: 'item-row' },
    h('button', { class: 'item', type: 'button', title: 'Event settings: name, dates and type', onclick: () => openEventSettings(event.id) },
      h('strong', {}, event.name), h('span', { class: 'muted' }, range(event)), event.big ? badge('Big event', 'warn') : null,
      event.type_name ? badge(event.type_name, 'info') : null),
    h('button', { class: 'link item-go', type: 'button', title: `The tasks of ${event.name}, in Tasks & Areas`,
      onclick: () => openBoard({ side: 'month', eventId: event.id }) },
    n ? `${n} task${n > 1 ? 's' : ''} →` : 'Add its tasks →'));
}

export function mountMonthSetup(container) {
  const root = h('div', { class: 'page setup-page' });
  container.replaceChildren(root);
  setSession({ monthSetup: null });  // other screens may have changed people, tasks or availability

  function render() {
    const info = state.session.newMonth;
    if (!info) loadNewMonth().catch(() => {});  // first time, or after a month was created
    let setup = state.session.monthSetup;
    if (state.month && setup?.id !== state.month.id) {
      loadMonthSetup().catch((error) => failed(error));
      setup = null;
    }
    const range = (item) => (item.start === item.end ? formatDate(item.start) : `${formatDate(item.start)} – ${formatDate(item.end)}`);
    fill(root, 
      h('header', { class: 'page-head' },
        h('div', {}, h('h1', {}, setup ? `Set up ${setup.title}` : 'Set up'),
          h('p', { class: 'muted' }, 'Usually prepared around the 10th for the month after. When nothing changes, creating the month is enough.')),
        setup ? h('div', { class: 'page-actions' },
          h('a', { class: 'btn', href: '#/tasks', onclick: (e) => { e.preventDefault(); openBoard({ side: 'month' }); } },
            icon('layers'), 'Tasks of this month'),
          changes(h('button', { class: 'btn', type: 'button', title: 'Fill empty shifts from the regular week',
            onclick: () => changeMonth('regulars/apply', {}, undefined) }, icon('repeat'), 'Apply the regular week')),
          h('a', { class: 'btn primary', href: '#/availability' }, 'Next: availability', icon('right'))) : null),
      info ? createCard(info) : null,
      setup ? balance(setup) : null,
      setup ? h('div', { class: 'setup-grid' },
        h('section', { class: 'card calendar-card' }, h('div', { class: 'card-title' }, h('h2', {}, setup.title),
          h('span', { class: 'faint' }, 'Click a day to change it')), calendar(setup)),
        h('div', { class: 'setup-side' },
          listSection('Events and retreats', setup.events, 'No event this month.', (e) => eventRow(e, range),
            'Add an event', () => openEventSettings(null), 'event'),
          listSection('Closures and notes', setup.markers, 'Nothing closed, no note.',
            (m) => h('li', {}, h('button', { class: 'item', type: 'button', onclick: () => editMarker(m) },
              h('strong', {}, m.label), h('span', { class: 'muted' }, range(m)), badge(KINDS.find((k) => k.value === m.kind).label))),
            'Add a closure or note', () => editMarker(null), 'marker'))) : null,
      !setup && !info ? h('p', { class: 'empty' }, 'Loading…') : null);
  }

  return { render };
}
