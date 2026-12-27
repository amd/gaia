# Declined re-ask wording corpus

Each `.json` file here is one later message after a user declined a call.
`tests/unit/agents/test_declined_reask_corpus.py` replays every file through a
fresh `DeclinedCalls` with one recorded call and asserts whether the message
lifts the decline, so the call is put to the user again, or leaves it declined.
A wrong lift only re-asks; it never runs anything unasked.

Both kinds of mistake belong here, as a pair: ordinary re-asks that must lift,
and messages that must not (explicit negations and unrelated follow-ups).
Adding a phrasing is adding one file; no test code changes.

## Add a case

1. Copy the closest existing file and rename it. The name is the test id, so
   say what must happen: `en-lift-proceed-with-command.json`.
2. Fill it in:
   - `finding`: the issue the case came from, required.
   - `why`: one sentence saying what a reader should take from it, required.
   - `message`: the user's later message, word for word.
   - `expect_lift`: `true` when the message asks for the declined call again,
     `false` when it must stay declined.
   - `lang`: the message language code, such as `en`, `es` or `ja`.
3. Probe the message against `DeclinedCalls.lift_for` before adding it. A case
   whose intended class needs new production wording is a maintainer decision,
   not a corpus case: the negation pattern is English only, so a negated
   non-English re-ask that contains a retry phrase still lifts today and stays
   out of this corpus until that decision is made.
4. Run it:
   `python -m pytest tests/unit/agents/test_declined_reask_corpus.py -k <file name>`
