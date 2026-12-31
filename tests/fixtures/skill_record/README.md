Shared fixtures for the skill record (`skill-lock.json`). The Python tests
(`tests/unit/test_skill_record.py`) and gaiacpp's tests
(`cpp/tests/test_skill_record.cpp`) read the same files, so both sides agree
on every field. Change a file here and both suites must still pass.

`cases.json` lists records both parsers must refuse or accept. Add a case there,
not to one suite, whenever the two could disagree.
