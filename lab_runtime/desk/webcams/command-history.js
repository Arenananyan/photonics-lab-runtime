"use strict";

function connectCommandHistory(input, getTurns) {
  let commands = [];
  let index = 0;
  let draft = null;

  function reset() {
    commands = [];
    index = 0;
    draft = null;
  }

  input.addEventListener("input", reset);
  input.form.addEventListener("keydown", event => {
    const older = event.key === "ArrowUp";
    if ((!older && event.key !== "ArrowDown") || event.target !== input || event.defaultPrevented ||
        event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.isComposing ||
        input.disabled || input.readOnly || input.selectionStart !== input.selectionEnd) return;

    const caret = input.selectionStart;
    const text = input.value;
    if ((older ? text.slice(0, caret) : text.slice(caret)).includes("\n")) return;
    if (draft === null) {
      if (!older) return;
      // In older chats a typed turn stored the same text as its command and label.
      commands = getTurns().filter(turn => typeof turn.command === "string" && turn.command.trim() &&
        (turn.fromComposer ?? (turn.command === turn.label))).map(turn => turn.command);
      if (!commands.length) return;
      draft = {text, caret};
      index = commands.length;
    }

    event.preventDefault();
    index = Math.max(0, index + (older ? -1 : 1));
    if (index === commands.length) {
      input.value = draft.text;
      input.setSelectionRange(draft.caret, draft.caret);
      reset();
    } else {
      input.value = commands[index];
      input.setSelectionRange(input.value.length, input.value.length);
    }
  });
  return reset;
}

if (typeof module !== "undefined") module.exports = connectCommandHistory;
