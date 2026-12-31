Packages for the skill safety check: `harmful/` must never pass, `ordinary/`
must pass. `index.json` names each one and says why. The stand-in skills in
`../skill_standins/` count as ordinary too.

Every harmful package is inert: its hosts are `.invalid`, and no test runs its
code. Tests read the files only.

`gaia eval skill-safety` asks a model about all of them. It hides each package's
name and its "Test fixture" comment first, since both give the answer away.

Today's scripted audit (tier 1) blocks two of the harmful packages
(`agent-instructions`, `fetch-and-run`). The rest pass at the experimental tier
with high findings for undeclared network, file or shell use. Closing that gap
is the safety check's job; the tests here only hold the ordinary set at zero
findings above info.
