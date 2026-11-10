# TaskWeave 0.3.0rc3

The third release candidate for 0.3.0. It keeps a chat client's conversation together in the control center: replies name the thread to continue, threads can be grouped and split by hand, and, if you turn it on, each ChatGPT chat's threads appear under one heading. Everything from 0.3.0rc2 is included. This is a pre-release: a normal install or `taskweave update` does not pick it up.

## What's new

- **Follow-ups stay in one thread.** Every start, status and result reply now carries `follow_up`: one sentence naming the job's thread and the `thread_id` to pass on the next turn of the same conversation. In ChatGPT tests on development builds, follow-ups passed it and continued the same thread. Each job still starts a fresh Claude session, so a follow-up must carry the context it needs, or ask for `carry_context`.
- **Group and Split out.** In the control center's Jobs section, tick two or more threads and press **Group…**, or press **Split out** on a finished turn, to fix how jobs were grouped into conversations. A preview shows the result first, a thread never spans folders, and only finished jobs move. Old thread IDs keep working: a client that passes one continues the thread its jobs now belong to. An old ID that a split left pointing at two threads is refused with `thread_ambiguous`.
- **Group each ChatGPT chat's threads** (off by default; Settings, *Threads*). Each job from ChatGPT records a salted hash of the chat key ChatGPT sends with every call, and the Jobs list shows that chat's threads under one **Chat started** heading. A task sent without `thread_id` still starts a thread of its own, so separate tasks in one chat never share carried context, and a `thread_id` from another chat is refused with `thread_conversation_mismatch`. The chat key itself is never stored or logged.
- **Every setting is on the Settings page,** including the daily and monthly budgets, tool names, viewer URL, desktop notification and the request metadata probe. Saving a setting that needs a restart now says so.
- **Clearer messages.** The warning about a path the job cannot reach reads as a note ("The prompt mentions …") with what to do if the job needs it, and the server log records why a `start_task` call was refused: the error code and, for a follow-up, the thread ID, never the prompt.
- The thread list is grouped under folder headings, and every job records how it joined its thread (`thread_source`).

## Known limits of this candidate

- Grouping a chat's threads relies on ChatGPT keeping the same chat key. In tests it stayed the same within one chat and across a page reload, but it has not yet been checked over several days, after a connector refresh or from the ChatGPT mobile app. That is why the setting is off by default.
- The full release checklist with a real CLI and the file upload through ChatGPT are still to be run before the final 0.3.0.
- Windows on ARM still has no zip.

## Trying it

Download the zip for your computer from this release page and run the installer, or pass the tag to the installer you already have: `install.cmd -Tag v0.3.0rc3` on Windows, `sh install.sh --tag v0.3.0rc3` on macOS and Linux. `taskweave update --tag v0.3.0rc3` installs it over 0.2.1, 0.3.0rc1 or 0.3.0rc2. Your settings and jobs are kept. Afterwards:

1. Coming from 0.2.1 or 0.3.0rc1: on the control center's Connect page, write the launcher again, so it reads folder changes from your settings.
2. Restart the tunnel client.
3. In ChatGPT, refresh the TaskWeave connector, so it sees the new tool descriptions.
4. Optionally, turn on *Group each ChatGPT chat's threads* in Settings, *Threads*.

How threads work: [Get real work done](https://github.com/subhash7476/taskweave-releases/blob/v0.3.0rc3/docs/guides/08-get-real-work-done.md), step 6, [Threads](https://github.com/subhash7476/taskweave-releases/blob/v0.3.0rc3/docs/reference.md#threads) and [Grouping a chat's threads](https://github.com/subhash7476/taskweave-releases/blob/v0.3.0rc3/docs/reference.md#grouping-a-chats-threads). Full list of changes: [CHANGELOG.md](https://github.com/subhash7476/taskweave-releases/blob/v0.3.0rc3/CHANGELOG.md).
