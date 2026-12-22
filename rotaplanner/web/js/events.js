// The events of the month at the top: their settings window (Event settings, the
// same from Set up, the rota and Tasks & Areas), the form of one of their tasks (taskform.js),
// and an event as the board of Tasks & Areas shows it (`eventSubject`, drawn by
// pages/tasks-event.js).
//
// Two rotas, two words: the rota to FILL (Build) always has every task of an
// event; the PRINTED main rota has them only if the event says so ("Print its
// tasks on the main rota too"). The event's own printout always has them all.
import { changeMonth, createMonth } from './actions.js';
import { api, monthPath } from './api.js';
import { badge, changes, field, formError, openDialog, select, textInput, toggle } from './components.js';
import { formatDate, h } from './dom.js';
import { addDays, datesBetween } from './build/range.js';
import { icon } from './icons.js';
import { originLegend } from './origin.js';
import { openSubjectTask } from './pages/tasks-event.js';
import { errorText, failed, loadSetup } from './setup.js';
import { setSession, setUi, state } from './state.js';
import { openBoard, openMenu, toast } from './ui.js';

// ---- Shared with Set up ---------------------------------------------------------

/** Dates an event or closure may use: the days of `month` (anything with `days`), and running into the months around it. */
export function dateBounds(month) {
  return { min: addDays(month.days[0].date, -31), max: addDays(month.days.at(-1).date, 31) };
}

/**
 * An event runs into months not created yet: offer to create them now, so the
 * whole event can be planned (and printed) before that month is prepared.
 */
export function offerMissingMonths(missing, itemName) {
  if (!missing?.length) return;
  const names = missing.map((m) => m.title).join(' and ');
  const dialog = openDialog({ changes: true,
    title: `Create ${names} now?`,
    subtitle: `${itemName} runs into ${names}, which is not created yet.`,
    body: [h('p', {}, `Create it now to plan the whole event: it starts with the same tasks as ${state.month.title}, the regular week, and this event. Its days count in that month's hours.`),
      h('p', { class: 'muted' }, 'Later is fine too: the event will be there when the month is created.')],
    actions: [h('span', { class: 'spacer' }),
      h('button', { class: 'btn', type: 'button', onclick: () => dialog.close() }, 'Later'),
      h('button', { class: 'btn primary', type: 'button', onclick: async () => {
        try {
          for (const m of missing) await createMonth(m.id, `month:${state.month.id}`);
          dialog.close();
          toast(`${names} created · open the Event view to plan the whole event`);
        } catch (error) {
          formError(dialog.panel.querySelector('.modal-body'), errorText(error));
        }
      } }, `Create ${names}`)],
  });
}

/** What the server needs to save an event, from the event as saved plus what changed. */
export const eventFields = (event, patch = {}) => ({ id: event.id, name: event.name, start: event.start, end: event.end,
  big: event.big, type_id: event.type_id || null, tasks_on_main_rota: event.tasks_on_main_rota, ...patch });

/** The month's set-up (events and their tasks), fetched if the one held is another month's, or when
    `fresh` is asked (people may have been placed since). False when it failed (said). */
export async function haveMonthSetup({ fresh = false } = {}) {
  try {
    if (fresh || state.session.monthSetup?.id !== state.month.id) {
      setSession({ monthSetup: await api.get(monthPath(state.month.id, '/setup')) });
    }
    return true;
  } catch (error) {
    failed(error);
    return false;
  }
}

/** What choosing a type brings, from the type's tasks as the server sent them (`added`: the event exists already). */
export function bringsText(type, added) {
  const n = type.tasks.length;
  if (!n) return 'This type has no task yet.';
  const names = type.tasks.map((t) => t.name).join(', ');
  const what = n === 1 ? `Brings its task: ${names}.` : `Brings its ${n} tasks: ${names}.`;
  if (added) return `${what} ${n === 1 ? 'It is' : 'They are'} added when you save.`;
  return `${what} Once the event is added you can change ${n === 1 ? 'it, remove it' : 'them, remove some'} or add others.`;
}

/** Keep an event's tasks as those of its type, so the next event of that type gets them. */
export function saveAsType(event, ownType, types) {
  const name = textInput(ownType?.name || '', { autofocus: true, placeholder: 'e.g. Retreat, Festival', list: 'event-type-names' });
  const names = h('datalist', { id: 'event-type-names' }, types.map((t) => h('option', { value: t.name })));
  const save = async () => {
    try {
      await changeMonth('events/save-as-type', { event_id: event.id, name: name.value }, `${name.value.trim()}: tasks saved for next time`);
      dialog.close();
      loadSetup().catch(() => {});  // the types (Tasks & Areas, typical side) changed: load them again
    } catch (error) {
      formError(dialog.panel.querySelector('.modal-body'), errorText(error));
    }
  };
  const dialog = openDialog({ changes: true,
    title: ownType ? `Update the ${ownType.name} type` : 'Save as an event type',
    subtitle: `${event.tasks.map((t) => t.name).join(', ')}.`,
    body: [field('Event type', name, 'The name of an existing type updates it.'), names,
      h('p', { class: 'muted' }, 'The next event of this type starts with these tasks. Events already planned keep theirs. Types are also edited in Tasks & Areas › Typical month & event types.')],
    actions: [h('span', { class: 'spacer' }),
      h('button', { class: 'btn', type: 'button', onclick: () => dialog.close() }, 'Cancel'),
      h('button', { class: 'btn primary', type: 'button', onclick: save }, 'Save')],
  });
}

// ---- What the event forms need ----------------------------------------------------

/**
 * The events of the month at the top and what their forms need, from Tasks & Areas'
 * configuration of that month (`config`, with its `events`): { events, areas,
 * eventDays, types, legend, titles }.
 */
export function boardContext(config) {
  const setup = state.session.setup;
  return { events: config.events, areas: config.areas, eventDays: config.event_days,
    types: setup.event_types, legend: config.origin_legend, titles: config.scopes };
}

/** The same from the month's Set up data. */
function setupContext(monthSetup) {
  return { events: monthSetup.events, areas: monthSetup.areas, eventDays: monthSetup.event_days,
    types: monthSetup.event_types, legend: state.month?.origin_legend, titles: null };
}

/**
 * What the forms of event `eventId` (null: a new event) need, with `event` (null when
 * there is none of that id): from Tasks & Areas when it holds the month at the top
 * (no request), else from the month's Set up data (fetched if needed). `fresh`: always
 * asked again (from the rota, where people placed since change what a task's form
 * says). Null when it could not be loaded (said).
 */
export async function eventContext(eventId, { fresh = false } = {}) {
  const config = state.session.config;
  let context;
  if (!fresh && config?.scope === state.month?.id && config.events && state.session.setup) context = boardContext(config);
  else if (await haveMonthSetup({ fresh })) context = setupContext(state.session.monthSetup);
  else return null;
  return { ...context, event: eventId ? context.events.find((e) => e.id === eventId) || null : null };
}

// ---- An event on the board of Tasks & Areas --------------------------------------

/** Resolves true when it was saved (otherwise it said why). */
async function send(path, body, message) {
  try {
    await changeMonth(path, body, message);
    return true;
  } catch (error) {
    failed(error);
    return false;
  }
}

/** Build › Event view, on this event. */
function onTheRota(eventId) {
  setUi({ view: 'event' });
  setSession({ eventId });
  window.location.hash = '#/build';
}

/** "Add the tasks of a type…": the types that have tasks, in a menu under `anchor`. */
function chooseType(anchor, event, types) {
  openMenu(anchor, types.map((t) => ({ value: t.id, label: `${t.name} — ${t.tasks.map((x) => x.name).join(', ')}` })),
    (typeId) => send('events/tasks/add-type', { event_id: event.id, type_id: typeId }, undefined));
}

/**
 * "Runs into January 2027: …" when the event leaves the month at the top (null when it
 * does not). The other months are named as the program names them, when they exist.
 */
function runsIntoText(event, titles) {
  const days = state.month.days;
  const sides = [
    event.start < days[0].date ? { id: event.start.slice(0, 7), words: 'the month before' } : null,
    event.end > days.at(-1).date ? { id: event.end.slice(0, 7), words: 'the month after' } : null,
  ].filter(Boolean);
  if (!sides.length) return null;
  const known = sides.map((side) => titles?.find((s) => s.id === side.id)?.title || null);
  if (known.every(Boolean)) {
    return `Runs into ${known.join(' and ')}: the same event and tasks in ${sides.length > 1 ? 'each month' : 'both months'}.`;
  }
  return `Runs into ${sides.map((s) => s.words).join(' and ')}, not created yet: the event and its tasks will be there when that month is created.`;
}

/**
 * An event as the board shows it (see pages/tasks-event.js): its own tasks over the
 * month's areas, a strip with its name, dates, type and settings. `context`: as
 * `eventContext` gives it.
 */
export function eventSubject(event, context) {
  const types = context.types || [];
  const ownType = event.type_id ? types.find((t) => t.id === event.type_id) : null;
  const withTasks = types.filter((t) => t.tasks.length);
  const dayCount = datesBetween(event.start, event.end).length;
  const dates = event.start === event.end ? formatDate(event.start) : `${formatDate(event.start)} – ${formatDate(event.end)}`;
  const typeLink = !event.type_id ? null
    : ownType ? h('button', { class: 'link lens-type', type: 'button', dataset: { focusId: `event-type-${event.id}` },
      title: 'What every new event of this type starts with', onclick: () => openBoard({ side: 'typical', typeId: ownType.id }) },
    `${ownType.name} type`)
      : h('span', { class: 'muted' }, 'Its type no longer exists');
  const onMain = toggle('Print its tasks on the main rota too', event.tasks_on_main_rota, async (e) => {
    const input = e.target;
    const saved = await send('events/save', { event: eventFields(event, { tasks_on_main_rota: input.checked }) },
      input.checked ? 'Its tasks will be printed on the main rota too' : 'Its tasks will be printed on its own rota only');
    if (!saved) input.checked = !input.checked;  // as it still is
  });
  onMain.input.dataset.focusId = `event-on-main-${event.id}`;
  // "Add the tasks of a type…", in the strip and, while the event has no task, in the empty board (`where`).
  const addTypeTasks = (where) => (withTasks.length ? changes(h('button', { class: 'btn small', type: 'button', 'aria-haspopup': 'menu',
    dataset: { focusId: `event-add-type-${where}-${event.id}` }, onclick: (e) => chooseType(e.currentTarget, event, withTasks) },
  'Add the tasks of a type…')) : null);

  return {
    kind: 'event', id: event.id, name: event.name, tasks: event.tasks, areas: context.areas,
    typeName: event.type_name, followsYes: event.tasks_on_main_rota, oneDay: event.start === event.end,
    eventDays: context.eventDays, subtitle: `For ${event.name}`, marks: true,
    startFrom: { scope: state.month.id, event: event.id },
    copyFrom: { scope: state.month.id, from: event.id },
    forType: ownType ? { name: ownType.name } : null,
    emptyText: 'No task of its own yet. An event’s own tasks are what it needs on top of the usual ones, only on its days: registration, hot chocolate, car park… The usual tasks carry on as every day.',
    emptyActions: event.tasks.length ? null : addTypeTasks('empty'),
    onName: () => openEventSettings(event.id),
    strip: [
      h('span', { class: 'muted' }, `${dates} · ${dayCount} day${dayCount > 1 ? 's' : ''}`),
      typeLink,
      event.big ? badge('Big event', 'warn') : null,
      h('span', { class: 'lens-actions' },
        h('button', { class: 'btn small', type: 'button', dataset: { focusId: `event-settings-${event.id}` },
          title: 'Name, dates and type', onclick: () => openEventSettings(event.id) }, icon('sliders'), 'Event settings'),
        h('button', { class: 'btn small', type: 'button', dataset: { focusId: `event-rota-${event.id}` },
          title: 'This event day by day on the rota to fill (Build › Event view)', onclick: () => onTheRota(event.id) }, 'On the rota')),
    ],
    lines: [
      [changes(onMain), h('span', { class: 'faint lens-note' }, 'They are always on the rota to fill (Build) and on the event’s own printout.'),
        h('span', { class: 'lens-actions' },
          addTypeTasks('strip'),
          event.tasks.length ? changes(h('button', { class: 'btn small ghost', type: 'button', dataset: { focusId: `event-save-type-${event.id}` },
            title: 'So the next event of this type gets these tasks', onclick: () => saveAsType(event, ownType, types) },
          ownType ? `Update the ${ownType.name} type…` : 'Save as an event type…')) : null)],
      originLegend(event.tasks, context.legend, { usual: false }),
    ],
    note: runsIntoText(event, context.titles),
    saveTask: async (fields, { forType = false } = {}) => {
      // Kept for the type too: the message adds what the type did (the program's words); Undo is the event's only.
      const answer = await changeMonth('events/tasks/save', { task: { ...fields, event_id: event.id }, for_type: forType },
        forType ? (step, result) => [step?.label, result.for_type?.text].filter(Boolean).join(' · ') : undefined);
      if (answer.for_type?.changed) loadSetup().catch(() => {});  // the types (Tasks & Areas, typical side) changed
      return answer;
    },
    removeTask: (task) => send('events/tasks/delete', { id: task.id }, undefined),
    moveTask: null,  // an event's tasks keep the order they were added in
    // Usual tasks with a number of their own during this event (the program's rows and words).
    needs: event.usual || [],
    needChoices: event.usual_choices || [],
    needsTitle: 'Usual tasks, different during this event',
    duringText: `during ${event.name}`,
    duringLead: `During ${event.name}`,
    needNote: 'On every day of the event. Closures, and a number typed for one day on the rota, still win.',
    saveNeed: async ({ task_id: taskId, people, forType = false }) => {
      // The message is the step's own name, then what else the program says (people placed by hand beyond
      // the number, what the type did); Undo is the event's only.
      const answer = await changeMonth('events/needs/save', { event_id: event.id, task_id: taskId, people, for_type: forType },
        (step, result) => [step?.label, result.need?.text, result.for_type?.text].filter(Boolean).join(' · '));
      if (answer.for_type?.changed) loadSetup().catch(() => {});  // the types (Tasks & Areas, typical side) changed
      return answer;
    },
  };
}

/**
 * The form of one of an event's tasks (`taskId`: the id of any of its times), or of a
 * new one starting in `areaId` (else the area of the event's last task). From the rota
 * (the Event view, the event's name under a task) and from Tasks & Areas.
 */
export async function openEventTask(eventId, { taskId = null, areaId = null } = {}) {
  const context = await eventContext(eventId, { fresh: true });
  if (!context) return;
  if (!state.session.setup) {  // the skills of its form ("Skill needed"), not loaded yet from the rota
    try {
      await loadSetup();
    } catch (error) {
      failed(error);
      return;
    }
  }
  const { event } = context;
  const task = event && taskId ? event.tasks.find((t) => t.id === taskId || t.times?.some((x) => x.id === taskId)) : null;
  if (!event || (taskId && !task)) {
    toast(`This task is not part of ${state.month.title}: change it from the month the event starts in.`, { tone: 'bad' });
    return;
  }
  openSubjectTask(eventSubject(event, context), task, areaId || event.tasks.at(-1)?.area_id);
}

// ---- Event settings --------------------------------------------------------------

/** "Its 3 tasks: Registration, Hot chocolate, Car park.", and "It also says how many people 2 usual tasks need." */
function tasksText(event) {
  const n = event.tasks.length;
  const names = event.tasks.map((t) => t.name).join(', ');
  const own = !n ? 'No task of its own yet.' : n === 1 ? `Its task: ${names}.` : `Its ${n} tasks: ${names}.`;
  const usual = event.usual?.length || 0;
  if (!usual) return own;
  return `${own} It also says how many people ${usual} usual ${usual === 1 ? 'task needs' : 'tasks need'}.`;
}

/**
 * The settings of an event of the month at the top (`eventId` null: a new one, whose
 * first day is `start` if given): name, type, days, Big event. Its tasks are on the
 * board of Tasks & Areas, where "See or change its tasks" goes. `onAdded(event)`: a new
 * event was added (then the message says only what was done, with Undo); else the
 * message offers "Its tasks".
 */
export async function openEventSettings(eventId = null, { start: day = null, onAdded = null } = {}) {
  const context = await eventContext(eventId);
  if (!context) return;
  const { event, types } = context;
  if (eventId && !event) {
    toast(`This event is not part of ${state.month.title} any more.`, { tone: 'bad' });
    return;
  }
  const month = state.month;
  const first = month.days[0].date;
  const typeOf = (id) => types.find((t) => t.id === id);
  const name = textInput(event?.name, { autofocus: !event, placeholder: 'e.g. Weekend retreat' });
  const { min, max } = dateBounds(month);
  const start = h('input', { class: 'input', type: 'date', value: event?.start || day || first, min, max });
  const end = h('input', { class: 'input', type: 'date', value: event?.end || event?.start || day || first, min, max });
  start.addEventListener('change', () => { if (end.value < start.value) end.value = start.value; });
  const big = toggle('Big event (shown first in the Event view; its tasks start off the printed main rota)', event?.big);
  // The type of event (Retreat, Festival…) brings the tasks such events need.
  const kind = types.length ? select([{ value: '', label: 'No type' }, ...types.map((t) => ({ value: t.id, label: t.name }))],
    event?.type_id || '', { 'aria-describedby': 'event-type-hint' }) : null;
  const typeHint = h('p', { class: 'field-hint', id: 'event-type-hint', 'aria-live': 'polite' });
  const listed = kind?.value ?? '';  // what the list showed when the window opened
  const describeType = () => {
    if (!kind) return;
    const chosen = typeOf(kind.value);
    let text = '';
    if (!event) text = chosen ? bringsText(chosen, false) : 'You add its tasks in Tasks & Areas once it is added.';
    else if (kind.value === listed) text = '';
    else if (!chosen) text = 'Its tasks stay.';
    else if (!event.tasks.length) text = bringsText(chosen, true);
    else if (!chosen.tasks.length) text = 'Its tasks stay. This type has no task yet.';
    else text = `Its tasks stay; the ${chosen.name} tasks it does not have yet are added when you save.`;
    typeHint.textContent = text;  // never hidden: a live region that appears is often not read out
  };
  kind?.addEventListener('change', () => {
    if (typeOf(kind.value)) big.input.checked = typeOf(kind.value).big;
    describeType();
  });
  const typeField = kind ? field('Event type', kind) : null;
  typeField?.append(typeHint);
  describeType();
  // No type to choose yet: say what a type is, and where to make one.
  const noTypes = kind ? null : h('div', { class: 'field' },
    h('span', { class: 'field-label' }, 'Event type'),
    h('p', { class: 'field-hint' }, 'No event type yet. A type (Retreat, Festival…) keeps the tasks such events need, so each new one gets them at once.'),
    h('div', {}, h('button', { class: 'btn small', type: 'button', onclick: () => {
      dialog.close();
      openBoard({ side: 'typical' });
    } }, 'Set up event types')),
    h('p', { class: 'field-hint' }, event ? 'Or give this event its tasks in Tasks & Areas, then choose ' : 'Or add this event, give it its tasks in Tasks & Areas, then choose ',
      h('strong', {}, 'Save as an event type'), '.'));

  // The type chosen in the list; the list left as it was, or no list: the event keeps its own
  // (also a type deleted since, which the list cannot show).
  const chosenType = () => (kind && kind.value !== listed ? kind.value : event?.type_id || '');
  const edited = () => name.value !== event.name || start.value !== event.start || end.value !== event.end
    || big.input.checked !== Boolean(event.big) || (kind && kind.value !== listed);
  const body = () => dialog.panel.querySelector('.modal-body');

  /** Save the form; resolves true when saved (a refusal is shown in the form). */
  const save = async () => {
    const before = new Set(context.events.map((e) => e.id));
    const typeId = chosenType();
    const fields = { id: event?.id, name: name.value, start: start.value, end: end.value, big: big.input.checked, type_id: typeId || null };
    // A new event starts as its type says; an existing one keeps its own choice.
    fields.tasks_on_main_rota = event ? event.tasks_on_main_rota
      : typeOf(typeId) ? typeOf(typeId).tasks_on_main_rota : !big.input.checked;
    // A new event: the message says what it got, with the way to its tasks (unless the board shows it at once).
    const addedOf = (answer) => answer.events.find((e) => !before.has(e.id));
    const more = event || onAdded ? null : (answer) => {
      const added = addedOf(answer);
      return added ? { label: added.tasks.length ? 'Its tasks' : 'Add its tasks', onAction: () => openBoard({ side: 'month', eventId: added.id }) } : null;
    };
    try {
      // A type chosen (or changed): the program gives the event the type's tasks it
      // does not have yet, in the same step (one Undo takes back both).
      const result = await changeMonth('events/save', { event: fields }, undefined, { more });
      dialog.close();
      offerMissingMonths(result.missing_months, name.value.trim());
      const added = event ? null : addedOf(result);
      if (added) onAdded?.(added);
      return true;
    } catch (error) {
      formError(body(), errorText(error));
      return false;
    }
  };
  const remove = async () => {
    try {
      await changeMonth('events/delete', { id: event.id }, event.tasks.length ? `Event and its tasks removed: ${event.name}` : undefined);
      dialog.close();
    } catch (error) {
      formError(body(), errorText(error));
    }
  };
  const dialog = openDialog({ changes: true,
    title: event ? event.name : 'Add an event',
    subtitle: event || !kind ? '' : 'Choose its type to give it the tasks such events need.',
    body: [
      kind ? h('div', { class: 'form-grid' }, field('Name', name), typeField) : [field('Name', name), noTypes],
      h('div', { class: 'form-grid' }, field('First day', start), field('Last day', end)),
      big,
      h('p', { class: 'field-hint' }, 'It can run into the month before or after: those days are planned with their own month, and the event is printed whole. During the event, a usual task needs its usual number, unless the event says its own (Tasks & Areas › the event › “+ A usual task…”).')],
    actions: [event ? h('button', { class: 'btn ghost danger', type: 'button', onclick: remove }, 'Remove') : null,
      h('span', { class: 'spacer' }),
      h('button', { class: 'btn', type: 'button', onclick: () => dialog.close() }, 'Cancel'),
      h('button', { class: 'btn primary', type: 'button', onclick: save }, event ? 'Save' : 'Add event')],
  });
  if (!event) return;
  // Its tasks, and the way to them: outside the form, so it can be followed while another computer edits.
  body().append(h('div', { class: 'event-tasks-line' },
    h('p', {}, tasksText(event)),
    h('button', { class: 'btn small', type: 'button', onclick: async () => {
      if (edited()) {
        if (!await save()) return;  // saved first (which closes the window); a refusal stays in the form
      } else dialog.close();
      openBoard({ side: 'month', eventId: event.id });
    } }, event.tasks.length || event.usual?.length ? 'See or change its tasks' : 'Add its tasks')));
}
