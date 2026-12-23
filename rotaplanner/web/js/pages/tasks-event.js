// Tasks & Areas: the board of one "subject", an event type or an event of the
// month: a strip saying what it is, then the same kind of board as the usual
// tasks: one column per area that has something for it, its tasks as cards
// (a click opens the task's form), "+ Add a task" ending each column, and
// "+ Another area" last, for an area with nothing yet. Under its own tasks, a
// column lists the usual tasks of its area that need another number during the
// event ("Usual tasks, different during this event": a small card each, a click
// opens its window, eventneed.js), and ends with "+ A usual task…".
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
//     moveTask(from, to) | null (the task at `from` in `tasks` takes the place of the one at `to`),
//     copyFrom ({ scope: the month's id or 'typical', from: its event's or type's id }: where
//     "Copy or move tasks…" takes them from, copytasks.js; at the right of the Show row, `eventTools`,
//     and in a task's form),
//     and for the usual tasks it gives a number of their own, as the program sends them:
//     needs (rows: { task_id, name, area_id, people, text, usually, origin? }, in area order),
//     needChoices (the usual tasks it could give one, by area: [{ area_id, area, tasks: [{ task_id, name, usually }] }]),
//     needsTitle (the divider's words), duringText ("during Weekend retreat": the window's title),
//     duringLead ("During Weekend retreat": the window's sentence), needNote (words under it, or null),
//     saveNeed({ task_id, people, forType }) (people: a number as typed, 0 for not needed, null for
//     back to usual; a promise that rejects with the program's refusal) }
// An event with a type (`forType`) shows on each of those cards where its number comes from (`origin`).
import { changes } from '../components.js';
import { copyTasksButton } from '../copytasks.js';
import { h } from '../dom.js';
import { openNeed } from '../eventneed.js';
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
    copyFrom: subject.copyFrom || null,
  });
}

/**
 * The tools of the subject's board, at the right of the Show row where the usual tasks
 * have theirs: "Copy or move tasks…" once it has a task of its own. Null: none.
 */
export function eventTools(subject) {
  if (!subject.tasks.length || !subject.copyFrom) return null;
  return h('div', { class: 'board-tools' }, copyTasksButton(subject.copyFrom, `copy-tasks-${subject.kind}-${subject.id}`));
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

/** A usual task the subject gives its own number: its name, the number ("4 people (usually 2)"), and where it comes from. */
function needCard(subject, row) {
  return h('button', { class: 'need-card', type: 'button', dataset: { focusId: `need-${row.task_id}` },
    title: 'Change the number, or go back to usual', onclick: () => openNeed(subject, row) },
  h('span', { class: 'need-card-name' }, row.name),
  h('span', { class: 'need-card-line' }, row.text),
  subject.forType && row.origin ? h('span', { class: 'need-card-line faint' }, row.origin.text) : null);
}

/** "+ A usual task…": the usual tasks of the area that the subject does not give a number yet. */
function addNeedButton(subject, area, choices) {
  return changes(h('button', { class: 'btn ghost add-task add-need', type: 'button', 'aria-haspopup': 'menu',
    dataset: { focusId: `add-need-${area.id}` },
    title: `A usual task of ${area.name} that needs more people, fewer or nobody ${subject.duringText}`,
    onclick: (e) => openMenu(e.currentTarget, choices.map((t) => ({ value: t.task_id, label: `${t.name} · usually ${t.usually}` })),
      (taskId) => openNeed(subject, choices.find((t) => t.task_id === taskId))) }, icon('plus'), 'A usual task…'));
}

/**
 * One column. `area`: an area of the subject's scope, or null for the tasks whose
 * area no longer exists. A column of an archived or missing area is dimmed, with
 * no way to add to it, but its tasks are never hidden. `needs`: the rows of
 * `subject.needs` in this area; `choices`: the tasks of its "+ A usual task…".
 */
function column(subject, area, entries, { needs = [], choices = [] } = {}) {
  const dim = !area || area.archived;
  const title = !area ? 'No area' : area.archived ? `${area.name} (archived)` : area.name;
  const key = area ? area.id : 'none';
  return h('section', { class: ['area-column', `area-${area ? area.color : 'slate'}`, dim && 'archived'] },
    h('header', { class: 'area-column-head' },
      h('span', { class: 'swatch', 'aria-hidden': 'true' }),
      h('span', { class: 'area-name' }, title)),
    // One scroll for all that is under the area's name: its own tasks, then the usual tasks that differ.
    h('div', { class: 'area-column-body', dataset: { scrollId: `cards-${subject.kind}-${subject.id}-${key}` } },
      entries.length ? h('div', { class: 'task-cards' }, entries.map(({ task, index }, at) => taskCard(subject, task, index,
        { up: entries[at - 1]?.index ?? null, down: entries[at + 1]?.index ?? null }))) : null,
      dim ? null : changes(h('button', { class: 'btn ghost add-task', type: 'button', dataset: { focusId: `add-task-${area.id}` },
        onclick: () => openSubjectTask(subject, null, area.id) }, icon('plus'), 'Add a task')),
      // The usual tasks of this area that need another number: titled only when there is one,
      // so a quiet column stays quiet ("+ A usual task…" alone).
      needs.length ? [
        h('div', { class: 'column-divider' }, subject.needsTitle),
        h('div', { class: 'need-cards' }, needs.map((row) => needCard(subject, row))),
      ] : null,
      dim || !choices.length ? null : addNeedButton(subject, area, choices)),
  );
}

/** "A usual task needs more or fewer…" while the subject has nothing: every usual task it could give a number, area by area. */
function chooseAnyNeed(anchor, subject) {
  const all = subject.needChoices.flatMap((group) => group.tasks.map((t) => ({ ...t, area: group.area })));
  openMenu(anchor, all.map((t) => ({ value: t.task_id, label: `${t.area} › ${t.name} · usually ${t.usually}` })),
    (taskId) => openNeed(subject, all.find((t) => t.task_id === taskId)));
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
  // The usual tasks it gives a number of their own, and those it could, by area: an area with
  // such a number has its column even without a task of the subject's own.
  const needs = subject.needs || [];
  const choices = subject.needChoices || [];
  const needsIn = (areaId) => needs.filter((row) => row.area_id === areaId);
  const choicesIn = (areaId) => choices.find((group) => group.area_id === areaId)?.tasks || [];
  const shown = live.filter((a) => byArea.has(a.id) || opened.ids.includes(a.id) || needsIn(a.id).length);
  const archived = subject.areas.filter((a) => a.archived && byArea.has(a.id));
  const others = live.filter((a) => !shown.includes(a));
  const anotherArea = (e) => openMenu(e.currentTarget, others.map((a) => ({ value: a.id, label: a.name })), (areaId) => {
    opened.ids.push(areaId);
    setSession({});  // drawn again with that column: "+ Add a task" and "+ A usual task…" are in it
    // Once drawn (redraws wait for the end of the turn), the keyboard goes to the new column.
    setTimeout(() => document.querySelector(`[data-focus-id="add-task-${CSS.escape(areaId)}"]`)?.focus(), 0);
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
    subject.tasks.length || needs.length ? null : h('div', { class: 'empty-start' },
      h('p', { class: 'muted' }, subject.emptyText),
      live.length
        ? h('div', { class: 'card-actions' }, changes(h('button', { class: 'btn primary', type: 'button', dataset: { focusId: 'add-first-task' },
          onclick: () => openSubjectTask(subject, null, live[0].id) }, icon('plus'), 'Add a task')), subject.emptyActions || null,
        choices.length ? changes(h('button', { class: 'btn small', type: 'button', 'aria-haspopup': 'menu', dataset: { focusId: 'add-first-need' },
          title: `A usual task that needs more people, fewer or nobody ${subject.duringText}`,
          onclick: (e) => chooseAnyNeed(e.currentTarget, subject) }, 'A usual task needs more or fewer…')) : null)
        : h('p', { class: 'muted' }, 'There is no area yet: add one in Usual tasks first.')),
    h('div', { class: 'area-columns', dataset: { scrollId: `board-${subject.kind}-${subject.id}` } },
      shown.map((area) => column(subject, area, byArea.get(area.id) || [], { needs: needsIn(area.id), choices: choicesIn(area.id) })),
      archived.map((area) => column(subject, area, byArea.get(area.id))),
      byArea.has(null) ? column(subject, null, byArea.get(null)) : null,
      others.length ? changes(h('button', { class: 'area-column add-column', type: 'button', dataset: { focusId: 'another-area' },
        'aria-haspopup': 'menu', onclick: anotherArea }, icon('plus'), 'Another area')) : null),
  ];
}
