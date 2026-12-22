// Tasks & Areas › Usual tasks: areas in columns, tasks as cards (dragged to reorder
// or to move to another area), one form per task; "+ Add an area" ends the board.
import { changes, field, formError, openDialog, segmented, select, textInput } from '../components.js';
import { copyTasksButton } from '../copytasks.js';
import { h } from '../dom.js';
import { icon } from '../icons.js';
import { errorText, failed, headcountSummary, partsText, PRIORITY_LABELS, skillName, timeText } from '../setup.js';
import { readOnly, setSession, state } from '../state.js';
import { openBoard } from '../ui.js';
import { editUsualTask } from '../taskform.js';
import { configOf, saveConfig, TYPICAL } from './tasks.js';

// ---- One task (its form: taskform.js) --------------------------------------

function editTask(task, areaId = null) {
  const config = configOf();
  editUsualTask({ task, areaId, areas: config.areas, subtitle: `For ${config.title}`, save: saveConfig,
    copyFrom: { scope: config.scope, from: 'usual' } });
}

// ---- One area -------------------------------------------------------------

function editArea(area) {
  const setup = state.session.setup;
  const a = area || { name: '', manager: '', color: setup.colours[configOf().areas.length % setup.colours.length] };
  const name = textInput(a.name, { autofocus: true });
  const manager = textInput(a.manager);
  const colour = segmented(setup.colours.map((c) => ({ value: c, label: h('span', { class: ['swatch', `area-${c}`], title: c }) })), a.color, { label: 'Colour' });
  colour.classList.add('swatches');
  const send = async (extra = {}) => {
    try {
      await saveConfig('areas/save', { area: { id: a.id, name: name.value, manager: manager.value, color: colour.getValue(),
        archived: a.archived || false, ...extra } }, 'Area saved');
      dialog.close();
    } catch (error) {
      formError(dialog.panel.querySelector('.modal-body'), errorText(error));
    }
  };
  const dialog = openDialog({ changes: true,
    title: area ? area.name : 'New area', subtitle: `For ${configOf().title}`,
    body: [field('Name', name), field('Manager', manager), h('div', { class: 'field' }, h('span', { class: 'field-label' }, 'Colour'), colour)],
    actions: [
      area ? h('button', { class: 'btn ghost', type: 'button', onclick: () => send({ archived: !a.archived }) }, a.archived ? 'Restore' : 'Archive') : null,
      h('span', { class: 'spacer' }),
      h('button', { class: 'btn', type: 'button', onclick: () => dialog.close() }, 'Cancel'),
      h('button', { class: 'btn primary', type: 'button', onclick: () => send() }, area ? 'Save' : 'Add area'),
    ],
  });
}

/** Move an area one place among those shown (`step` -1: earlier, 1: later). */
async function moveArea(area, step, shown) {
  const other = shown[shown.findIndex((a) => a.id === area.id) + step];
  if (!other) return;
  const ids = configOf().areas.map((a) => a.id);  // every area, the archived ones too
  const to = ids.indexOf(other.id);
  ids.splice(ids.indexOf(area.id), 1);
  ids.splice(to, 0, area.id);
  try {
    await saveConfig('areas/order', { ids });
  } catch (error) {
    failed(error);
  }
}

// ---- Drag and drop: reorder tasks, or move them to another area -----------

let dragged = null;

async function dropTask(targetArea, beforeTaskId) {
  const task = configOf().tasks.find((t) => t.id === dragged);
  dragged = null;
  if (!task || task.id === beforeTaskId) return;
  try {
    if (task.area_id !== targetArea) await saveConfig('tasks/save', { task: { ...task, area_id: targetArea } });
    const ids = configOf().tasks.map((t) => t.id).filter((id) => id !== task.id);
    const at = beforeTaskId ? ids.indexOf(beforeTaskId) : ids.length;
    ids.splice(at < 0 ? ids.length : at, 0, task.id);
    await saveConfig('tasks/order', { ids });
  } catch (error) {
    failed(error);
  }
}

function taskCard(task, setup) {
  const card = h('button', {
    // Dragged to reorder, unless another computer edits (a click still shows its details).
    type: 'button', class: ['task-card', task.archived && 'archived'], draggable: readOnly() ? 'false' : 'true',
    dataset: { task: task.id, focusId: `task-${task.id}` },
    onclick: () => editTask(task),
    ondragstart: (e) => { dragged = task.id; e.dataTransfer.effectAllowed = 'move'; card.classList.add('dragging'); },
    ondragend: () => { dragged = null; card.classList.remove('dragging'); },
    ondragover: (e) => { if (dragged) { e.preventDefault(); card.classList.add('drop-before'); } },
    ondragleave: () => card.classList.remove('drop-before'),
    ondrop: (e) => { e.preventDefault(); e.stopPropagation(); card.classList.remove('drop-before'); dropTask(task.area_id, task.id); },
  },
  h('span', { class: 'task-card-name' }, task.name,
    task.priority !== 'normal' ? h('span', { class: ['prio-tag', task.priority] }, PRIORITY_LABELS[task.priority]) : null),
  h('span', { class: 'task-card-line' }, [timeText(task), task.hours ? `${task.hours} h` : 'not counted', task.periods.includes('anytime') ? null : partsText(task)].filter(Boolean).join(' · ')),
  h('span', { class: 'task-card-line' }, `${skillName(setup, task.skill_id)} · ${headcountSummary(task)}`));
  return card;
}

// ---- Reusing configurations ---------------------------------------------

function useConfiguration() {
  const config = configOf();
  const sources = [
    ...config.scopes.filter((s) => s.id !== config.scope && s.id !== TYPICAL).map((s) => ({ value: `month:${s.id}`, label: s.title })),
    ...config.templates.map((t) => ({ value: `template:${t.id}`, label: `Template: ${t.name}` })),
    { value: TYPICAL, label: 'Typical month' },
  ];
  const source = select(sources, sources[0]?.value, { autofocus: true });
  const go = async () => {
    try {
      const chosen = sources.find((s) => s.value === source.value).label;
      await saveConfig('config/use', { source: source.value }, (result) => `${config.title} now uses the configuration of ${chosen}`
        + (result.removed ? ` · ${result.removed} placement(s) on removed tasks taken off` : ''));
      dialog.close();
    } catch (error) {
      formError(dialog.panel.querySelector('.modal-body'), errorText(error));
    }
  };
  const dialog = openDialog({ changes: true,
    title: `Configuration of ${config.title}`,
    subtitle: 'Take the areas and tasks of another month, a template or the typical month.',
    body: [field('Use the configuration of', source),
      h('p', { class: 'warn-text' }, `This replaces the areas and tasks of ${config.title}. People already placed on tasks that also exist there stay; placements on other tasks are taken off. You can undo it.`)],
    actions: [h('button', { class: 'btn', type: 'button', onclick: () => dialog.close() }, 'Cancel'),
      h('button', { class: 'btn primary', type: 'button', onclick: go }, 'Use it')],
  });
}

function saveAsTemplate() {
  const config = configOf();
  const name = textInput('', { autofocus: true, placeholder: 'e.g. Festival month, Quiet summer…' });
  const remove = async (id) => {
    try {
      await saveConfig('templates/delete', { id }, 'Template deleted');
      dialog.close();
      saveAsTemplate();
    } catch (error) {
      failed(error);
    }
  };
  const save = async () => {
    try {
      await saveConfig('templates/save', { name: name.value }, 'Template saved');
      dialog.close();
    } catch (error) {
      formError(dialog.panel.querySelector('.modal-body'), errorText(error));
    }
  };
  const dialog = openDialog({ changes: true,
    title: 'Save as a task template', subtitle: `Keeps the areas and tasks of ${config.title}, to give them to a month later.`,
    body: [field('Template name', name),
      config.templates.length ? h('div', {}, h('h3', { class: 'form-section' }, 'Templates already saved'),
        h('ul', { class: 'config-template-list' }, config.templates.map((t) => h('li', {},
          h('span', {}, t.name, h('span', { class: 'faint' }, ` · ${t.tasks} tasks · ${t.created}`)),
          h('button', { class: 'btn ghost small danger', type: 'button', onclick: () => remove(t.id) }, 'Delete'))))) : null],
    actions: [h('button', { class: 'btn', type: 'button', onclick: () => dialog.close() }, 'Cancel'),
      h('button', { class: 'btn primary', type: 'button', onclick: save }, 'Save template')],
  });
}

// ---- The board ------------------------------------------------------------

/** The tools of the usual tasks, at the right of the Show row ("Copy or move tasks…" as on an event's board). */
export function usualTools(config) {
  const showArchived = state.session.showArchived;
  return h('div', { class: 'board-tools' },
    config.tasks.some((t) => !t.archived) ? copyTasksButton({ scope: config.scope, from: 'usual' }, 'copy-tasks-usual') : null,
    config.scope === TYPICAL ? null
      : changes(h('button', { class: 'btn small', type: 'button', onclick: useConfiguration }, icon('repeat'), 'Use the configuration of…')),
    changes(h('button', { class: 'btn small', type: 'button', onclick: saveAsTemplate }, 'Save as a task template…')),
    h('button', { class: 'btn small', 'aria-pressed': String(showArchived), type: 'button',
      onclick: () => setSession({ showArchived: !showArchived }) }, 'Show archived'));
}

/**
 * "For event types: Retreat 1 · Festival 2": what else needs this area, each name
 * a way to its board. `items`: [{ label, count, lens }] (lens: as openBoard takes it).
 */
function areaEvents(areaId, title, items) {
  return h('p', { class: 'area-events' }, h('span', {}, title),
    items.map((item, index) => [index ? h('span', { 'aria-hidden': 'true' }, '·') : null,
      h('button', { class: 'link', type: 'button', dataset: { focusId: `area-events-${areaId}-${item.lens.typeId || item.lens.eventId}` },
        onclick: () => openBoard(item.lens) }, `${item.label} ${item.count}`)]));
}

/**
 * The usual tasks of `config`, one column per area, "+ Add an area" last.
 * `lensKey` keeps each side's scroll apart; `extras`: { title, byArea: Map(area id → items) } or null.
 */
export function usualBoard(config, setup, { lensKey, extras = null }) {
  const showArchived = state.session.showArchived;
  const areas = config.areas.filter((a) => showArchived || !a.archived);
  const columns = areas.map((area, index) => {
    const tasks = config.tasks.filter((t) => t.area_id === area.id && (showArchived || !t.archived));
    const others = extras?.byArea.get(area.id);
    return h('section', { class: ['area-column', `area-${area.color}`, area.archived && 'archived'],
      ondragover: (e) => { if (dragged) e.preventDefault(); },
      ondrop: (e) => { e.preventDefault(); dropTask(area.id, null); } },
    h('header', { class: 'area-column-head' },
      h('span', { class: 'swatch', 'aria-hidden': 'true' }),
      h('span', { class: 'area-name' }, area.name),
      h('span', { class: 'faint' }, area.manager),
      h('span', { class: 'area-tools' },
        changes(h('button', { class: 'btn ghost icon-only small', type: 'button', disabled: index === 0, dataset: { focusId: `area-earlier-${area.id}` },
          'aria-label': `Move ${area.name} earlier`, title: 'Move earlier (the order on the rota and the printouts)', onclick: () => moveArea(area, -1, areas) }, icon('left'))),
        changes(h('button', { class: 'btn ghost icon-only small', type: 'button', disabled: index === areas.length - 1, dataset: { focusId: `area-later-${area.id}` },
          'aria-label': `Move ${area.name} later`, title: 'Move later', onclick: () => moveArea(area, 1, areas) }, icon('right'))),
        h('button', { class: 'btn ghost icon-only small', type: 'button', 'aria-label': `Edit ${area.name}`, onclick: () => editArea(area) }, icon('sliders')))),
    h('div', { class: 'task-cards', dataset: { scrollId: `cards-${area.id}` } }, tasks.map((task) => taskCard(task, setup))),
    changes(h('button', { class: 'btn ghost add-task', type: 'button', dataset: { focusId: `add-task-${area.id}` },
      onclick: () => editTask(null, area.id) }, icon('plus'), 'Add a task')),
    others?.length ? areaEvents(area.id, extras.title, others) : null);
  });
  return [
    areas.length ? null : h('p', { class: 'muted' }, 'No area yet. Start with an area (Kitchen, Reception…), then add its tasks.'),
    h('div', { class: 'area-columns', dataset: { scrollId: `board-usual-${lensKey}` } }, columns,
      changes(h('button', { class: 'area-column add-column', type: 'button', dataset: { focusId: 'add-area' },
        onclick: () => editArea(null) }, icon('plus'), 'Add an area'))),
  ];
}
