// Skills: one window lists them all (from People and from Tasks & Areas);
// a new skill, renaming or deleting one; the "Skill needed" choice of a task form.
import { changes, chipChoice, field, formError, openDialog, select, textInput } from './components.js';
import { h, replaceKeepingFocus } from './dom.js';
import { icon } from './icons.js';
import { errorText, loadSetup, saveSetup } from './setup.js';
import { state, subscribe } from './state.js';

const NEW_SKILL = '__new__';

/** A skill as the program describes it (who holds it, the tasks that need it), by id. */
export const skillInfo = (setup, id) => (setup.skills || []).find((s) => s.id === id);

// ---- Every skill, in one window ----------------------------------------------

/**
 * The list of every skill: how many people on the rota hold it and the tasks
 * that need it. A line opens renaming or deleting; "+ New skill" ends the list.
 * It can be looked at while another computer edits (the windows it opens say so).
 */
export function openSkills() {
  const list = h('div', {});
  let shown = null;
  const draw = () => {
    const setup = state.session.setup;
    if (!setup || setup === shown) return;  // while the set-up loads again, the last list stays
    shown = setup;
    const skills = setup.skills || [];
    replaceKeepingFocus(list,
      skills.length ? null : h('p', { class: 'muted' },
        'A skill is something only some people can do, such as cooking or first aid: a task can need it, and then only the people who have it are proposed for that task.'),
      h('ul', { class: 'item-list' },
        skills.map((s) => h('li', {}, h('button', { class: 'item', type: 'button', dataset: { focusId: `skill-line-${s.id}` },
          onclick: () => editSkill(s) },
        h('strong', {}, s.name), h('span', { class: 'muted' }, s.people_text), h('span', { class: 'faint' }, s.tasks_text)))),
        h('li', {}, changes(h('button', { class: 'item item-add', type: 'button', dataset: { focusId: 'skill-new' },
          onclick: () => newSkill(() => {}) }, icon('plus'), 'New skill')))));
  };
  draw();
  const unsubscribe = subscribe(draw);
  const dialog = openDialog({
    title: 'Skills', subtitle: 'Click a skill to rename or delete it.',
    body: [list], onClose: unsubscribe,
    actions: [h('button', { class: 'btn', type: 'button', onclick: () => dialog.close() }, 'Close')],
  });
  loadSetup().catch(() => {});  // the tasks may have changed since the set-up was loaded: show what is true now
}

// ---- A new skill, with "who can do this?" --------------------------------------

export function newSkill(onCreated) {
  const setup = state.session.setup;
  const name = textInput('', { autofocus: true, placeholder: 'e.g. First aid' });
  const who = chipChoice(setup.people.filter((p) => p.active && !p.archived)
    .sort((a, b) => a.name.localeCompare(b.name)).map((p) => ({ value: p.id, label: p.name })), [], { label: 'Who can do this?' });
  const save = async () => {
    try {
      const result = await saveSetup('skills/save', { skill: { name: name.value }, people: who.getValue() }, { message: 'Skill added' });
      dialog.close();
      onCreated(result.catalog.skills.find((s) => s.name.toLowerCase() === name.value.trim().toLowerCase()));
    } catch (error) {
      formError(dialog.panel.querySelector('.modal-body'), errorText(error));
    }
  };
  const dialog = openDialog({ changes: true,
    title: 'New skill', wide: true,
    body: [field('Name', name), h('h3', { class: 'form-section' }, 'Who can do this?'), who],
    actions: [h('button', { class: 'btn', type: 'button', onclick: () => dialog.close() }, 'Cancel'),
      h('button', { class: 'btn primary', type: 'button', onclick: save }, 'Add skill')],
  });
}

// ---- One skill: renaming or deleting it ----------------------------------------

/**
 * `skill` as the program describes it (`setup.skills`). Deleting is offered only
 * when no task needs it; otherwise the program's reason is shown instead.
 */
export function editSkill(skill) {
  const name = textInput(skill.name, { autofocus: true });
  const fail = (error) => formError(dialog.panel.querySelector('.modal-body'), errorText(error));
  const save = async () => {
    try {
      await saveSetup('skills/save', { skill: { id: skill.id, name: name.value } }, { message: 'Skill saved' });
      dialog.close();
    } catch (error) { fail(error); }
  };
  let sure = false;
  const remove = skill.can_delete ? h('button', { class: 'btn ghost danger', type: 'button', onclick: async () => {
    if (!sure) {  // asked twice: it comes off everyone who has it
      sure = true;
      remove.textContent = 'Yes, delete this skill';
      return;
    }
    try {
      await saveSetup('skills/delete', { id: skill.id }, { message: `${skill.name} deleted` });
      dialog.close();
    } catch (error) { fail(error); }
  } }, 'Delete…') : null;
  const dialog = openDialog({ changes: true,
    title: skill.name, subtitle: skill.people_text,
    body: [field('Name', name),
      h('p', { class: 'field-hint' }, skill.can_delete
        ? 'No task needs this skill. Deleting it takes it off everyone who has it.'
        : `It cannot be deleted yet. ${skill.why_not}`)],
    actions: [remove, h('span', { class: 'spacer' }),
      h('button', { class: 'btn', type: 'button', onclick: () => dialog.close() }, 'Cancel'),
      h('button', { class: 'btn primary', type: 'button', onclick: save }, 'Save')],
  });
}

// ---- "Skill needed" in a task form -----------------------------------------------

/** The choice of the skill a task needs: Anyone, each skill, or "New skill…" (created on the spot). */
export function skillSelect(currentId) {
  const options = () => [{ value: '', label: 'Anyone' },
    ...state.session.setup.catalog.skills.map((s) => ({ value: s.id, label: s.name })),
    { value: NEW_SKILL, label: 'New skill…' }];
  const skill = select(options(), currentId || '');
  let chosen = skill.value;
  skill.addEventListener('change', () => {
    if (skill.value !== NEW_SKILL) {
      chosen = skill.value;
      return;
    }
    skill.value = chosen;
    newSkill((created) => {
      if (!created) return;
      skill.replaceChildren(...select(options(), created.id).children);
      skill.value = chosen = created.id;
    });
  });
  return skill;
}
