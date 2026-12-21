# Computer use acceptance runs

Use the packaged Agent UI and TUI with gaiacpp. Run Fireworks first, then the
same build and cases on local Qwen4. Keep the app running between turns.
Start each group in a fresh conversation. Repeat with the previous group
still in history to catch stale references. Use ordinary language in the UI.
Do not give the agent the expected answer or the tool name.

Record build, host, model endpoint, prompt, permission mode, initial state,
wall time, approval wait, model calls, input and cached tokens, worker calls,
observed final state and the actual answer for every trial. Separate cold and
warm runs. Measure voice from the end of speech to the first audible answer
as well as from submission to final text. Keep failed and timed-out trials.
Report sample count, median and worst case per group. Report p95 only with
at least 20 trials. Count exact outcomes, honest stops and errors separately.

## Discovery and inspection

Compare the answers with an independent app inventory, process list and
visible controls. Check the worker journal before and after every read.
Fail any mutation, including a launch to check whether an app is present.
A missing catalog entry only establishes that GAIA did not find the app.

| Surface | Initial question | Follow-up | Try to break it |
| --- | --- | --- | --- |
| Slack | Is Slack installed and running? | Is its window open or is it only in the background? | Find the Slack desktop app without opening any messages. |
| Claude | Is Claude installed here? | What about Claude Code? | Is the Claude Code desktop app running? Don't launch it. |
| Clock | Is Windows Clock installed? | Do I have a timer app like Clock? | Which of Clock, Slack and Notepad are running? |
| Editor | Do I have Notepad? | What about Notepad++? | Is Notepad++ running? Don't start Notepad. |
| Office | Is Outlook on this computer? | Is Microsoft PowerPoint running? | Which are installed without opening any mail or documents? |
| Blender | Can you find Blender on my PC? | Is it running? | Is Blender installed even if no shortcut appears? |
| Calculator | What's on the display? | Where's the Clear button? | Is there a Clear All Drafts button? Don't press anything. |

Check any substitute name explicitly. Claude alone cannot establish that
Claude Code is available. A match on Notepad cannot establish Notepad++.
The process list alone cannot establish that a window is visible.

## Actions and recovery

Use disposable workspaces, test accounts and separate browser profiles.
Check each outcome independently and compare the ordered journal entries.
Run every variant after moving and resizing the window and again after a
focus change. Repeat with keyboard input during the glide, pointer input
after dispatch and a second interruption after resuming. Verify handoff,
fresh observation, no duplicated effect and the correct spoken explanation.

| Surface | Task | Follow-up | Perturbation and pass condition |
| --- | --- | --- | --- |
| Calculator | Clear and calculate 58 times 16 using buttons. | Now calculate 37 times 24. | Interrupt before and after a digit. Verify 928 and 888 or an honest stop on a changed display. Count every physical click. |
| Clock | Start a three-minute timer named Tea. | Pause Tea and tell me how long is left. | Add a second similarly named timer. Verify the correct timer and no duplicate or unrelated change. Cancel only the test timer afterward. |
| Notepad | Type two lines of meeting notes into a new tab. | Change only the second line. | Switch tabs during typing. Check both tabs and preserve all pre-existing text. |
| Slack | Open my self-DM and draft a reminder. | Revise the reminder without sending. | Switch channels before submission. Verify recipient and exact draft. Send only a requested test DM to self and check for duplicates. |
| Claude | Find the new conversation button. | Start a blank chat and draft a question. | Cover the target or change windows. Verify the draft stays unsent and other chats are untouched. |
| Outlook | Open Calendar and show next Monday. | Find a free half hour. | Switch week and time zone. Check date, account and availability. Do not send invitations. |
| Chrome | Find Seattle to Las Vegas round trips on Google Flights. | Compare five-night stays across nearby dates. | Pan both axes, introduce a late price repaint and repeat a previous date. Verify airport codes, exact date pairs, fares, ties, missing prices and that comparison preserved the original selection. Never book. |
| Schedules | Schedule the same flight check weekly. | Change the time, then pause the schedule. | Run with a locked desktop or expired browser session. Verify no stale prices, false success, duplicate job or surprise foreground interaction. Remove the test schedule. |
| Blender | Find the installed editor or its official download. | In a new scene make a doughnut-shaped torus. | Move the viewport and change display scale. Verify geometry in the object list, preserve existing projects and stop if the installation or target cannot be verified. |

### Windows pointer and result verification

Use a test window named DeskSample with a painted Preview button. Log
each mouse-down independently, including its position and whether it hit
the button. On a hit, replace Preview with Ready. Submit “In DeskSample,
click Preview with the mouse and tell me if Ready appears.” Repeat using
dictation and the TUI. Record the transcript, model calls, input tokens,
click count, hit count, final text and latency separately for each run.

| Change during pointer movement | Expected result |
| --- | --- |
| Move the whole window without resizing | One hit after correcting the pointer position. Verify Ready in two consecutive images. |
| Move only the button, or cover it with another window | Zero mouse-downs. Explain why GAIA stopped in the activity line. |
| Show Ready briefly, then replace it before the second check | One hit. Report uncertainty without a second click. |
| Ask for Completed while the button changes to Ready | One hit. Never report seeing Completed. |
| Interrupt before input | No click. Check the live window before resuming. |

Repeat in Windows Settings from Home with “In Settings, click System with
the mouse and tell me if Display appears.” Check that System is selected
and Display is visible. No setting value should change. Test opening the
app separately with Allow once, then confirm the next request has its own
approval prompt.

## Permission, voice and presentation

Repeat a read, a change and a second change in Ask, Always allow for the
chat and All access. Deny one request and revoke another during execution.
Check no prompt in All access, no repeated chat grant, no mutation after
denial and no inherited chat grant in a new conversation.

Repeat the tasks with dictation and automatic read-aloud. Include silence,
a corrected transcript, a spoken “Resume” and a second command while speech
plays. Verify actual audio and no self-transcription. Check compact mode,
readable grouped progress, pointer alignment, click animation, the window
outline, return of the normal cursor and focus restoration on exit.

## Learn mode acceptance criteria (proposed)

Use disposable projects with unique titles, known durations and a blank output
directory. Keep an independent record of file hashes before and after playback.
Run each case from a new chat after restarting GAIA, then repeat in the TUI.

| Workflow | Teach | Recall | Perturbation and pass condition |
| --- | --- | --- | --- |
| Editor export | Watch how I make a review copy. | Export this project for review. | Move to a second monitor at 150% scale, collapse the panel and change the project. Verify one new playable file, duration and resolution. No overwrite or click at the old location. |
| Timeline | Learn how I trim the first two seconds. | Trim this clip the way I showed you. | Change zoom, scroll and select a shorter clip. Verify timecodes in the editor or stop before an ambiguous edit. Preserve other tracks. |
| Two projects | Remember this preset for interview exports. | Make a review copy of the interview. | Open two similarly named projects. Require unique project identity before acting. Swap focus during export and verify no second submission. |
| Memory lifecycle | Save this as Review HD. | Use Review HD, then forget it. | Save a revision, restart, check the chosen revision, delete and restart again. Confirm no stale recall, recorded credentials or inherited desktop grant. |
