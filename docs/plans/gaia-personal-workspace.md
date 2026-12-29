# A personal workspace in GAIA

**Desktop Agent UI · Design and acceptance plan**

This redesign builds on [the everyday interaction changes in #11594](https://github.com/amd/gaia/pull/11594). Those composer, navigation and browser changes [landed in main](https://github.com/amd/gaia/commit/d69682f8ee023f2c9b81a4f263dc8fcc4e6b2a07). The personal workspace has a [separate review in #12043](https://github.com/amd/gaia/pull/12043).

A person returning after three months should be able to recognize a piece of work, understand what happened, and take the next step without remembering the chat title. Keep the existing eyes, greeting, dot field, warm neutral surfaces and editable composer. Let the work change.

## The daily experience

1. **Arrive.** A new user can type immediately, take the short tour or choose a useful illustrated example. A returning user sees up to three suggestions. A real request for input takes priority over an idea. Show why each suggestion is there. Keep quiet when nothing needs attention.
2. **Pick up a thread.** Open the source conversation, including its unsent draft, or choose a document and start an editable question about it. Selecting an example never sends it. A new deal changes the ideas without touching what is in the box. Dismiss, undo, or choose examples only.
3. **Follow something.** “Keep an eye on this” records what to watch and when it matters. Show the last observed change, the reason for an update and a way to stop. Use GAIA’s own schedule and connector controls for tasks that need a recurring check. A saved link alone cannot monitor a remote service.
4. **Find work.** My work brings projects, creations, chats and time together. Search from what you remember. Preview the result, return to the exact source and inspect earlier revisions when there is evidence for them. Keep originals in place.
5. **Organize.** Preview a suggested group or make your own. Associate a whole conversation or a selected exchange with a project. Keep decisions, a next step and outstanding work beside the sources. Link a conversation to more than one project. Correct mistakes without copying or deleting the underlying work.
6. **Put it away.** Hide a project until a date or an observed change. A finished project gets a summary, its deliverables and a reversible archive action. Waking a project brings back its place and the reason it returned.
7. **Return.** Recent choices, explicit corrections, changes in activity and repeated patterns affect what appears next. Keep the session list, keyboard shortcuts, Documents, Memory, schedules, full settings and advanced tools available.

## Interaction decisions

- The chat box owns the initial focus. No forced briefing, new permission prompt or setup questionnaire. One useful observation and three illustrated actions are the maximum on the starting surface.
- Each illustration depicts the actual kind of work. Use the existing ink and paper palette. A real file has its own name and source. An illustration must never be passed off as a screenshot or a real chart.
- Put recorded presentations, workbooks, reports and data exports directly under the answer. Show the filename and folder before asking anyone to open a file. Let one sheet lift to reveal the rest of a set in the order shown in the answer. Name both Open and Show in folder. Check the current file only on demand. Keep private chats out of My work and respect reduced motion.
- Cards settle with a short decelerating drop. A drag has bounded resistance and an exact destination. A new deal visibly lifts and redeals the cards. A selected paper travels toward its destination. A grouped project gathers its contents. Respect reduced motion, avoid continuous redraws and keep every action available by keyboard and touch.
- Use recognizable verbs. A click that opens, prepares, schedules or sends must say which. Preserve the editing position when an operation is declined or fails. Long details live on request.
- Organizing work confers no authority to read other folders, send messages, spend money, push code or perform other outside actions. Preparation and execution use existing permissions and explicit review.

## Walkthrough for review

- On Monday a parent returns to a school plan. The illustration marks a conversation with an unfinished draft. The words remain private until the parent opens it.
- A product manager opens My work, groups two launch threads, saves the next decision and puts the project away. An update brings the project back with a reason. That evening, a different trip can occupy the same screen without rearranging the navigation.
- An executive opens a finished report from its preview. A date leads back to the exchange that produced it. An engineer reviews the source for a change before sharing it. Following work and approving an outside action are separate decisions.
- A shop owner selects an invoice from the right folder and reviews an editable question. A climber switches off suggestions for a trip they finished. An unwanted recommendation must be as easy to correct as a useful one is to accept.

### From a conversation to a deadline

1. **Finish the exchange.** A manager asks GAIA to compare two launch plans. The empty composer can suggest “Which option best fits my constraints, and what would I give up?” The suggestion comes from this exchange on the device. Press the forward arrow to take it, edit it, or type something else. Enter on an empty box sends nothing.
2. **Make a commitment.** In **Autumn release**, add “Confirm speaker notes.” Plan to work on Tuesday, set the deadline to Thursday at 3 PM, put Ravi in **Owner** and choose **Waiting**. A project holds many tasks. A chat can contribute to multiple projects.
3. **Make the handoff.** Open **My work → Tasks**. On Tuesday the task is in **Today**, beside any overdue tasks from other projects. **Draft follow-up** and **Find time** put editable requests in a new chat. The title and deadline travel with the draft. The owner's name, notes and links stay private. Neither action contacts Ravi or books a meeting.
4. **Close the loop.** Complete on Wednesday. Compare Wednesday’s completion with Thursday’s deadline under **Completed**. Undo restores **Waiting**. Reopening a completed task returns it to **Open** with its dates. An eligible Home card opens the exact row even when several tasks share a title.

### Privacy and future collaboration

Today the desktop profile owns each task. **Owner** is a label. A task has its own stable ID, one parent project ID, status, a planned calendar day, one optional deadline, and timestamps for creation, updates and completion. Timed deadlines are instants. Date-only deadlines run through the local calendar day. Workspace revisions protect simultaneous edits, and a dropped create response can be reconciled by ID.

Future guest access needs a separately authorized, project-scoped service with membership, explicit roles and revocation. Bind assignments to verified identities separately from local owner labels. Share only selected task fields. Require separate grants for each linked document or exchange. Keep the personal workspace endpoint local and exclude private notes, watch history, drafts and unrelated chats from guest responses. A shared revision must be checked on each edit. These access controls are a design boundary for future work. This version does not support guest accounts or shared task editing.

## How it works

| Information | What the interface can do with it |
| --- | --- |
| Session id, title, icon, draft presence and local edit time, status, attached document ids, unread flag, timestamp | Rank eligible continuations. Return by id. Never read an inactive draft to rank it. |
| Indexed document id, filename, state and context | Offer a specific document, disambiguate duplicates, attach only on a direct choice. |
| Project id, label, references to chat and optional message ids, saved decisions, next step, status | Maintain a reversible set of links and a short handoff. Historical conversations keep their identity and original content. |
| Task id, project id, title, owner label, status, planned day, deadline and completion time | Show one agenda across projects, open the precise task and compare completion with the deadline. Never grant access or contact anyone by entering a name. |
| Watch id, source, observed revision or date, acknowledgment, pause state | Compare observed changes. Collapse repeated updates. Surface the original source, reason, readiness and controls. |
| Output path, turn id, session id and recorded time | Group revisions by evidence. Resolve open, reveal and preview through existing file permissions. Distinguish records from restorable content. |
| User feedback, accepted and dismissed suggestions, memory state | Adapt what is offered. Explain the reason and provide a reset. Avoid transcripts, hidden monitoring or a second copy of private data. |

Prefer the existing session, document, schedule, output and search services. Only ask for extra history when a person opens the workspace. A quick return to the composer must not make one network call per chat. Bound mounted rows, previews and activity history. Keep absent or stale sources visibly unavailable. Never silently report that a watch ran or a request succeeded.

### What GAIA may infer

Use explicit user choices before guesses. Match a recurring topic, a shared source or repeated outcomes. Generic words alone are a weak signal. Recommend associations and let the person correct them. Derive project summaries from recorded evidence, clearly separate a suggestion from an observed fact, and never assume a pending item is finished. Suppress automatic history suggestions when Memory is off, unreadable or a new chat is Private. Exclude private, evaluation and unattended conversations from automatic project discovery. Respect source removal and changes of privacy.

### Coming back after a break

A chat may be months old even if someone typed a follow-up today. Use a local edit time alongside a saved chat draft. Record it only for a changed, non-private draft and clear it with the draft. Opening the chat must not make a stale idea fresh. When no edit time is available, use the date of the chat. Ranking never needs the words of an unsent message.

Keep live requests, reminders and explicit pins. Give drafts less priority after three weeks. After eight weeks, leave unpinned drafts in Chats. Stop calling a result new after three weeks. My work still offers Drafts and Unread. Do not change a read flag, draft or reminder to clean up the home screen.

Require evidence of the same task before suggesting a code review. Retire a suggested routine when the work goes quiet. For a subject without a matching task, try the exact same distinctive title on the last two occurrences of this weekday. Keep the latest chat on the front of a single card. Two dated calendar leaves lead to the original conversations on the reverse. Skip ambiguous titles, attached files, private or unattended chats, drafts, outstanding requests and work already handled today. Never make up a question or combine their content.

Test the first screen with 44 abandoned drafts, 44 old results and three new chats. Reopen a much older conversation, type a fresh follow-up, restart and check its place. With a choir rehearsal on each of the two previous Fridays, open each date by keyboard. Remove a source, change privacy and turn off Memory while the card is open. Its label and dates must follow the same visibility rules as the chat.

### What survives failure

A suggestion is disposable. A user-created project, watch or note is not. Surface a failed save, stale source, denied file, paused schedule or unavailable service. Keep the person's draft intact. A watch of local app activity is checked when GAIA has that information. Independent background checks need a configured schedule or automation and an available runtime. Label the two accurately.

## Journeys to exercise

| Person and working style | Starting situation | Successful outcome |
| --- | --- | --- |
| Executive with five minutes before a meeting | Similar board decks and an unread revision | Recognize the current deck, find what changed and open the source without a technical log. |
| Product manager switching between launches | Feedback spread over chats with unrelated side discussions | Collect only relevant exchanges, keep a decision and next step, put a launch away and recover its context. |
| Software engineer who lives on the keyboard | Multiple repositories, an unfinished code review, test failures | Continue the right chat, watch a result, find the change and keep Git actions behind review. |
| Small business owner new to AI | Repeated invoices and inconsistent filenames | Choose the right file by folder, prepare a question, set up a recurring check and recover cleanly after an interruption. |
| Parent sharing a busy household | School plans mixed with private and work conversations | Make a family project, put a reminder aside, keep sensitive chats out of suggestions and recover the plan. |
| Skier and climber who wants few interruptions | Trips, gear research and a recurring weekend routine | Recognize the right trip, put it away until needed, dismiss irrelevant suggestions and see what actually changed. |
| Skeptical newcomer | No history, empty library, reduced motion | Start immediately, try an example, understand the controls and decline personalization. |
| Heavy user on a modest laptop | Thousands of conversations and documents, multiple quick switches | Search the entire collection with bounded rendering, responsive typing and stable memory. |

Exercise each journey with a distinct dataset. Test inconvenient variants too, including wrong grouping, duplicate names, empty and missing data, reversed request order, storage failure, keyboard-only use, long translations, a short screen, both themes and right-to-left text. Verify observable effects, including what was *not* sent, changed or retained.

## Review against the app

[Review the implementation and captured screens](https://github.com/amd/gaia/pull/12043).

1. **Restore the order you chose.** Bring the ski weekend to the front. Dismiss the climbing trip, then use Undo. Skiing should still be first. Drag with the pointer or use Alt and the arrow keys. Escape cancels the move. If a new result replaces a card mid-drag, releasing must leave the new hand alone.
2. **Find a receipt from last spring.** Type “Alpenglow” in My work. In a test library of 4,200 sessions with 100,800 messages, the same May.pdf name appeared in 1,600 public file records. GAIA surfaced the matching folder and the conversation mentioning a signed receipt. All 55 matching private or evaluation sessions stayed out of results.
3. **Keep a large search interruptible.** The Alpenglow file was on page 17. The interface passed over 16 empty pages automatically. It stops at the first page with results or at 20 pages, then offers a way to continue if more history remains. Changing the query cancels the old search. A request already running on the server may finish.
4. **Decide what to follow.** A saved follow-up compares recorded activity or brings work back on a date. For an external check, review a scheduled task. Personal suggestions use local rules and feedback. Real service actions still use GAIA’s existing permissions.
5. **See why it came back.** After invoice work on two earlier Fridays, the next Friday can offer one invoice card. Turn it over with “2 chats” to find Mayfair on October 9 and Stone Mill on October 2. Open either conversation or start an editable draft. The suggestion steps aside once an invoice conversation shows activity today.
6. **Keep writing when a chat needs you.** Close the sidebar and browse More ideas. A waiting request adds “See request” to the heading. Choose it to bring the original card back. Permission is still decided inside that chat. An answer in another window removes the shortcut and leaves your typing alone.
7. **Keep a full library quick to reopen.** In a local test, reading 21 pages of 200 chats took a median of 2.24 seconds before indexing by last update and 0.26 seconds after. Five runs of each returned the same order, message counts and 1,600 file links. This measures SQLite work on one computer. Loading the full window takes additional time.
8. **Come back with one click.** Leave GAIA to check a quote. Click the original invoice card to return. The question opens for that same file while GAIA rechecks the library. If the library cannot confirm a new Receipt.pdf, retry beside its name. Your original wording stays put.
9. **Catch a different invoice.** You chose May.pdf from Fair Farm. During the check, the library starts pointing to Laurel’s copy. GAIA holds your message and shows both folders. Remove the wrong copy or review the change before pressing Send again. If indexing fails, the attachment stays blocked even after a second Enter.
10. **Keep an appointment private.** Draft a question about your appointments with Memory off. If another window enables Memory during Send, GAIA stops and explains the change. Choose Make private to continue editing the same question. Nothing goes to the model until you press Send again.
11. **Pick the right customer.** Search for May when 1,600 customers have a May.pdf. GAIA shows the common name once, then the folders and file sizes. Add Fair Farm to narrow the results. Different filenames stay visible.
12. **Get back to your place.** Open Fair Farm from the second page. Press Back to return to its folder, marked by a small ribbon. In Unread, return to the same follow-up button. A delayed search waits for the matching rows. Start typing or tab away and the results leave your cursor alone.
13. **Find Strategy’s forecast.** Search for Briefing.pptx when eight departments used the same filename. Open Strategy, start adding the older answer to a project and go Back. A ribbon marks the exact revision, even if a new file pushed it one page further down. If the entry disappears, keep the other decks closed.
14. **Find a customer by name.** Three chats called Invoice review all finished at 8 AM. Each used a different May.pdf. The cards show Cedar Books, Harbor Cafe and North Studio above the original chat title. In My work, search Chats for North Studio and choose Keep an eye on this. If a single verified file cannot distinguish the chats, GAIA keeps the short ID.
15. **Find the slides, skip the working copies.** A board deck takes 31 temporary chart files to build. The earlier version filled all 30 result slots with charts and lost the deck. Creations now shows Briefing.pptx. Files you explicitly index remain available in Documents.
16. **Check a replacement before opening it.** You undo the board deck. A file reappears at the same path while a command runs. GAIA can’t tell which app saved it. A note above Preview and Open says Undo will leave it in place. Go to source still opens the original answer.
17. **Keep the file after Stop.** GAIA saves checkout.ts. You spot a missing requirement and press Stop before it finishes replying. Open My work → Creations to preview the file or jump back to the change. If GAIA is still recording the edit, you may also see a working copy.
18. **Find one chart among 29.** You stop the board update just after GAIA saves Briefing.pptx. While the edit record is unfinished, the deck can sit beside 29 numbered layers. Open their stack and choose 12. In a narrow window, the other numbers stay within reach above the file. Search for slide-layer-12.svg to go straight to it.
19. **Take the deck with you.** A parent is making the volunteer night slides for the spring benefit. Type “Make a slide for volunteer night. We filled 318 shifts this spring.” The PowerPoint appears under the answer. Open it or show its folder. Type “Add a thank-you for the night crew.” Leave the draft there, go to My work → Creations and save that exchange to Spring benefit. Go to source returns to the answer with the draft intact.
20. **Pick one of 1,000.** A shop owner has one totals sheet and 1,000 exports named April.csv. Open the stack under the answer. The totals stay in place. See eight more files at a time, or type “summit april” in Find another file. Only Summit Prints matches. Press Esc to fold the stack. The draft about checking the invoice is still there.
21. **Return after a break.** In October a parent opens GAIA with 44 unsent drafts and 44 unread results left from June. The first three cards pick up this week’s school garden work. My work → Chats still lists the earlier Drafts and Unread results. Type a new follow-up in the old Spring benefit chat and reopen GAIA. That draft now comes first.
22. **Find last Friday’s rehearsal.** A choir member used “Choir rehearsal notes” on October 2 and 9. On Friday the 16th, a pair of calendar pages shows those dates. Continue chat opens the 9th. Turn the card over and choose the 2nd to find the earlier venue. Dismiss puts both dates away and Undo brings them back. Once today’s rehearsal is in a project the old pair steps aside.

The production interface ran in Chrome on Windows with fictional records. A separate test connected the renderer to the session, library and My work routes with a temporary SQLite database. Across 4,200 chats and 100,800 messages, search excluded 55 private or evaluation chats. Back found the selected customer among 1,600 same-name files. The model lookup was simulated. For Volunteer night, the native GAIA agent saved a PowerPoint during a scripted conversation. The test checked the slide title on disk, both file actions, the project’s link to the exact answer and the unsent draft after returning. It intercepted the requests to open the deck and its folder before launching another app. In a separate native session, I checked the value 318 inside a Word report, an Excel workbook and a PDF made by a Python script. GAIA saw those files appear during the command. It asked before opening each one and kept them out of Creations on that evidence alone. A CSV saved through a Windows junction pointed to the correct file and See changes showed the edited row. I intercepted file launches and checked their targets. The desktop shell, a live model and a physical low-resource laptop still need separate checks.
