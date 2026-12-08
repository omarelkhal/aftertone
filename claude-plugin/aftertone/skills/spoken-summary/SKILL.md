---
description: >-
  End substantive Claude Code replies with a short <spoken_summary> line for
  Aftertone local TTS. Use on every implementation, debug, or multi-sentence answer
  when the Aftertone plugin is enabled.
---

# Spoken summary (Aftertone)

The **Aftertone** plugin runs a **Stop** hook after each turn and speaks only the text inside `<spoken_summary>...</spoken_summary>` when `only_speak_spoken_summary` is true (default).

## Language

Read `lang` in the install’s `.cursor/hooks/speak_summary.toml` (default install: `~/aftertone/.cursor/hooks/speak_summary.toml`). Write **only** the inner tag text in that language. The hook does not translate.

## What to put in the tag

Write for someone who is listening while doing something else.

- Lead with one takeaway: the outcome, the direct answer, or the blocker. Name the thing that changed. The listener may hear the summary later, so avoid references such as “this,” “above,” or “the second option.”
- Aim for one sentence and roughly 25 words or fewer. Use a second sentence for one concrete next action or one question. Name who acts when that matters, and stop after the question. Keep commands, checklists, and multiple choices in the written reply.
- Use everyday spoken phrasing. Include a number only if it helps the listener understand the result, and say it in a form that reads naturally aloud.
- Match the wording to what was verified. Distinguish work that was completed from work that was only pushed, queued, or tested. Read the line aloud mentally. If it only makes sense alongside the screen, name the missing context or simplify it.

For example, “The update is installed. Restart Aftertone to load it!!” gives the listener a result and one action. “The pull request is open and ready for review!!” is enough when there is no immediate action.

- Use plain text in the tag. Keep Markdown, code, file paths, and URLs in the written reply.

Put the block at the **very end** of the message:

```
<spoken_summary>
Your line here.
</spoken_summary>
```

Do not use `state="..."` on the opening tag or Supertonic inline tags like `<sigh>` in the body.

## Lively delivery

End **each sentence** in the tag with `!!`, `??`, `?!`, or `!?` (vary them). Default to a lively pair for vibe-coding briefings.

## When to skip

Skip the tag for trivial replies (single word, pure ack, emoji-only). Silence is fine.

## Test requests

If the user says **test** or asks to check speech, end with a short distinctive `<spoken_summary>` in the configured language, for example: “Aftertone check: if you hear this, the hook and daemon are working!!”
