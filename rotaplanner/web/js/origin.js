// Where a task of an event comes from, as a small mark after its name: a dot for
// a task of its event type, a ring when it was changed for this event, a diamond
// for a task of this event only. Used by the rota (Event view) and by an event's
// board in Tasks & Areas. The words (each task's `origin.text`, and the legend's)
// come from the program (month_setup.origin, month_setup.ORIGIN_LEGEND).
import { h } from './dom.js';

/** The mark of one task (`task.origin`: { kind, changed, text }); its words in its tooltip. */
export function originMark(task) {
  const origin = task.origin || {};
  const kind = origin.kind === 'type' ? ['origin-mark', 'from-type', origin.changed && 'changed'] : ['origin-mark', 'from-event'];
  return h('span', { class: kind, role: 'img', 'aria-label': origin.text || '', title: origin.text || '' });
}

/**
 * What the marks mean, only those `tasks` use (null when none does). `words`: the
 * legend as the program sends it ({ type, changed, event, usual }); `usual`: also
 * say that a task with no mark is a usual task (where usual tasks are shown too).
 */
export function originLegend(tasks, words, { usual = true } = {}) {
  if (!words) return null;
  const has = (test) => tasks.some((t) => test(t.origin || {}));
  const item = (cls, text) => h('span', {}, h('span', { class: cls, 'aria-hidden': 'true' }), text);
  const items = [
    has((o) => o.kind === 'type' && !o.changed) ? item('origin-mark from-type', words.type) : null,
    has((o) => o.kind === 'type' && o.changed) ? item('origin-mark from-type changed', words.changed) : null,
    has((o) => o.kind === 'event') ? item('origin-mark from-event', words.event) : null,
  ].filter(Boolean);
  if (!items.length) return null;
  return h('span', { class: 'origin-legend' }, items, usual ? h('span', {}, words.usual) : null);
}
