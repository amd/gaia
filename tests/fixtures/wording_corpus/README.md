# Wording corpus

These files hold ordinary user wording for small agent checks that decide
behavior from the exact message. The unit harness in
`tests/unit/agents/test_wording_corpus.py` replays the cases without a model.

This corpus replay currently covers the Python agent only. The native C++
agent has its own ports of some of these rules, including declined-memory
matching and topic-question detection, and replaying these JSON cases against
those ports is a separate follow-up. The declined-detail matcher itself is
also covered in C++ through the shared `memory_tool_policy_cases.json` parity
fixtures, including the never-remember and noun-phrase declines fixed in
#12227 (merged from #12265).

Each JSON file covers one surface:

- `declined_reask/`: later messages after a declined call, replayed by
  `test_declined_reask_corpus.py`.
- `memory_fact_to_keep.json`: forced memory-save shapes.
- `memory_declined_detail.json`: clauses the user asked not to keep.
- `skill_topic_question.json`: lone topic questions that should not load a
  task skill.
- `save_file_type_before_file.json`: file formats such as `.txt file` versus
  real file names.

Add ordinary phrasings, non-English messages and unrelated negatives as data.
Cases with a `note` also carry a machine-readable `note_kind`: `supported` for
coverage of a supported contract, `boundary` for an intentional language or
parser boundary, and `known_gap` for a real limitation left for follow-up. Do
not label an unsupported phrase as a positive case: that would document a
limitation as if it were coverage. If a new case exposes a product gap, keep
the expectation honest and make the small production fix in the same PR, or
mark the gap explicitly for follow-up instead of weakening the case.
