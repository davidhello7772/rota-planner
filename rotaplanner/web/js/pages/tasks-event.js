// Tasks & Areas: the board of one "subject", an event type or an event of the
// month: a strip saying what it is, then the same kind of board as the usual
// tasks: one column per area that has something for it, its tasks as cards
// (a click opens the task's form), "+ Add a task" ending each column, and
// "+ Another area" last, for an area with nothing yet.
//
// A subject is a small object, so the same board serves an event type and an event:
//   { kind: 'type' | 'event', id, name, tasks, areas (of its scope, archived ones flagged),
//     typeName, followsYes (its tasks are printed on the main rota unless they say otherwise),
//     oneDay, eventDays, subtitle (of the task form), startFrom (the query of the form's "Start from"),
//     forType ({ name } of an event's type, to keep a task for it too; else null), emptyText, strip (nodes after the name),
//     lines (more lines of the strip, each nodes or null), note (words under the strip, or null),
//     onName (the name is a button doing this, or absent), marks (each card shows where its task
//     comes from, `task.origin`), emptyActions (nodes beside "+ Add a task" while it has none),
//     saveTask(fields, { forType }), removeTask(task) (resolves false when refused),
//     moveTask(from, to) | null (the task at `from` in `tasks` takes the place of the one at `to`) }
import { changes } from '../components.js';
import { h } from '../dom.js';
import { icon } from '../icons.js';
import { originMark } from '../origin.js';
import { setSession } from '../state.js';
import { editEventTask, isCut, timesText } from '../taskform.js';
import { openMenu } from '../ui.js';

// Areas opened with "+ Another area" during this visit, for the subject on the board:
// their columns stay (even with no task yet) until something else is shown.
let opened = { key: null, ids: [] };

/** A new visit of the screen: no area opened by hand any more. */
export function forgetOpenedAreas() {
  opened = { key: null, ids: [] };
}

const peopleText = (n) => `${n} ${n === 1 ? 'person' : 'people'}`;

/** The form of one task of the subject (`task` null: a new one, in `areaId`). */
export function openSubjectTask(subject, task, areaId = null) {
  editEventTask({
    task, subtitle: subject.subtitle, areas: subject.areas,
    eventDays: subject.eventDays, followsYes: subject.followsYes, oneDay: subject.oneDay, areaId,
    startFrom: subject.startFrom || null,
    // "Also change it in the Retreat type" when the type has this task (by name, as the program says), else "Also for every new Retreat".
    forType: subject.forType ? { name: subject.forType.name, has: Boolean(task?.from_type) } : null,
    save: (fields, options) => subject.saveTask(fields, options),
    remove: task ? () => subject.removeTask(task) : null,
  });
}

/** A task as a card: the same look as a usual task's; with the arrows when the order can change. */
function taskCard(subject, task, index, { up = null, down = null } = {}) {
  const cut = isCut(task);
  // Printed on the main rota or not, said only where the task differs from the rest of its subject.
  const note = task.on_month_rota === true && !subject.followsYes ? 'Printed on the main rota too'
    : task.on_month_rota === false && subject.followsYes ? 'Not printed on the main rota' : null;
  const content = [
    subject.marks
      ? h('span', { class: 'task-card-name' }, h('span', { class: 'task-card-title' }, task.name, originMark(task)))
      : h('span', { class: 'task-card-name' }, task.name),
    h('span', { class: 'task-card-line' }, cut ? timesText(task)
      : [task.time || 'any time', task.hours ? `${task.hours} h` : 'not counted'].join(' · ')),
    h('span', { class: 'task-card-line' }, [task.skill, cut ? null : peopleText(task.people), subject.oneDay ? null : task.days_text]
      .filter(Boolean).join(' · ')),
    note ? h('span', { class: 'task-card-line task-card-note' }, note) : null,
  ];
  const open = () => openSubjectTask(subject, task);
  if (!subject.moveTask) {
    return h('button', { class: 'task-card plain', type: 'button', dataset: { focusId: `task-${task.id}` }, onclick: open }, content);
  }
  // Buttons cannot hold buttons: the card holds the main button and the two arrows.
  // The arrows move it among the cards of its column (`up`, `down`: the places of its neighbours there).
  return h('div', { class: 'task-card plain has-arrows' },
    h('button', { class: 'task-card-main', type: 'button', dataset: { focusId: `task-${task.id}` }, onclick: open }, content),
    changes(h('span', { class: 'move-pair' },
      h('button', { class: 'btn ghost icon-only small', type: 'button', disabled: up === null, dataset: { focusId: `task-up-${task.id}` },
        'aria-label': `Move ${task.name} up`, title: 'Move up', onclick: () => subject.moveTask(index, up) }, icon('up')),
      h('button', { class: 'btn ghost icon-only small', type: 'button', disabled: down === null, dataset: { focusId: `task-down-${task.id}` },
        'aria-label': `Move ${task.name} down`, title: 'Move down', onclick: () => subject.moveTask(index, down) }, icon('down')))));
}

/**
 * One column. `area`: an area of the subject's scope, or null for the tasks whose
 * area no longer exists. A column of an archived or missing area is dimmed, with
 * no way to add to it, but its tasks are never hidden.
 */
function column(subject, area, entries) {
  const dim = !area || area.archived;
  const title = !area ? 'No area' : area.archived ? `${area.name} (archived)` : area.name;
  const key = area ? area.id : 'none';
  return h('section', { class: ['area-column', `area-${area ? area.color : 'slate'}`, dim && 'archived'] },
    h('header', { class: 'area-column-head' },
      h('span', { class: 'swatch', 'aria-hidden': 'true' }),
      h('span', { class: 'area-name' }, title)),
    h('div', { class: 'task-cards', dataset: { scrollId: `cards-${key}` } }, entries.map(({ task, index }, at) => taskCard(subject, task, index,
      { up: entries[at - 1]?.index ?? null, down: entries[at + 1]?.index ?? null }))),
    dim ? null : changes(h('button', { class: 'btn ghost add-task', type: 'button', dataset: { focusId: `add-task-${area.id}` },
      onclick: () => openSubjectTask(subject, null, area.id) }, icon('plus'), 'Add a task')),
    // Part 5: under a divider (.column-divider), the "Usual tasks, different during this event"
    // cards of this area and "+ A usual task…" go here, after "+ Add a task".
  );
}

/** The board of `subject` (see the top of this file). */
export function eventBoard(subject) {
  const key = `${subject.kind}:${subject.id}`;
  if (opened.key !== key) opened = { key, ids: [] };  // another subject: the areas opened for the last one go
  const live = subject.areas.filter((a) => !a.archived);
  const known = new Set(subject.areas.map((a) => a.id));
  const byArea = new Map();
  subject.tasks.forEach((task, index) => {
    const areaId = known.has(task.area_id) ? task.area_id : null;
    if (!byArea.has(areaId)) byArea.set(areaId, []);
    byArea.get(areaId).push({ task, index });
  });
  const shown = live.filter((a) => byArea.has(a.id) || opened.ids.includes(a.id));
  const archived = subject.areas.filter((a) => a.archived && byArea.has(a.id));
  const others = live.filter((a) => !shown.includes(a));
  const anotherArea = (e) => openMenu(e.currentTarget, others.map((a) => ({ value: a.id, label: a.name })), (areaId) => {
    opened.ids.push(areaId);
    setSession({});  // drawn again with that column
    openSubjectTask(subject, null, areaId);
  });

  const name = subject.onName
    ? h('button', { class: 'link lens-name', type: 'button', title: 'Event settings', dataset: { focusId: `lens-name-${subject.id}` },
      onclick: subject.onName }, subject.name)
    : h('strong', { class: 'lens-name' }, subject.name);
  return [
    h('div', { class: 'lens-strip' },
      h('div', { class: 'lens-line' }, name, subject.strip),
      (subject.lines || []).filter(Boolean).map((line) => h('div', { class: 'lens-line' }, line))),
    subject.note ? h('p', { class: 'muted lens-after' }, subject.note) : null,
    subject.tasks.length ? null : h('div', { class: 'empty-start' },
      h('p', { class: 'muted' }, subject.emptyText),
      live.length
        ? h('div', { class: 'card-actions' }, changes(h('button', { class: 'btn primary', type: 'button', dataset: { focusId: 'add-first-task' },
          onclick: () => openSubjectTask(subject, null, live[0].id) }, icon('plus'), 'Add a task')), subject.emptyActions || null)
        : h('p', { class: 'muted' }, 'There is no area yet: add one in Usual tasks first.')),
    h('div', { class: 'area-columns', dataset: { scrollId: `board-${subject.kind}-${subject.id}` } },
      shown.map((area) => column(subject, area, byArea.get(area.id) || [])),
      archived.map((area) => column(subject, area, byArea.get(area.id))),
      byArea.has(null) ? column(subject, null, byArea.get(null)) : null,
      others.length ? changes(h('button', { class: 'area-column add-column', type: 'button', dataset: { focusId: 'another-area' },
        'aria-haspopup': 'menu', onclick: anotherArea }, icon('plus'), 'Another area')) : null),
  ];
}
