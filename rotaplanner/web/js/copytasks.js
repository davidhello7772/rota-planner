// Tasks & Areas: the window "Copy or move tasks". The tasks of one place of the
// board (the usual tasks, an event of the month, an event type) go to another
// place of the same side, copied or moved. Everything it says comes from the
// program (/api/tasks/copy-choices, then the answer of the copy): what the tasks
// are, where they can go, what a copy becomes there, what Move does, what was done.
//
// Two ways in, the same on every board: "Copy or move tasks…" at the right of the
// Show row (`copyTasksButton`), and "Copy or move…" in the form of an existing task
// (taskform.js), which opens the window with that task ticked.
import { changeMonth } from './actions.js';
import { api } from './api.js';
import { changes, formError, groupedSelect, openDialog, segmented } from './components.js';
import { h } from './dom.js';
import { icon } from './icons.js';
import { errorText, failed, saveSetup } from './setup.js';
import { setSession, state } from './state.js';
import { openBoard, toast } from './ui.js';

const TYPICAL = 'typical';  // as pages/tasks.js names the typical month's side (not imported: it imports this file)

const MODES = [{ value: 'copy', label: 'Copy' }, { value: 'move', label: 'Move' }];

/**
 * The button of a board that opens the window with nothing ticked. `copyFrom`:
 * { scope, from } (see `openCopyTasks`); `focusId`: kept across redraws.
 */
export function copyTasksButton(copyFrom, focusId) {
  return changes(h('button', { class: 'btn small', type: 'button', dataset: { focusId }, onclick: () => openCopyTasks(copyFrom) },
    icon('copy'), 'Copy or move tasks…'));
}

/** The places as the list shows them: under their heading, in the program's order. */
function placeGroups(places) {
  const groups = new Map();
  for (const place of places) {
    if (!groups.has(place.group)) groups.set(place.group, { label: place.group, options: [] });
    groups.get(place.group).options.push({ value: place.value, label: place.label });
  }
  return [...groups.values()];
}

/** The board on the place the tasks went to (the message's "Show"). */
function showLens(scope, to) {
  if (scope === TYPICAL) return to === 'usual' ? { side: 'typical' } : { side: 'typical', typeId: to };
  return to === 'usual' ? { side: 'month' } : { side: 'month', eventId: to };
}

/** What the message says: the program's sentence, then its notes. */
const reportText = (report) => [report?.text, ...(report?.notes || [])].filter(Boolean).join(' · ');

/** The typical month's usual tasks, asked again for the board (quietly: if that fails, the board asks again). */
function refreshTypical() {
  if (state.session.config?.scope !== TYPICAL) return;
  api.get(`/api/config?scope=${TYPICAL}`)
    .then((config) => { if (state.session.config?.scope === TYPICAL) setSession({ config }); })
    .catch(() => { if (state.session.config?.scope === TYPICAL) setSession({ config: null }); });
}

/**
 * Open the window for the tasks of one place. `scope`: the month's id (the month at
 * the top) or 'typical'; `from`: 'usual', or the id of an event of that month or of
 * an event type; `ticked`: ids of the tasks ticked when it opens (a task in several
 * times is ticked when any of its times' ids is there).
 */
export async function openCopyTasks({ scope, from, ticked = [] }) {
  let choices;
  try {
    choices = await api.get(`/api/tasks/copy-choices?${new URLSearchParams({ scope, from })}`);
  } catch (error) {
    failed(error);
    return;
  }
  const want = new Set(ticked);
  const typical = scope === TYPICAL;

  // Which tasks: a tick box each, by area.
  const boxes = [];
  const areas = choices.areas.map((area) => h('fieldset', { class: ['copy-area', `area-${area.color}`] },
    h('legend', {}, h('span', { class: 'swatch', 'aria-hidden': 'true' }), area.area),
    area.tasks.map((task) => {
      const box = h('input', { type: 'checkbox', checked: want.has(task.id), value: task.id });
      boxes.push(box);
      return h('label', { class: 'copy-task' }, box,
        h('span', { class: 'copy-task-text' },
          h('span', { class: 'copy-task-name' }, task.name),
          h('span', { class: 'copy-task-line' }, task.line),
          task.placed_text ? h('span', { class: 'copy-task-line copy-task-placed' }, task.placed_text) : null));
    })));
  const tickAll = (on) => boxes.forEach((box) => { box.checked = on; });
  const allNone = h('span', { class: 'chip-tools' },
    h('button', { class: 'link', type: 'button', onclick: () => tickAll(true) }, 'All'), ' · ',
    h('button', { class: 'link', type: 'button', onclick: () => tickAll(false) }, 'None'));
  const which = boxes.length
    ? h('div', { class: 'field' }, h('span', { class: 'field-label' }, h('span', { id: 'copy-which' }, 'Which tasks'), ' ', allNone),
      h('div', { class: 'copy-list', role: 'group', 'aria-labelledby': 'copy-which' }, areas))
    : h('p', { class: 'muted' }, 'There is no task here to copy.');

  // To: the other places of the same side, and what a copy becomes there.
  const places = choices.places;
  const to = places.length ? groupedSelect(placeGroups(places), places[0].value,
    { id: 'copy-to', 'aria-describedby': 'copy-to-hint', autofocus: boxes.some((box) => box.checked) }) : null;
  const toHint = h('p', { class: 'field-hint', id: 'copy-to-hint', 'aria-live': 'polite' });
  const describePlace = () => { toHint.textContent = places.find((p) => p.value === to.value)?.becomes || ''; };
  to?.addEventListener('change', describePlace);
  // The keyboard starts on the place when a task came ticked, else on the first task.
  if (!to || !boxes.some((box) => box.checked)) boxes[0]?.setAttribute('autofocus', '');
  const where = to
    ? h('div', { class: 'field' }, h('label', { class: 'field-label', for: 'copy-to' }, 'To'), to, toHint)
    : h('p', { class: 'muted' }, typical
      ? 'There is nowhere to copy them to yet: add an event type first (“+ New event type” under Show).'
      : 'There is nowhere to copy them to yet: add an event first (“+ Add an event” under Show).');

  // Copy (keeps them here) or Move (takes them away from here): the program says what each means.
  let mode = 'copy';
  const modeHint = h('p', { class: 'field-hint', 'aria-live': 'polite' });
  const go = h('button', { class: 'btn primary', type: 'button', onclick: () => send() }, 'Copy');
  const describeMode = () => {
    modeHint.textContent = mode === 'move' ? choices.move_text : choices.copy_text;
    go.textContent = mode === 'move' ? 'Move' : 'Copy';
  };
  const modeChoice = segmented(MODES, mode, { label: 'Copy or move', onchange: (value) => { mode = value; describeMode(); } });
  if (to) describePlace();
  describeMode();

  const send = async () => {
    const ids = boxes.filter((box) => box.checked).map((box) => box.value);
    if (!ids.length) {
      formError(body(), 'Choose at least one task.');
      return;
    }
    const request = { from: choices.from.value, to: to.value, ids, move: mode === 'move' };
    const more = (answer) => (answer.copy ? { label: 'Show', onAction: () => openBoard(showLens(scope, answer.copy.to)) } : null);
    go.disabled = true;  // a second press while it is on its way would copy them twice
    try {
      if (typical) {
        // The typical month: saved at once, no Undo (saveSetup loads the event types again).
        const answer = await saveSetup('tasks/copy', request);
        dialog.close();
        toast(reportText(answer.copy), { more: more(answer) });
        refreshTypical();
      } else {
        // A month: one step, with Undo; the board and the rota are loaded again by changeMonth.
        await changeMonth('tasks/copy', request, (step, answer) => reportText(answer.copy), { more });
        dialog.close();
      }
    } catch (error) {
      go.disabled = false;
      formError(body(), errorText(error));
    }
  };

  const ready = boxes.length && to;
  const dialog = openDialog({ changes: true,
    title: choices.title, subtitle: `From ${choices.from.label}`,
    body: [
      which,
      ready ? [where, h('div', { class: 'field' }, h('span', { class: 'field-label' }, 'Copy or move'), modeChoice, modeHint)]
        : boxes.length ? where : null,
    ],
    actions: [h('span', { class: 'spacer' }),
      h('button', { class: 'btn', type: 'button', onclick: () => dialog.close() }, ready ? 'Cancel' : 'Close'),
      ready ? go : null],
  });
  const body = () => dialog.panel.querySelector('.modal-body');
  // Opened from a task's form: its line is in sight.
  boxes.find((box) => box.checked)?.closest('label')?.scrollIntoView({ block: 'nearest' });
}
