// Frage und entstehende Antwort, bevor sie gespeichert sind. Sie wachsen auch weiter, während ein anderer Chat zu
// sehen ist; `show()` hängt sie wieder an den Verlauf ihres Chats (oder an den des Chats daneben).

import { hideWelcomeScreen, processLabel, thoughtParagraph } from './chatRenderer.js?v=20261224v56';
import { rowText, stepRows, trackStep } from './myaiToolSteps.js?v=20261223v51';

const box = () => document.querySelector('#chat-history');

// ``running(event, count)``: the words for a step that still runs. Every line of the step list comes from the same
// evaluation as the saved answer (``stepRows``), so a step reads the same before and after the turn is saved.
export function createLiveTurn(message, {question: withQuestion = true, quote = null, running = null} = {}) {
  const turn = document.createElement('section');
  turn.className = 'myai-live-turn';
  const question = document.createElement('p');
  question.className = 'myai-live-question';
  question.textContent = message;
  const answer = document.createElement('div');
  answer.className = 'myai-live-answer';
  const activity = document.createElement('p');
  activity.className = 'myai-live-activity';
  activity.setAttribute('role', 'status');
  activity.textContent = 'MyAI antwortet …';
  // Thinking and steps are one closed section, headed like the saved answer.
  const process = document.createElement('details');
  process.className = 'myai-process';
  const processSummary = document.createElement('summary');
  const stepList = document.createElement('ul');
  let thought = null;
  const items = [];
  process.append(processSummary, stepList);
  process.hidden = true;
  const relabel = () => {
    processSummary.textContent = processLabel(!!thought, stepList.childElementCount);
    process.hidden = !thought && !stepList.childElementCount;
  };
  const draw = () => {
    const rows = stepRows(items, {running});
    stepList.replaceChildren(...rows.map(row => {
      const entry = document.createElement('li');
      entry.dataset.state = row.state;
      entry.textContent = rowText(row);
      return entry;
    }));
    relabel();
    return rows.at(-1);
  };
  const output = document.createElement('p');
  answer.append(activity, process, output);
  const quoted = document.createElement('blockquote');
  quoted.className = 'myai-message-quote';
  quoted.textContent = quote || '';
  // A new answer to a question that stays where it is shows only the answer.
  turn.append(...(withQuestion ? [...(quote ? [quoted] : []), question] : []), answer);
  const scroll = () => { const history = turn.parentElement; if (history) history.scrollTop = history.scrollHeight; };
  return {
    answerOnly: !withQuestion,
    show(history = box()) {
      history?.querySelector('.myai-live-turn')?.remove();
      if (history === box()) hideWelcomeScreen();
      history?.append(turn);
      scroll();
    },
    progress(text) { activity.textContent = text; },
    // A line of progress that is no tool step („Deep Research sucht …“).
    record(text) {
      activity.textContent = text;
      items.push({note: text});
      draw();
    },
    // A tool step starts; ``finish`` settles it with its result, ``drop`` removes one that was turned away.
    begin(event) {
      trackStep(items, 'start', event);
      const last = draw();
      if (last?.state === 'running') activity.textContent = last.text;
    },
    finish(event) { trackStep(items, 'result', event); draw(); },
    drop(tool) { trackStep(items, 'drop', {tool}); draw(); },
    delta(text) {
      const history = turn.parentElement;
      const nearBottom = history && history.scrollHeight - history.scrollTop - history.clientHeight < 80;
      output.append(text);
      if (nearBottom) scroll();
    },
    thinking(text) {
      if (!thought) {
        thought = thoughtParagraph('');
        processSummary.after(thought);
        relabel();
      }
      thought.append(text);
    },
    remove() { turn.remove(); },
  };
}
