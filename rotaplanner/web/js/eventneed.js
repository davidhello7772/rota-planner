// A usual task during an event, or during every event of a type: how many people
// it needs a day there ("During Winter festival, Lunch cook needs 4 people a day"),
// or "Not needed during it"; "Back to usual" takes the number away. A small window,
// opened from the board of Tasks & Areas (pages/tasks-event.js): a card under
// "Usual tasks, different during …", or a task of "+ A usual task…".
//
// Every word about the data (the usual number, where a number comes from, what
// saving did) is the program's; the window only asks and sends.
import { formError, numberInput, openDialog, toggle } from './components.js';
import { h } from './dom.js';
import { hint } from './help.js';
import { errorText } from './setup.js';

/**
 * The window of one usual task of `subject` (an event or an event type as the board
 * shows it: `duringText`, `duringLead`, `needNote`, `forType`, `saveNeed`, see the top of
 * pages/tasks-event.js). `task`: a row of `subject.needs` (the subject already says a
 * number: `people`) or a task of `subject.needChoices` (no `people` yet); both have
 * `task_id`, `name` and `usually`.
 */
export function openNeed(subject, task) {
  const had = typeof task.people === 'number';
  const number = numberInput(had && task.people > 0 ? task.people : '', { min: 0, max: 30, step: 1, autofocus: true });
  const none = toggle('Not needed during it', had && task.people === 0, () => follow());
  const also = subject.forType ? toggle(`Also for every new ${subject.forType.name}`, false) : null;
  // "Not needed" greys the number: it is sent as 0.
  const follow = () => { number.disabled = none.input.checked; };
  follow();

  const body = () => dialog.panel.querySelector('.modal-body');
  const send = async (people) => {
    try {
      await subject.saveNeed({ task_id: task.task_id, people, forType: Boolean(also?.input.checked) });
      dialog.close();
    } catch (error) {
      formError(body(), errorText(error));
    }
  };
  const save = () => {
    if (none.input.checked) return send(0);
    const typed = number.value.trim();  // what is not a whole number from 0 to 30 is refused by the program, in words
    if (typed === '') {
      formError(body(), 'Type a number of people, or tick “Not needed during it”.');
      number.focus();
      return null;
    }
    return send(typed);
  };
  number.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      save();
    }
  });

  const dialog = openDialog({ changes: true,
    title: `${task.name} ${subject.duringText}`,
    body: [
      h('label', { class: 'need-line' }, `${subject.duringLead}, ${task.name} needs `, number, ' people a day.'),
      none,
      h('p', { class: 'field-hint' }, `Usually: ${task.usually}.`),
      subject.needNote ? h('p', { class: 'field-hint' }, subject.needNote) : null,
      also ? h('div', { class: 'field' }, h('div', { class: 'toggle-line' }, also, hint('alsoNumberForType')),
        h('span', { class: 'field-hint' }, 'Events already planned keep theirs.')) : null,
    ],
    actions: [
      had ? h('button', { class: 'btn ghost', type: 'button', title: `Usually: ${task.usually}`,
        onclick: () => send(null) }, 'Back to usual') : null,
      h('span', { class: 'spacer' }),
      h('button', { class: 'btn', type: 'button', onclick: () => dialog.close() }, 'Cancel'),
      h('button', { class: 'btn primary', type: 'button', onclick: save }, 'Save'),
    ],
  });
  if (!number.disabled) number.select();
}
