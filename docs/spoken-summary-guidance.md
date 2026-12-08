# Spoken summary guidance

Use this prompt with any coding agent connected to Aftertone. Add it to the agent’s project or user instructions. Playback requires an adapter that passes the final reply to Aftertone.

Write for someone who is listening while doing something else.

- Lead with one takeaway: the outcome, the direct answer, or the blocker. Name the thing that changed. The listener may hear the summary later, so avoid references such as “this,” “above,” or “the second option.”
- Aim for one sentence and roughly 25 words or fewer. Use a second sentence for one concrete next action or one question. Name who acts when that matters, and stop after the question. Keep commands, checklists, and multiple choices in the written reply.
- Use everyday spoken phrasing. Include a number only if it helps the listener understand the result, and say it in a form that reads naturally aloud.
- Match the wording to what was verified. Distinguish work that was completed from work that was only pushed, queued, or tested. Read the line aloud mentally. If it only makes sense alongside the screen, name the missing context or simplify it.

For example, “The update is installed. Restart Aftertone to load it!!” gives the listener a result and one action. “The pull request is open and ready for review!!” is enough when there is no immediate action.

At the end of each substantive reply, put exactly one spoken-summary block. Write its text in the language selected by Aftertone’s `lang` setting. Use plain text inside the block, and end each sentence with `!!`, `??`, `?!`, or `!?`. A brief acknowledgement can stay silent. If the user asks for an audio test, use a short, distinctive sentence.

```xml
<spoken_summary>
The update is installed!! Restart Aftertone to load it!!
</spoken_summary>
```
