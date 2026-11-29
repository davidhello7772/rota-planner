// Tasks & Areas: one board. Two sides (the month at the top of the window, or the
// typical month with the event types), a "Show" row choosing what the board holds
// (the usual tasks, or an event type), then the board itself: tasks-usual.js for
// the usual tasks, tasks-event.js for an event type (and later an event).
import { changes } from '../components.js';
import { h, replaceKeepingFocus } from '../dom.js';
import { icon } from '../icons.js';
import { failed } from '../setup.js';
import { api, monthPath } from '../api.js';
import { setMonth, setSession, state } from '../state.js';
import { changed, needPen } from '../actions.js';
import { openSkills } from '../skills.js';
import { editType, typeSubject } from './eventtypes.js';
import { eventBoard, forgetOpenedAreas } from './tasks-event.js';
import { usualBoard, usualTools } from './tasks-usual.js';

export const TYPICAL = 'typical';

/** The configuration on screen: a month's own areas and tasks, or the typical month's. */
export const configOf = () => state.session.config;

// ---- Loading the configuration the board needs ---------------------------------

let loading = null;  // scope being fetched, so a render does not ask twice
let stuck = null;    // the typical month could not be loaded: not asked again on every render

/** The scope the board wants now: the month at the top, or the typical month. */
function wantedScope() {
  return state.session.tasksLens.side === 'typical' || !state.month ? TYPICAL : state.month.id;
}

/**
 * Load the areas and tasks of `scope`, once. An answer that comes after the month
 * at the top changed again is dropped. A month that cannot be loaded is said, and
 * the board goes to the typical side (asked again only when chosen again).
 */
async function ensureConfig(scope) {
  if (loading === scope) return;
  loading = scope;
  try {
    const config = await api.get(`/api/config?scope=${encodeURIComponent(scope)}`);
    if (scope === wantedScope()) setSession({ config });
  } catch (error) {
    if (scope !== wantedScope()) return;
    failed(error);
    if (scope === TYPICAL) {
      stuck = TYPICAL;
      setSession({});  // drawn again: says it could not be loaded
    } else {
      setSession({ tasksLens: { side: 'typical', eventId: null, typeId: null } });
    }
  } finally {
    if (loading === scope) loading = null;
  }
}

/**
 * Save a change to the configuration on screen. A month's can be undone: `message`
 * (words, or words made from the answer) then comes with Undo; null: nothing said.
 */
export async function saveConfig(path, body, message = null) {
  const scope = state.session.config.scope;
  needPen();  // another computer edits: say so, send nothing
  const config = await api.post(`/api/${path}`, { ...body, scope });
  if (scope === wantedScope()) setSession({ config });
  if (state.month && state.month.id === scope) setMonth(await api.get(monthPath(scope)));
  changed(config.history, scope, typeof message === 'function' ? message(config) : message);
  return config;
}

// ---- The screen -----------------------------------------------------------

/** Show something else on the board (the side, an event type…): never a change to the data. */
const choose = (lens) => setSession({ tasksLens: { side: 'month', eventId: null, typeId: null, ...lens } });

/** "Usual tasks · 42", "Retreat · 3": one button of the Show row; a long name is cut, and shown whole on hover. */
function showButton({ kind, id, name, count, pressed, onclick }) {
  return h('button', { class: 'btn small show-choice', type: 'button', 'aria-pressed': String(pressed), title: name,
    dataset: { focusId: `show-${kind}-${id}` }, onclick },
  h('span', { class: 'show-name' }, name), h('span', { class: 'count' }, `· ${count}`));
}

export function mountTasks(container) {
  const root = h('div', { class: 'page setup-page tasks-page' });
  container.replaceChildren(root);
  stuck = null;
  forgetOpenedAreas();

  function render() {
    const setup = state.session.setup;
    const lens = state.session.tasksLens;
    const month = state.month;
    const side = lens.side === 'typical' || !month ? 'typical' : 'month';
    const wanted = side === 'typical' ? TYPICAL : month.id;
    const config = state.session.config?.scope === wanted ? state.session.config : null;
    if (!config && stuck !== wanted) ensureConfig(wanted);  // drawn again once it is there
    // What the board shows: an event type (typical side), else the usual tasks.
    const type = setup && config && side === 'typical' && lens.typeId ? setup.event_types.find((t) => t.id === lens.typeId) : null;

    const head = h('header', { class: 'page-head' },
      h('div', {}, h('h1', {}, 'Tasks & Areas'),
        h('p', { class: 'muted' }, type
          ? 'What needs doing, when, by whom and how many. Click a card to change it; the arrows set the order new events get.'
          : 'What needs doing, when, by whom and how many. Drag cards to reorder them or move them to another area; the arrows move an area.')),
      h('div', { class: 'page-actions' },
        h('button', { class: 'btn', type: 'button', onclick: openSkills }, icon('check'), 'Skills')));

    const scope = h('div', { class: 'scope-row' },
      h('div', { class: 'segmented', role: 'group', 'aria-label': 'Which tasks' },
        h('button', { type: 'button', 'aria-pressed': String(side === 'month'), disabled: !month, dataset: { focusId: 'side-month' },
          onclick: () => choose({ side: 'month' }) }, month ? month.title : 'No month yet'),
        h('button', { type: 'button', 'aria-pressed': String(side === 'typical'), dataset: { focusId: 'side-typical' },
          onclick: () => choose({ side: 'typical' }) }, 'Typical month & event types')),
      h('p', { class: 'muted scope-note' }, side === 'month'
        ? `Changes apply to ${month.title} only, and can be undone with the arrows at the top.`
        : 'What new months and new events start with. The regular week uses these tasks.'));

    if (!setup || !config) {
      replaceKeepingFocus(root, head, scope,
        h('p', { class: 'muted' }, stuck === wanted ? 'The tasks could not be loaded.' : 'Loading…'));
      return;
    }

    const usualCount = config.tasks.filter((t) => !t.archived).length;
    const show = h('div', { class: 'show-row' },
      h('div', { class: 'show-choices', role: 'group', 'aria-label': 'Show' },
        h('span', { class: 'field-label' }, 'Show:'),
        showButton({ kind: 'usual', id: side, name: 'Usual tasks', count: usualCount, pressed: !type,
          onclick: () => choose({ side }) }),
        side === 'typical' ? setup.event_types.map((t) => showButton({ kind: 'type', id: t.id, name: t.name, count: t.tasks.length,
          pressed: type?.id === t.id, onclick: () => choose({ side, typeId: t.id }) })) : null,
        side === 'typical' ? changes(h('button', { class: 'btn small ghost', type: 'button', dataset: { focusId: 'new-type' },
          onclick: () => editType(null, { onAdded: (added) => choose({ side: 'typical', typeId: added.id }) }) },
        icon('plus'), 'New event type')) : null,
        // Until the month's events have their own boards, their tasks are changed with each event, in Set up.
        side === 'month' && config.event_tasks ? h('a', { class: 'muted small-link', href: '#/setup', title: 'Tasks of an event are edited with their event, in Set up' },
          `+ ${config.event_tasks} task${config.event_tasks > 1 ? 's' : ''} of events`) : null),
      type ? null : usualTools(config));

    // On the typical side, a column whose area has tasks of event types names them (each a way to that type).
    const extras = side === 'typical' ? typeLines(setup.event_types) : null;
    replaceKeepingFocus(root, head, scope, show,
      type ? eventBoard(typeSubject(type, config.areas))
        : usualBoard(config, setup, { lensKey: side, extras }));
  }

  return { render };
}

/** For each area: the event types with tasks there, as lines of the usual board ({label, count, lens}). */
function typeLines(types) {
  const byArea = new Map();
  for (const type of types) {
    const counts = new Map();
    for (const task of type.tasks) counts.set(task.area_id, (counts.get(task.area_id) || 0) + 1);
    for (const [areaId, count] of counts) {
      if (!byArea.has(areaId)) byArea.set(areaId, []);
      byArea.get(areaId).push({ label: type.name, count, lens: { side: 'typical', typeId: type.id } });
    }
  }
  return { title: 'For event types:', byArea };
}
