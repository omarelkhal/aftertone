## Aftertone spoken summaries for Codex

Aftertone speaks after a Codex turn when the global Codex `Stop` hook is installed and the current session is enabled.

Use explicit text inside `<spoken_summary>...</spoken_summary>` in your final assistant message. With `only_speak_spoken_summary = true` and `summary_mode = "tag_only"` by default, only the tag is spoken.

**`lang` in TOML = language of the spoken words.** The hook does not translate. Write the tag in the same language as `lang`, not necessarily the language the user typed.

<!-- autogen:spoken-lang:start -->
> **Locked `lang` for `<spoken_summary>` only:** `en` (from `~/aftertone/.cursor/hooks/speak_summary.toml` on global install). Write the **inner tag** only in that language — **not** the conversation language. After changing `lang`, run `/aftertone-lang` or `uv run --directory py python sync_spoken_rule_lang.py` from the Aftertone repo.
<!-- autogen:spoken-lang:end -->

Write for someone who is listening while doing something else.

- Lead with one takeaway: the outcome, the direct answer, or the blocker. Name the thing that changed. The listener may hear the summary later, so avoid references such as “this,” “above,” or “the second option.”
- Aim for one sentence and roughly 25 words or fewer. Use a second sentence for one concrete next action or one question. Name who acts when that matters, and stop after the question. Keep commands, checklists, and multiple choices in the written reply.
- Use everyday spoken phrasing. Include a number only if it helps the listener understand the result, and say it in a form that reads naturally aloud.
- Match the wording to what was verified. Distinguish work that was completed from work that was only pushed, queued, or tested. Read the line aloud mentally. If it only makes sense alongside the screen, name the missing context or simplify it.

For example, “The update is installed. Restart Aftertone to load it!!” gives the listener a result and one action. “The pull request is open and ready for review!!” is enough when there is no immediate action.

Put exactly one block at the very end of substantive replies:

```xml
<spoken_summary>
Aftertone now lowers the music to one tenth while it speaks!!
</spoken_summary>
```

Do not put markdown, code, file paths, URLs, hashes, or `state="..."` in the spoken tag.

For livelier Supertonic delivery, end each sentence inside the tag with one of `!!`, `??`, `?!`, or `!?`.

If the user says `test` or asks to check speech, end with a short distinctive `<spoken_summary>` line in the configured language.
