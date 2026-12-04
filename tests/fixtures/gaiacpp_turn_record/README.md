# A turn's undo record, as gaiacpp writes it

Written by the C++ recorder (`cpp/agents/gaiacpp/turn_changes.cpp`) for a turn that edited
`edited.txt`, created `new/deep/made.txt`, removed `removed.txt` and ran one shell command.
`{WORK}` stands for the folder the turn worked in.

`tests/unit/test_cpp_undo_record.py` loads it through the app's reader and undoes it.
`TurnRecorder.WritesTheFieldsOfTheCommittedFixture` in `cpp/tests/test_turn_changes.cpp` fails
when the recorder's fields change, which means this fixture must be recorded again.
