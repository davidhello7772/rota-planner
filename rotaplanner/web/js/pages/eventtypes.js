// Event types (Retreat, Festival…): the kinds of event and the tasks such events
// need on top of the usual ones. An event of a type starts with copies of these
// tasks, which can then be changed for it alone. A type is shown on the board of
// Tasks & Areas (typical side) like an event: `typeSubject` describes it for
// pages/tasks-event.js; `editType` is its settings window.
import { badge, field, formError, openDialog, textInput, toggle } from '../components.js';
import { h } from '../dom.js';
import { icon } from '../icons.js';
import { errorText, failed, saveSetup } from '../setup.js';
import { state } from '../state.js';

// Quick fills of a new type's form.
const STARTERS = [
  { name: 'Retreat', big: false, tasks_on_main_rota: true, hint: 'A few extra tasks, printed on the main rota too (hot chocolate on the first day…)' },
  { name: 'Festival', big: true, tasks_on_main_rota: false, hint: 'A big event with many tasks of its own, printed on its own rota' },
];

/** Resolves true when it was saved (otherwise it said why). */
async function send(path, body, message) {
  try {
    await saveSetup(path, body, { message });
    return true;
  } catch (error) {
    failed(error);
    return false;
  }
}

/**
 * The settings of a type (`type` null: a new one, which can start from a quick fill).
 * `onAdded(type)`: called with a new type once it is saved.
 */
export function editType(type, { onAdded = null } = {}) {
  const name = textInput(type?.name, { autofocus: true, placeholder: 'e.g. Retreat, Festival, Course' });
  const big = toggle('Big event (shown first in the Event view; its tasks start off the printed main rota)', type?.big);
  const onMain = toggle('Print its tasks on the main rota too', type ? type.tasks_on_main_rota : true);
  // Until chosen by hand, big events keep their tasks on their own rota.
  let touched = Boolean(type);
  onMain.input.addEventListener('change', () => { touched = true; });
  big.input.addEventListener('change', () => { if (!touched) onMain.input.checked = !big.input.checked; });
  // A new type: "Start with" fills the form (name and both choices), to adjust before adding.
  const starterHint = h('span', { class: 'field-hint', 'aria-live': 'polite' }, 'Fills in the name and the two choices below; change them as you like.');
  const starters = type ? null : h('div', { class: 'field' },
    h('span', { class: 'field-label' }, 'Start with'),
    h('div', { class: 'quick-fill', role: 'group', 'aria-label': 'Start with' },
      STARTERS.map((starter) => h('button', { class: 'btn small', type: 'button', title: starter.hint, onclick: () => {
        name.value = starter.name;
        big.input.checked = starter.big;
        onMain.input.checked = starter.tasks_on_main_rota;
        touched = true;
        starterHint.textContent = starter.hint;
      } }, starter.name))),
    starterHint);
  const save = async () => {
    try {
      const before = new Set(state.session.setup.event_types.map((t) => t.id));
      const result = await saveSetup('event-types/save', { type: { id: type?.id, name: name.value, big: big.input.checked,
        tasks_on_main_rota: onMain.input.checked } }, { message: type ? 'Type changed' : 'Type added: now give it its tasks' });
      dialog.close();
      const added = type ? null : result.event_types.find((t) => !before.has(t.id));
      if (added) onAdded?.(added);
    } catch (error) {
      formError(dialog.panel.querySelector('.modal-body'), errorText(error));
    }
  };
  const dialog = openDialog({ changes: true,
    title: type ? type.name : 'New event type',
    subtitle: 'Events of this type start with its tasks; each event can then differ.',
    body: [starters, field('Name', name), big, onMain,
      h('p', { class: 'field-hint' }, 'The tasks are always on the rota to fill (Build) and on the event’s own printout. This only decides the printed main rota; each event can still decide for itself.')],
    actions: [type ? h('button', { class: 'btn ghost danger', type: 'button', onclick: async () => {
      if (await send('event-types/delete', { id: type.id }, `${type.name} removed · events already planned keep their tasks`)) dialog.close();
    } }, 'Remove') : null,
    h('span', { class: 'spacer' }),
    h('button', { class: 'btn', type: 'button', onclick: () => dialog.close() }, 'Cancel'),
    h('button', { class: 'btn primary', type: 'button', onclick: save }, type ? 'Save' : 'Add type')],
  });
}

/**
 * An event type as the board shows it (see pages/tasks-event.js): its tasks over
 * `areas`, the typical month's (archived ones flagged).
 */
export function typeSubject(type, areas) {
  const setup = state.session.setup;
  return {
    kind: 'type', id: type.id, name: type.name, tasks: type.tasks, areas,
    typeName: type.name, followsYes: type.tasks_on_main_rota, oneDay: false,
    eventDays: setup.event_days,
    subtitle: `For every ${type.name}`,
    startFrom: { scope: 'typical', type: type.id },
    copyFrom: { scope: 'typical', from: type.id },
    forType: null,  // it is the type itself
    emptyText: 'No task yet: what does every event of this type need that the usual tasks do not cover?',
    strip: [
      type.big ? badge('Big event', 'warn') : null,
      badge(type.tasks_on_main_rota ? 'Printed on the main rota too' : 'Printed on its own rota only', type.tasks_on_main_rota ? '' : 'info'),
      h('button', { class: 'btn small', type: 'button', dataset: { focusId: `type-settings-${type.id}` }, onclick: () => editType(type) },
        icon('sliders'), 'Type settings'),
      h('span', { class: 'muted lens-note' }, 'Every new event of this type starts with these tasks. Events already planned keep theirs.'),
    ],
    saveTask: (fields) => saveSetup('event-types/tasks/save', { task: { ...fields, type_id: type.id } },
      { message: fields.id ? 'Task changed' : 'Task added' }),
    removeTask: (task) => send('event-types/tasks/delete', { type_id: type.id, id: task.id }, 'Task removed'),
    moveTask: (from, to) => {
      const ids = type.tasks.map((t) => t.id);
      ids.splice(to, 0, ...ids.splice(from, 1));
      return send('event-types/tasks/order', { type_id: type.id, ids });
    },
    // Usual tasks with a number of their own during such events: every new event of the type starts with them.
    needs: type.usual || [],
    needChoices: type.usual_choices || [],
    needsTitle: 'Usual tasks, different during such events',
    duringText: `during every ${type.name}`,
    duringLead: `During every new ${type.name}`,
    needNote: 'Events of this type added later start with it. Events already planned keep theirs.',
    saveNeed: ({ task_id: taskId, people }) => saveSetup('event-types/needs/save', { type_id: type.id, task_id: taskId, people },
      { message: people === null ? 'Back to usual' : 'Number saved' }),
    // Numbers kept for tasks the typical month does not have: said under the strip (the program's words).
    note: type.usual_elsewhere?.text || null,
  };
}
