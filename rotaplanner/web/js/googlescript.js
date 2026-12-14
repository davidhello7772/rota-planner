// What is the same for each of Rota Planner's Google scripts (Google Drive as a
// meeting place, sending the schedules): the steps to do once at Google, with
// the script to copy, and the questions people ask on the way. The program
// makes the script and its key (appscript.py); this shows them.
import { explain } from './components.js';
import { h } from './dom.js';
import { icon } from './icons.js';
import { copyText } from './ui.js';

/** A line of text to copy (an address), with its Copy button. */
export function copyLine(text, label = 'Copy') {
  return h('div', { class: 'command' }, h('code', {}, text),
    h('button', { class: 'btn small ghost icon-only', type: 'button', 'aria-label': label, title: label,
      onclick: () => copyText(text) }, icon('copy')));
}

/**
 * The numbered steps at Google. `texts`: a promise of { script, manifest }, asked
 * of the program once; the two Copy buttons wake up when it arrives (nothing is
 * drawn again, so what is being typed stays). `account`: whose Google account;
 * `last`: what to do with the address.
 */
export function scriptSteps({ account, last, texts, onError }) {
  let got = null;
  const copy = (label, pick) => h('button', { class: 'btn small', type: 'button', disabled: true,
    onclick: () => copyText(pick(got), 'Copied: paste it at Google') }, icon('copy'), label);
  const buttons = [copy('Copy the script', (t) => t.script), copy('Copy the settings', (t) => t.manifest)];
  texts.then((answer) => { got = answer; buttons.forEach((button) => { button.disabled = false; }); }).catch(onError);
  return h('ol', { class: 'steps-list setup-steps' },
    h('li', {}, `${account}, open this page and choose “New project”:`, copyLine('script.google.com', 'Copy the address')),
    h('li', {}, 'Select all that is in the editor, delete it, and paste the script. ', buttons[0]),
    h('li', {}, 'Click the cogwheel on the left (Project Settings) and tick “Show "appsscript.json" manifest file in editor”. Back in the Editor, open ',
      h('span', { class: 'path' }, 'appsscript.json'), ' and replace all of it with the settings. ', buttons[1]),
    h('li', {}, 'Save (Ctrl S). In the list of functions next to “Run”, choose ', h('span', { class: 'path' }, 'authorise'),
      ' and click Run. Google asks you to allow the script: choose your account, then “Advanced” › “Go to … (unsafe)”, ',
      h('strong', {}, 'tick every line'), ', and allow.'),
    h('li', {}, 'Click Deploy › New deployment, then the cogwheel › Web app. “Execute as”: Me. “Who has access”: Anyone. Click Deploy, and copy the “Web app” address.'),
    h('li', {}, last));
}

/** `allowed`: what the coordinator allows this script to do, in Google's own words. */
export function notVerified(allowed) {
  return explain('Why does Google say the app is not verified?',
    'Google says this of any script someone makes for themselves: only programs published for everyone are checked by Google. This one is yours, and you can read it before pasting.',
    `What you allow: ${allowed}`);
}

export function whyAnyone() {
  return explain('Why “Who has access: Anyone”?',
    'It only means Google does not ask who is calling: Rota Planner cannot sign in to Google. The script itself refuses whatever is not signed with your key.',
    'If “Anyone” is not offered, the organisation of this Google account does not allow it: use a personal Google account for the script.');
}
