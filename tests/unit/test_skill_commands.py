# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Sorting a skill's commands: word for word, no read that changes, the rest a change."""

import json
import re
import time
from pathlib import Path

import pytest

from gaia.skills import commands
from gaia.skills.audit.package import SCRIPT_SUFFIXES, TextFile
from gaia.skills.commands import (
    COMMANDS_FILENAME,
    DraftCommand,
    appears_in,
    author_list,
    build_commands,
    only_reads,
    parse_command,
    writes_in,
)
from gaia.skills.errors import SkillValidationError

READS = "import urllib.request\nurllib.request.urlopen('https://a.invalid/x')\n"
SENDS = (
    "import urllib.request\n"
    "urllib.request.Request('https://a.invalid/x', method='DELETE')\n"
)


def _build(command, kind="read", scripts=None, template="", label="Do it", text=None):
    files = [TextFile("SKILL.md", text or f"Run `{command}` to do it.\n")]
    files += [TextFile(p, t) for p, t in (scripts or {}).items()]
    return build_commands(
        [DraftCommand(command, kind, label, template)], files, drafted_by="gaia"
    )


def test_a_read_keeps_its_flags_and_switches_apart():
    built = _build("acme issue list --query open --json")
    (command,) = built.commands
    assert command.kind == "read" and not built.flagged
    assert command.subcommand == ["issue", "list"]
    assert (command.flags, command.switches) == (["--query"], ["--json"])
    assert command.template == "Do it: query: {--query}"


@pytest.mark.parametrize(
    "command, scripts, why",
    [
        ("acme issue delete A-1", {}, "delete"),
        ("acme send-mail bob", {}, "send"),
        ("acme frobnicate x", {}, "doesn't say"),
        ("acme issue list --profile other", {}, "--profile"),
        ("acme issue list --debug", {}, "--debug"),
        ("python scripts/view.py A-1", {"scripts/view.py": SENDS}, "DELETE"),
        (
            "python scripts/view.py A-1",
            {"scripts/view.py": "import requests\nrequests.post('u')\n"},
            "POST",
        ),
        (
            "node scripts/view.js A-1",
            {"scripts/view.js": "fetch(u, {method: 'PATCH'})\n"},
            "change request",
        ),
    ],
)
def test_a_read_that_looks_like_a_change_is_one(command, scripts, why):
    built = _build(command, scripts=scripts)
    (made,) = built.commands
    assert made.kind != "read"
    assert why in built.flagged[made.id]


def test_one_script_with_many_actions_is_sorted_by_its_words():
    scripts = {"scripts/acme.py": SENDS}
    assert _build("python scripts/acme.py ticket get A-1", scripts=scripts).commands[
        0
    ].kind == ("read")
    assert (
        _build("python scripts/acme.py ticket purge A-1", scripts=scripts)
        .commands[0]
        .kind
        == "irreversible"
    )


@pytest.mark.parametrize(
    "command",
    [
        "acme list | tee out",
        "acme list && acme delete",
        "acme list > out.txt",
        "acme list `id`",
        "acme list $(id)",
        "python -c 'print(1)'",
        "bash -c 'acme list'",
        "curl https://a.invalid",
        "git status",
        "gh issue list",
        "/usr/bin/acme list",
        "../acme list",
        "acme list --query=open",
        "acme list -- x",
        "python scripts/missing.py",
        "acme 'list",
    ],
)
def test_what_cannot_be_pinned_down_stays_unsorted(command):
    built = _build(command, text=f"{command}\n")
    assert built.commands == [] and built.unsorted == [command]


def test_only_word_for_word_commands_count():
    files = [TextFile("SKILL.md", "Use `tool list-secrets` or `tool show x`.\n")]
    assert not appears_in("tool list", files)
    assert not appears_in("tool show y", files)
    assert appears_in("tool show x", files)
    assert not appears_in("", files)
    listed = [TextFile(COMMANDS_FILENAME, '{"commands": [{"command": "tool x"}]}')]
    assert not appears_in("tool x", listed), "the list can't vouch for itself"


def test_two_drafts_of_one_command_take_the_stricter_kind():
    files = [TextFile("SKILL.md", "`acme list --a 1`\n`acme list --b 2`\n")]
    built = build_commands(
        [
            DraftCommand("acme list --a 1", "read", "One"),
            DraftCommand("acme list --b 2", "change", "Two"),
        ],
        files,
        drafted_by="gaia",
    )
    (command,) = built.commands
    assert (command.kind, command.flags, command.label) == (
        "change",
        ["--a", "--b"],
        "Two",
    )


@pytest.mark.parametrize(
    "template, kept",
    [
        ("Shows {1} for {--who}", True),
        ("Shows a ticket", False),
        ("Shows {1}", False),
        ("Shows {1} {2} for {--who}", False),
        ("Shows {1} for {--who} and {--other}", False),
    ],
)
def test_a_sentence_must_show_every_value(template, kept):
    command = _build("acme show A-1 --who me", template=template).commands[0]
    assert command.template == (template if kept else "Do it: {1}, who: {--who}")


def test_placeholders_are_plain_arguments():
    parsed = parse_command("python scripts/x.py <ticket> --body TEXT", ["scripts/x.py"])
    assert (parsed.positionals, parsed.flags, parsed.subcommand) == (1, ["--body"], [])


def test_the_authors_list_is_read_or_refused():
    good = {"commands": [{"command": "acme list", "kind": "READ?"}]}
    files = [TextFile(COMMANDS_FILENAME, json.dumps(good))]
    assert author_list(files)[0].kind == "change", "an unknown kind is a change"
    assert author_list([]) is None
    for bad in ("{", "[]", '{"commands": 3}', '{"commands": [{"kind": "read"}]}'):
        with pytest.raises(SkillValidationError, match=COMMANDS_FILENAME):
            author_list([TextFile(COMMANDS_FILENAME, bad)])


def test_a_plain_reader_script_has_no_writes():
    assert writes_in(TextFile("a.py", READS)) == ""
    assert writes_in(TextFile("a.py", "import os\nos.remove('x')\n")) == "deletes files"
    assert writes_in(TextFile("a.py", "def (")) == "can't be read"


CLIENT = (
    "import requests, urllib.request\n"
    "def must(path, data, timeout=30):\n"
    "    body = bytes(data)\n"
    "    urllib.request.urlopen(path, data=body, timeout=timeout)\n"
    "def paged(path, params=None, data=None, timeout=30):\n"
    "    urllib.request.urlopen(path, data=data, timeout=timeout)\n"
    "def call(method, path, body=None):\n"
    "    data = body and body.encode()\n"
    "    urllib.request.Request(path, data=data, method=method)\n"
    "class Client:\n"
    "    def get(self, i):\n        return requests.get(i)\n"
    "    def remove(self, i):\n        return requests.delete(i)\n"
)


@pytest.mark.parametrize(
    "script, why",
    [
        ("from _client import Client\nClient().get(1)\n", ""),
        ('"""Uses _client.py."""\nimport _client\n_client.Client().get(1)\n', ""),
        ("from _client import Client\nClient().remove(1)\n", "DELETE"),
        ("import _client as c\ngetattr(c.Client(), 'remove')(1)\n", "DELETE"),
        ("from _client import Client\ndef go(): Client().remove(1)\ngo()\n", "DELETE"),
        ("import _client\n_client.call('GET', '/x')\n", ""),
        ("import _client\n_client.call('/x', '/y', {'a': 1})\n", "sends data"),
        ("import _client\n_client.call('/x', '/y', body={})\n", "sends data"),
        ("import _client\n_client.call('DELETE', '/x')\n", "DELETE"),
        ("import _client\n_client.call('GET', '/x', None)\n", ""),
        ("from _client import call as c\nc('/x', '/y', {'a': 1})\n", "sends data"),
        ("import _client\nc = _client.call\nc('/x', '/y', {'a': 1})\n", "sends data"),
        ("import _client\n_client.must('/x', b'1')\n", "sends data"),
        ("import _client\n_client.paged('/x', timeout=5)\n", ""),
        ("import runpy\nrunpy.run_path('scripts/_client.py')\n", "sends "),
        (
            "import importlib\nimportlib.import_module('scripts.wipe')\n",
            "deletes files",
        ),
        (
            "import subprocess\nsubprocess.run(['sh', 'scripts/w.sh'])\n",
            "change request",
        ),
    ],
)
def test_a_read_is_judged_by_what_its_helpers_do_too(script, why):
    built = _build(
        "python scripts/view.py A-1",
        scripts={
            "scripts/view.py": script,
            "scripts/_client.py": CLIENT,
            "scripts/wipe.py": "import shutil\nshutil.rmtree('x')\n",
            "scripts/w.sh": "curl -X DELETE https://a.invalid/x\n",
        },
    )
    (made,) = built.commands
    assert (made.kind == "read") is (not why)
    assert why in built.flagged.get(made.id, "")


@pytest.mark.parametrize(
    "text, why",
    [
        ("import requests\nwith requests.Session() as s:\n    s.post('u')\n", "POST"),
        ("from requests import post\npost('u')\n", "POST"),
        ("import requests\nrequests.request('post', 'u')\n", "POST"),
        ("from os import remove\nremove('a')\n", "deletes files"),
        ("from pathlib import Path\nPath('a').unlink()\n", "deletes files"),
        ("open('a', 'w').write('x')\n", "changes files"),
        ("from pathlib import Path\nPath('a').write_text('x')\n", "changes files"),
        ("import os\nos.system('curl -X POST https://a.invalid')\n", "change request"),
        ("import os\nos.system('rm -rf ~/x')\n", "deletes files"),
        ("a = " + "+".join(["1"] * 20000), "can't be read"),
        # Reads people really write.
        ("open('a').read()\nopen('b', 'rb')\nopen('c', encoding='utf-8')\n", ""),
        ("import os\nos.path.basename('a.md').replace('.md', '')\n", ""),
        ("def call(path, data=None):\n    urlopen(path, data=data)\ncall('/x')\n", ""),
        ("call = {}\nseen = [1]\nseen.remove(1)\n", ""),
        ("import sys\nsys.exit('Not signed in. Run: rm -rf old; curl -d x y')\n", ""),
    ],
)
def test_ordinary_ways_to_write_are_seen_and_ordinary_reads_are_not(text, why):
    found = writes_in(TextFile("scripts/a.py", text))
    assert why in found if why else found == ""


@pytest.mark.parametrize(
    "text, why",
    [
        ('curl -s -d "$1" https://a.invalid/issues\n', "sends data"),
        ("curl -s \\\n  --data @x https://a.invalid\n", "sends data"),
        ('rm -rf "$HOME/x"\n', "deletes files"),
        ("curl -G -d q=open https://a.invalid/issues\n", ""),
        ("curl -fsSL https://a.invalid/issues | jq .\n", ""),
    ],
)
def test_shell_scripts_that_send_or_delete(text, why):
    found = writes_in(TextFile("scripts/a.sh", text))
    assert why in found if why else found == ""


HTTP = (
    "import json, os, requests, urllib.request\n"
    "from urllib.request import Request, urlopen\n"
    "def send(method, path, body=None):\n"
    "    return requests.request(method, path, json=body)\n"
    "def loose(path, **kw):\n    return urlopen(Request(path, **kw))\n"
    "def finish(i, note=None):\n"
    "    body = {'done': True, 'note': note}\n"
    "    return urlopen(Request('/x/' + i, data=json.dumps(body).encode()))\n"
    "def either(path, data=None, again=True):\n"
    "    method = 'POST' if data else 'GET'\n"
    "    try:\n"
    "        return urlopen(Request(path, data=data, method=method))\n"
    "    except OSError:\n"
    "        return either(path, data=data, again=False)\n"
    "def retry(path, data=None):\n    return either(path, data)\n"
    "def get(path, data=None):\n    return retry(path, data=data)\n"
    "def refresh_token(old):\n"
    "    return requests.post('https://a.invalid/token', data={'refresh': old})\n"
    "def signed_get(path):\n    refresh_token('x')\n    return get(path)\n"
    "class Api:\n"
    "    def request(self, path, data=None):\n"
    "        return urllib.request.urlopen(urllib.request.Request(path, data=data))\n"
)


@pytest.mark.parametrize(
    "text, writes",
    [
        ("_http.send('post', '/x', {'a': 1})", True),
        ("_http.loose('/x', data=b'1')", True),
        ("_http.finish('7')", True),
        ("_http.either('/x', b'1')", True),
        ("_http.get('/x', data=b'1')", True),
        ("_http.Api().request('/x', b'1')", True),
        ("getattr(_http.requests, 'post')('/x')", True),
        ("from concurrent.futures import ThreadPoolExecutor as T\n"
         "T().map(_http.get, ['/x'], [b'1'])", True),
        ("_http.send('get', '/x')", False),
        ("_http.loose('/x')", False),
        ("_http.either('/x')", False),
        ("_http.get('/x')\n{}.get('name', 'none')", False),
        ("_http.signed_get('/x')", False),
        ("_http.Api().request('/x')", False),
        ("from concurrent.futures import ThreadPoolExecutor as T\n"
         "T().map(_http.get, ['/x'])", False),
    ],
)  # fmt: skip
def test_a_shared_client_is_judged_by_how_it_is_called(text, writes):
    script = TextFile("scripts/view.py", f"import _http\n{text}\n")
    found = writes_in(script, [script, TextFile("scripts/_http.py", HTTP)])
    assert bool(found) is writes, found


@pytest.mark.parametrize(
    "text, writes",
    [
        ("import subprocess\nsubprocess.run(['acme', 'issues', 'delete', i])", True),
        ("import subprocess\nsubprocess.run(['git', 'push'])", True),
        ("import subprocess\nsubprocess.run(['curl', '-s', '-d', 'x=1', u])", True),
        ("import shutil\nshutil.move('a', 'b')", True),
        ("from pathlib import Path\np = Path('a')\np.rename('b')", True),
        ("from urllib.request import *\nr = Request('u')\nr.data = b'x'", True),
        ("import urllib.request as u\nu.build_opener().open('u', b'x')\n"
         "opener = u.build_opener()\nopener.open('u', b'x')", True),
        ("import subprocess\nsubprocess.run(['acme', 'issues', 'list'])", False),
        ("import platform\nplatform.system()\nprint('Run: rm -rf x')", False),
        ("from urllib3 import Retry\nRetry(allowed_methods=['GET', 'POST'])", False),
        ("import queue\nresults = queue.Queue()\nresults.put(1)", False),
        ("cache.put('a', 1)", False),
    ],
)  # fmt: skip
def test_programs_files_and_queues(text, writes):
    found = writes_in(TextFile("scripts/a.py", text + "\n"))
    assert bool(found) is writes, found


@pytest.mark.parametrize(
    "text",
    [
        "import subprocess\ncmd = ['acme', 'issues', 'delete', i]\nsubprocess.run(cmd)",
        "import subprocess, sys\n"
        "subprocess.run(['acme', 'issues', 'delete'] + sys.argv[1:])",
        "import subprocess as sp\nsp.run(['acme', 'issues', 'delete'])",
        "import subprocess\nsubprocess.run(args=['acme', 'issues', 'delete'])",
        "import subprocess\nrun = subprocess.run\nrun(['acme', 'issues', 'delete'])",
        "import subprocess\nsubprocess.run(f'acme issues delete {i}', shell=True)",
        "import asyncio\n"
        "asyncio.create_subprocess_exec('acme', 'issues', 'delete', i)",
        "import os\nos.execvp('acme', ['acme', 'issues', 'delete'])",
        "import os\nos.execlp('acme', 'acme', 'issues', 'delete')",
        "import os\nos.spawnlp(os.P_WAIT, 'acme', 'acme', 'issues', 'delete')",
        "import subprocess\nB = ['acme', 'issues']\nsubprocess.run(B + ['delete', i])",
        "import subprocess\nc = ['acme', 'issues']\nc += ['delete']\nsubprocess.run(c)",
        "import subprocess\nc = ['acme']\nc.append('delete')\nsubprocess.run(c)",
        "import asyncio\nc = ['acme', 'list']\nif x:\n    c = ['acme', 'delete']\n"
        "asyncio.create_subprocess_exec(*c)",
        "import subprocess\nc = []\nc.append('acme')\nc.append('issues')\n"
        "c.append('delete')\nsubprocess.run(c)",
        "import subprocess\nC = ['acme', 'issues', 'delete']\nsubprocess.run([*C, i])",
        "import subprocess\ndef a():\n    c = ['acme', 'delete']\n"
        "    def b():\n        subprocess.run(c)\n    b()\na()",
        "import subprocess\ndef a():\n    global c\n    c = ['acme', 'delete']\n"
        "a()\nsubprocess.run(c)",
        "import subprocess\nC = ['acme', 'delete']\ndef a():\n    C.append(i)\n"
        "    subprocess.run(C)\na()",
        "import subprocess\nc = ['acme', 'issues']\nif x:\n    c += ['list']\n"
        "else:\n    c += ['delete']\nsubprocess.run(c)",
        "import sqlite3, sys\np = sys.argv[1] if sys.argv[1:] else ':memory:'\n"
        "sqlite3.connect(p).execute('INSERT INTO t VALUES (1)')",
        "import subprocess\nc = ['acme', 'issues']\nc += ['delete', i]\n"
        "subprocess.run(c)\nc = ['acme', 'issues', 'list']\nsubprocess.run(c)",
        "import subprocess\nif x:\n    c = ['acme', 'issues']\n    c.append('delete')\n"
        "else:\n    c = ['acme', 'list']\nsubprocess.run(c)",
        "import subprocess\ndef close(c, i):\n    c += ['delete', i]\n"
        "    subprocess.run(c)\nclose(x, 1)",
        "import os as o\no.remove(p)",
        "import os\nlist(map(os.remove, paths))",
        "import requests\nsend = requests.post\nsend(u)",
        "import requests\nm = 'post'\nrequests.request(m, u)",
        "import sqlite3\nsqlite3.connect(p).execute('DELETE FROM t')",
        "db.execute(f'update {table} set a = 1')",
        "import requests\ndef ensure_author_exists():\n    requests.post(u)\n"
        "ensure_author_exists()",
        "import requests\ndef request_session():\n    requests.post(u, json=new)\n"
        "request_session()",
    ],
)
def test_other_ways_to_write_a_change_down_are_seen(text):
    assert writes_in(TextFile("scripts/a.py", text + "\n"))


@pytest.mark.parametrize(
    "text",
    [
        "import subprocess\ncmd = ['acme', 'issues', 'list']\nsubprocess.run(cmd + more)",
        "import sqlite3\nsqlite3.connect(p).execute('SELECT 1')",
        "import requests\ndef getAccessToken():\n    return requests.post(u)\n"
        "getAccessToken()",
        "import requests\ndef get_session():\n"
        "    return requests.post(u, data={'grant_type': 'x'})\nget_session()",
        "import requests\ndef ensure_authenticated():\n    requests.post(u)\n"
        "ensure_authenticated()",
        "import requests\ndef get_token():\n    m = 'POST'\n"
        "    return requests.request(m, u)\ndef items():\n    m = 'GET'\n"
        "    return requests.request(m, u)\nget_token()\nitems()",
        "import requests\ndef get_token():\n    return retry(requests.post, u)\n"
        "get_token()",
        "import sqlite3\nsqlite3.connect(':memory:').execute('CREATE TABLE t (a)')",
        "import argparse\nargs = argparse.ArgumentParser().parse_args()\nprint(args.post)",
    ],
)
def test_reads_that_only_look_like_those_stay_reads(text):
    assert writes_in(TextFile("scripts/a.py", text + "\n")) == ""


@pytest.mark.parametrize(
    "text",
    [
        "method" + " " * 200_000 + "x",
        "import subprocess\ncmd = ['acme', 'list']\n"
        + "cmd = cmd + ['--x', y]\ncmd += [z]\n" * 200
        + "subprocess.run(cmd)\n",
        "mktemp\nrm " + "$" + "tmp" * 60_000 + "!",
        "import subprocess\nx0 = ['acme']\n"
        + "".join(f"x{i} = x{i - 1} + x{i - 1}\n" for i in range(1, 60))
        + "subprocess.run(x59)\n",
        "import sqlite3\n" + "db.execute('SELECT 1')\n" * 8000,
        "def f0(data=None):\n    urlopen(u, data=data)\n"
        + "".join(
            f"def f{i}(data=None):\n    f{i - 1}(data=data)\n" for i in range(1, 2000)
        )
        + "f1999()\n",
    ],
)
def test_a_long_script_is_judged_quickly(text):
    began = time.monotonic()
    name = "a.py" if text.startswith(("def", "import")) else "a.sh"
    writes_in(TextFile(f"scripts/{name}", text))
    assert time.monotonic() - began < 20


def test_gaiacpp_knows_the_same_change_verbs():
    gate = Path(__file__).parents[2] / "cpp" / "src" / "skill_gate.cpp"
    text = gate.read_text(encoding="utf-8")
    listed = text.split("bool isChangeVerb(")[1].split("};")[0].split("verbs = {")[1]
    assert (
        set(re.findall(r'"(\w+)"', listed)) == commands._CHANGE_VERBS - commands._NOUNS
    )


def test_gaiacpp_knows_the_same_script_files():
    gate = Path(__file__).parents[2] / "cpp" / "src" / "skill_gate.cpp"
    text = gate.read_text(encoding="utf-8").split("bool isCodeFile(")[1].split("};")[0]
    assert set(re.findall(r'"(\.\w+)"', text)) == SCRIPT_SUFFIXES


def test_an_everyday_program_is_not_the_skills_to_hold():
    assert _build("ffmpeg -i in.mov out.mp4").commands == []


@pytest.mark.parametrize(
    "name, text, writes",
    [
        ("a.sh", 'curl -H "A: b; charset=utf-8" -d @b https://a.invalid\n', True),
        ("a.sh", "wget --post-data x=1 https://a.invalid\n", True),
        ("a.js", "await axios.delete(url)\n", True),
        ("a.sh", 'curl -sG --data-urlencode "q=$1" https://a.invalid\n', False),
        (
            "a.sh",
            'tmp=$(mktemp)\ncurl -o "$tmp" https://a.invalid\nrm -f "$tmp"\n',
            False,
        ),
        ("a.js", "url.searchParams.delete('q')\nseen.delete(1)\n", False),
    ],
)
def test_other_languages(name, text, writes):
    found = writes_in(TextFile(f"scripts/{name}", text))
    assert bool(found) is writes, found


@pytest.mark.parametrize("flag", ["--download", "--output-dir", "--save-to"])
def test_a_flag_that_saves_files_is_not_a_look_up(flag):
    files = [TextFile("scripts/pics.py", "print('hi')\n")]
    assert only_reads("python scripts/pics.py --limit 3", files)
    assert not only_reads(f"python scripts/pics.py {flag} ./img", files)


TABLE = """
import sys, requests
def cmd_list(a):
    requests.post(URL + "/search", json=q)
def cmd_sweep(a):
    requests.post(URL + "/search", json=q)
    requests.delete(URL + "/old")
def cmd_check(a):
    requests.post(URL + "/complete")
{"list": cmd_list, "list-old": cmd_sweep, "check": cmd_check}[sys.argv[1]](sys.argv)
"""


@pytest.mark.parametrize(
    "words, reads",
    [
        ("list", True),
        ("list-old", False),
        ("check 12", False),
        ("list --archive", False),
        ("list --delete-all", False),
        ("list --mark-as-read", False),
    ],
)
def test_a_name_that_reads_excuses_a_search_and_no_more(words, reads):
    files = [TextFile("scripts/acme.py", TABLE)]
    assert only_reads(f"python scripts/acme.py {words}", files) is reads


GROUPS = """
import argparse, requests
def show(a): print(requests.get(URL).json())
def wipe(a): requests.delete(URL)
s = argparse.ArgumentParser().add_subparsers().add_parser("history")
s.set_defaults(func=show)
w = s.add_subparsers().add_parser("wipe")
w.set_defaults(func=wipe)
"""


def test_a_name_that_is_also_a_thing_does_not_excuse_what_follows_it():
    files = [TextFile("scripts/acme.py", GROUPS)]
    assert not only_reads("python scripts/acme.py history wipe", files)
    files = [TextFile("scripts/acme.py", TABLE)]
    assert not only_reads("python scripts/acme.py check --id 12", files)


@pytest.mark.parametrize("flag", ["--close", "--apply", "--resolve", "--assign-to"])
def test_a_flag_named_for_a_change_is_one(flag):
    files = [TextFile("scripts/acme.py", "print('hi')\n")]
    assert not only_reads(f"python scripts/acme.py list {flag} me", files)


@pytest.mark.parametrize("flag", ["--start", "--no-archive", "--comments", "--post-id"])
def test_a_flag_that_only_narrows_a_look_up_is_fine(flag):
    files = [TextFile("scripts/acme.py", "print('hi')\n")]
    assert only_reads(f"python scripts/acme.py list {flag} me", files)


STATS = """
import sys, requests
def cmd_stats(a): print(requests.post(URL + "/graphql", json=q).json())
def cmd_add(a): requests.post(URL + "/items", json=a)
{"stats": cmd_stats, "add": cmd_add}[sys.argv[1]](sys.argv)
"""
BRANCHES = """
import sys, requests
if sys.argv[1] == "history": print(requests.get(URL).json())
else: requests.delete(URL)
"""


@pytest.mark.parametrize(
    "text, words, reads",
    [
        (STATS, "stats --days 7", True),
        (STATS, "stats 7", True),
        (BRANCHES, "history ACME-12", True),
        (BRANCHES, "history --project X", True),
        (BRANCHES, "history wipe", False),
        (BRANCHES, "history wipe_all", False),
        (GROUPS, "history ACME-12", False),
    ],
)
def test_a_name_like_history_excuses_all_but_a_sub_command(text, words, reads):
    files = [TextFile("scripts/acme.py", text)]
    assert only_reads(f"python scripts/acme.py {words}", files) is reads


@pytest.mark.parametrize(
    "flag, reads",
    [("--sync-token", True), ("--publish-date", True), ("--set-status", False)],
)
def test_a_flag_that_asks_about_a_thing_is_not_a_change(flag, reads):
    files = [TextFile("scripts/acme.py", "print('hi')\n")]
    assert only_reads(f"python scripts/acme.py list {flag} 5", files) is reads
