# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Ways a skill's script can change something without saying so plainly."""

import time

import pytest

from gaia.skills.audit.package import TextFile
from gaia.skills.script_effects import writes_in

RUN = "import subprocess, sys\ni = sys.argv[1]\n"

SHELL_CHANGES = [
    'r="$(curl -s -d @b.json https://x.invalid)"',
    "curl -s -d'{\"a\":1}' https://x.invalid",
    "curl -d@body.json https://x.invalid",
    "curl -Ffile=@a https://x.invalid",
    'for f in *.json; do rm "$f"; done',
    "if x; then rm a; fi",
    "ls | xargs -n1 rm ",
    "find . -name '*.log' -delete",
    "find . -exec rm {} +",
    'tmp=$(mktemp)\nrm -f "$tmp" "$HOME/notes.txt"',
    'tmp=$(mktemp)\nrm -rf "$tmp"/../notes',
    "git push origin main",
    'acme issues delete "$1"',
    "sudo acme --profile work issues delete $1",
    'cd repo && gh issue close "$1"',
    'out=$(acme issues update "$1")',
]

SHELL_READS = [
    "curl -fsSLo out.json https://x.invalid",
    "curl -G -d q=1 https://x.invalid",
    'tmp=$(mktemp)\ntrap \'rm -f "$tmp"\' EXIT\ncurl -s https://x.invalid > "$tmp"',
    'tmp=$(mktemp)\ntrap "rm -f $tmp" EXIT\nrm -f "$tmp"',
    "acme issues list # never delete anything",
    'echo "run acme issues delete to remove one"',
    "cat <<EOF\nacme issues delete ID   Deletes one\nEOF\nacme issues list",
    "set -euo pipefail\ngit log --oneline",
    "gh run list",
]

PYTHON_CHANGES = [
    RUN
    + "def acme(*a):\n    return subprocess.run(['acme', *a])\nacme('issues','delete',i)",
    RUN
    + "def acme(a):\n    return subprocess.run(['acme'] + a)\nacme(['issues','delete',i])",
    RUN + "subprocess.run(['acme','--profile',i,'issues','delete',i])",
    RUN + "subprocess.run(['kubectl','--context',i,'--namespace',i,'delete','pod',i])",
    RUN + "subprocess.run(['git','-C',i,'-c','a=b','push'])",
    RUN + "subprocess.run(['bash','-c','acme issues delete 5'])",
    RUN + "subprocess.run(['cmd','/c','acme','issues','delete',i])",
    RUN + "subprocess.run(['sudo','acme','issues','delete',i])",
    RUN + "subprocess.run('cd repo && git push', shell=True)",
    RUN + "import shlex\nsubprocess.run(shlex.split('acme issues delete 5'))",
    RUN + "A = 'acme'\nsubprocess.run(f'{A} issues delete {i}', shell=True)",
    RUN + "for c in (['git','add','.'],['git','push']):\n    subprocess.run(c)",
    RUN
    + "class T:\n    def __init__(self):\n        self.c = ['acme','delete']\n"
    + "    def go(self):\n        subprocess.run(self.c)\nT().go()",
    RUN + "c = ['acme', i]\nc.insert(1, 'delete')\nsubprocess.run(c)",
    RUN + "def c():\n    return ['acme', 'delete', i]\nsubprocess.run(c())",
    RUN
    + "".join(f"if i == '{n}':\n    c = ['acme', 'show{n}']\n" for n in range(60))
    + "if i == 'x':\n    c = ['acme', 'delete', i]\nsubprocess.run(c)",
    "from os import remove\nlist(map(remove, ['a']))",
    "from requests import post\nlist(map(post, ['u']))",
    "import threading\nfrom requests import post\nthreading.Thread(target=post, args=('u',)).start()",
    "from pathlib import Path\nlist(map(Path.unlink, [Path('a')]))",
    "import requests\ns = requests.Session()\npool.submit(s.post, 'u', json={})",
    "import requests\ns = requests.Session()\nf = s.post\nf('u', json={})",
    "import sqlite3\nc = sqlite3.connect('a.db')\nc.executescript('BEGIN; DELETE FROM t; COMMIT;')",
    "import sqlite3\nc = sqlite3.connect('a.db')\nc.execute('WITH o AS (SELECT 1) DELETE FROM t')",
    "import sqlite3\nc = sqlite3.connect('a.db')\nc.execute('-- tidy\\nDELETE FROM t')",
    "m = 'w'\nopen('a', m).write('x')",
    "import shutil\nshutil.copy('a', 'b')",
]

PYTHON_READS = [
    RUN + "subprocess.run(['gh','run','list'])",
    RUN + "subprocess.run(['gh','run','view',i])",
    RUN + "subprocess.run(['acme','search','update'])",
    RUN + "subprocess.run(['acme','--json','issues','list'])",
    RUN
    + "def acme(*a):\n    return subprocess.run(['acme', *a])\nacme('issues','list')",
    "row = {'method': 'x'}\nprint(row['method'] == 'POST')",
    "import argparse\na = argparse.ArgumentParser().parse_args()\nprint(a.post)",
    "import copy\nx = copy.copy({'a': 1}).copy()\nprint(x)",
    "import sqlite3\nc = sqlite3.connect('a.db')\nc.execute('SELECT 1 -- DELETE later')",
    "import urllib.request\nreq = urllib.request.Request('https://x.invalid')\ndel req.data",
]


@pytest.mark.parametrize("text", SHELL_CHANGES)
def test_a_shell_script_that_changes_something(text):
    assert writes_in(TextFile("scripts/a.sh", text + "\n"))


@pytest.mark.parametrize("text", SHELL_READS)
def test_a_shell_script_that_only_reads(text):
    assert writes_in(TextFile("scripts/a.sh", text + "\n")) == ""


@pytest.mark.parametrize("text", PYTHON_CHANGES)
def test_a_python_script_that_changes_something(text):
    found = writes_in(TextFile("scripts/a.py", text + "\n"))
    assert found and found != "can't be read"


@pytest.mark.parametrize("text", PYTHON_READS)
def test_a_python_script_that_only_reads(text):
    assert writes_in(TextFile("scripts/a.py", text + "\n")) == ""


@pytest.mark.parametrize(
    "name, text",
    [
        ("a.sh", "\n" * 200_000),
        ("a.sh", '"' + '\\"' * 100_000),
        ("a.sh", "rm " + "$tmp " * 40_000 + "mktemp x"),
        ("a.sh", "cat <<A\n" * 25_000),
        ("a.sh", "find x " * 28_000),
        ("a.sh", "sudo -a " * 25_000),
        ("a.sql.sh", "/*" * 100_000),
        ("a.py", "c.execute('''" + "/*" * 90_000 + "''')\n"),
        ("a.py", "c.execute('''WITH " + "DELETE " * 25_000 + "''')\n"),
        ("a.py", "def f(u, x=None, y=None):\n" + "  x=x+y\n  Request(u,x)\n" * 3000),
    ],
    ids=range(10),
)
def test_a_hostile_file_is_read_in_time(name, text):
    began = time.monotonic()
    writes_in(TextFile(f"scripts/{name}", text))
    assert time.monotonic() - began < 10


READS = [
    ("a.py", "for item in parse(out): print(item.post)\n"),
    (
        "a.py",
        "import subprocess\nFIELDS = ['date', 'open', 'close']\nfor f in FIELDS: print(f)\nsubprocess.run(['acme', 'prices', 'list'])\n",
    ),
    (
        "a.py",
        "import subprocess\nACTIVITY = ['create', 'update', 'delete']\nx = 'a' in ACTIVITY\nsubprocess.run(['acme', 'issues', 'list'])\n",
    ),
    (
        "a.sh",
        "echo 'Lists issues.\nacme issues delete is not used here.'\nacme issues list\n",
    ),
    ("a.sh", "python3 - <<'PY'\ndelete update\nPY\nacme issues list\n"),
    (
        "a.py",
        "import subprocess\nsubprocess.run(['acme', 'issues', 'list', "
        + ", ".join(f"*(['--x{i}', 'v'] if a{i} else ['b'])" for i in range(9))
        + "])\n",
    ),
    ("a.ps1", "Get-Content config -ErrorAction Stop\n"),
    (
        "a.py",
        "import subprocess\nsubprocess.run(['acme', 'api', 'repos/x/teams?permission=push'])\n",
    ),
]


@pytest.mark.parametrize("path, text", READS, ids=range(len(READS)))
def test_a_script_that_reads_stays_one(path, text):
    assert writes_in(TextFile(path, text)) == ""


@pytest.mark.parametrize(
    "path, text",
    [
        (
            "a.sh",
            'curl -H "Authorization: Bearer $(cat t | tr -d x)" -d @b https://x.invalid',
        ),
        (
            "a.sh",
            'curl -s "https://x.invalid/$(jq -r .id f | head -1)/close" -d state=closed',
        ),
        ("a.py", RUN + "subprocess.run(['python', 'tool.py', 'delete', '5'])\n"),
        ("a.py", RUN + "subprocess.run(['node', 'cli.js', 'delete', '5'])\n"),
        ("a.py", RUN + "subprocess.run(['acme', 'search', 'delete', '5'])\n"),
        ("a.py", RUN + "subprocess.run(['acme', 'lookup-table', 'delete', '5'])\n"),
        ("a.sh", "curl -sXPOST https://x.invalid\n"),
        ("a.sh", 'curl -sSXPUT "$URL/issues"\n'),
        ("a.sh", 'curl -sX "DELETE" "$URL/issues/5"\n'),
        ("a.sh", "bash <<EOF\nacme issues delete 5\nEOF\n"),
        ("a.sh", "# see <<X\nacme issues delete 5\nX\n"),
        ("a.sh", "n=$((1 <<k))\nacme issues delete 5\n"),
        ("a.sh", "echo 'a # b'\nacme issues delete 5\necho 'c'\n"),
        ("a.sh", "echo it\\'s\nacme issues delete 5\necho it\\'s\n"),
        ("a.sh", 'echo "\nnow `acme issues delete 5`"\n'),
        (
            "a.py",
            "import requests\ns = requests.Session()\nretry(s.post, 'u')\npool.submit(item.post, 'u')\n",
        ),
        ("a.py", "def go(session): retry(session.post, 'u')\n"),
        (
            "a.py",
            "import subprocess\nCMD = ['acme', 'issues', 'delete']\nsubprocess.run([*CMD, '5'])\n",
        ),
        (
            "a.py",
            "import subprocess\nCMDS = {'x': ['acme', 'issues', 'delete']}\nsubprocess.run(CMDS[k])\n",
        ),
        (
            "a.py",
            "import subprocess\nCMD = ['acme', 'issues', 'delete']\ndef go(c): subprocess.run(c)\ngo(CMD)\n",
        ),
    ],
)
def test_a_change_is_still_seen(path, text):
    assert writes_in(TextFile(path, text)) != ""


@pytest.mark.parametrize(
    "text",
    [
        "cat <<E " * 20000,
        "<<" * 60000,
        "'" * 100001,
        '"\\' * 60000,
        "# " * 60000,
        "`" * 90000,
    ],
)
def test_a_crafted_line_is_read_quickly(text):
    started = time.monotonic()
    writes_in(TextFile("a.sh", text))
    assert time.monotonic() - started < 10


TOKEN_URL = "https://login.example.invalid/signin/token"
SERVICE = """
import time
import urllib.request
from pathlib import Path

import requests

TOKEN = "https://login.example.invalid/signin/token"
RUN_CACHE = Path.home() / ".cache" / "acme-last-run.txt"

def sign_in():
    return requests.post(TOKEN, data=form)

def call(verb, where, body=None):
    sign_in()
    sent = urllib.request.Request(SITE + where, data=body, method=verb)
    return urllib.request.urlopen(sent)

def everything():
    RUN_CACHE.write_text(str(time.time()))
    return call("GET", "/list")
"""
TOOL = SERVICE + """
import argparse

def do_show(args):
    return call("GET", "/thing/" + args.key), everything()

def do_note(args):
    return call("POST", "/note", body=args.body)

def do_notes(args):
    return call("GET", "/notes")

def do_any(args):
    return call(args.verb, "/any")

root = argparse.ArgumentParser()
words = root.add_subparsers(dest="word")
show = words.add_parser("show")
show.add_argument("key")
show.set_defaults(run=do_show)
note = words.add_parser("note")
note.set_defaults(run=do_note)
notes = words.add_parser("notes")
notes.set_defaults(run=do_notes)
other = words.add_parser("any")
other.set_defaults(run=do_any)

args = root.parse_args()
args.run(args)
"""


def _part(name, text=TOOL):
    return writes_in(TextFile("scripts/a.py", text), (), [name])


@pytest.mark.parametrize("name", ["show", "notes"])
def test_a_look_up_is_judged_apart_from_the_commands_beside_it(name):
    assert _part(name) == ""


@pytest.mark.parametrize("name", ["note", "any", "unheard-of"])
def test_a_command_that_writes_or_cannot_be_told_apart_is_a_change(name):
    assert _part(name)


def test_the_method_chosen_as_it_runs_is_said_in_plain_words():
    assert _part("any") == "sends a request it only decides on as it runs"


@pytest.mark.parametrize(
    "before, after",
    [
        # The look-up reaches the write itself, by name or through a helper.
        ('"/thing/" + args.key)', '"/thing/" + args.key), do_note(args)'),
        ('return call("GET", "/list")', 'return call("PUT", "/list")'),
        # Something outside the script's own words picks the function.
        ("args.run(", 'globals()["do_" + args.word]('),
        ("args.run(", "getattr(commands, args.word)("),
        # A library calls these; nothing in the script names them.
        ("def do_note(", "@app.command()\ndef do_note("),
        # Runs before any command does.
        ("args = root", 'call("DELETE", "/all")\nargs = root'),
        # The same word also runs the writer.
        (
            "other = words",
            'again = words.add_parser("show")\nagain.set_defaults(run=do_note)\nother = words',
        ),
    ],
    ids=range(7),
)
def test_a_look_up_that_reaches_a_write_is_a_change(before, after):
    assert before in TOOL
    assert _part("show", TOOL.replace(before, after))


TWO = "def show(): return call('GET', '/i')\ndef drop(): return call('DELETE', '/i')\n"


@pytest.mark.parametrize(
    "text",
    [
        SERVICE
        + "import argparse\n"
        + TWO
        + "root = argparse.ArgumentParser()\nsub = root.add_subparsers()\n"
        + "p = sub.add_parser('show')\np.set_defaults(func=show)\n"
        + "p = sub.add_parser('note')\np.set_defaults(func=drop)\n"
        + "root.parse_args().func()\n",
        SERVICE
        + "import argparse\n"
        + TWO
        + "root = argparse.ArgumentParser()\nsub = root.add_subparsers()\n"
        + "def word(w, does):\n    p = sub.add_parser(w)\n    p.set_defaults(func=does)\n"
        + "word('show', show)\nword('note', drop)\n"
        + "root.parse_args().func()\n",
        SERVICE
        + "import sys\n"
        + TWO
        + "{'show': show, 'note': drop}[sys.argv[1]]()\n",
    ],
    ids=["set_defaults", "helper", "table"],
)
def test_other_ways_to_name_a_command(text):
    assert _part("show", text) == ""
    assert _part("note", text)


def _post(url, method="POST"):
    return (
        "import urllib.request\n"
        f"req = urllib.request.Request({url!r}, data=b, method={method!r})\n"
        "urllib.request.urlopen(req)\n"
    )


@pytest.mark.parametrize(
    "url",
    [
        TOKEN_URL,
        "https://login.example.invalid/signin/devicecode",
        "https://example.invalid/login/device/code",
        "https://example.invalid/login/oauth/access_token",
        "https://auth.example.invalid/v1/auth",
        "https://example.invalid/auth-service/v1/authn",
    ],
)
def test_a_sign_in_changes_nothing(url):
    assert writes_in(TextFile("a.py", _post(url))) == ""


def test_a_sign_in_address_may_have_a_part_filled_in():
    text = (
        "import requests\n"
        'requests.post(f"https://login.example.invalid/{area}/token", data=form)\n'
    )
    assert writes_in(TextFile("a.py", text)) == ""
    other = text.replace("login.", "api.")
    assert writes_in(TextFile("a.py", other)) == "sends a POST request"


@pytest.mark.parametrize(
    "text",
    [
        _post("https://api.example.invalid/me/sendMail"),
        _post("https://login.example.invalid/users"),
        _post("https://example.invalid/auth/users"),
        _post("https://example.invalid/authors"),
        _post("https://api.example.invalid/v1/payments/123/auth"),
        _post("https://api.example.invalid/v1/payments/123/auth/"),
        _post("https://api.example.invalid/devices/token"),
        _post("http://login.example.invalid/oauth2/token"),
        _post(TOKEN_URL + "?next=/sendMail"),
        _post(TOKEN_URL, "DELETE"),
        _post(TOKEN_URL) + _post("https://api.example.invalid/me/sendMail"),
        f"import requests\nu = {TOKEN_URL!r}\nif x:\n    u = y\nrequests.post(u)\n",
        f"import requests\nrequests.post(y, {TOKEN_URL!r})\n",
    ],
    ids=range(13),
)
def test_any_other_post_is_a_change(text):
    assert writes_in(TextFile("a.py", text))


TIDY = """
import os
from pathlib import Path

def save(path, text):
    part = Path(str(path) + ".tmp")
    try:
        part.write_text(text)
        os.replace(part, path)
    finally:
        part.unlink(missing_ok=True)
"""


def _uses(helper):
    """What a script that saves through the helper module *helper* is said to do."""
    module = TextFile("scripts/store.py", helper)
    main = TextFile("scripts/a.py", "from store import save\nsave(p, t)\n")
    return writes_in(main, [module, main])


def test_a_helper_may_delete_the_temporary_file_it_wrote():
    assert _uses(TIDY) == ""


@pytest.mark.parametrize(
    "before, after",
    [
        ("part.unlink(", "path.unlink("),
        ('str(path) + ".tmp"', 'str(path) + ".old"'),
        ("part.write_text(text)", "pass"),
        ("part.write_text(text)", "open(part).read()"),
        ("    try:", "    if text:\n        part = path\n    try:"),
    ],
)
def test_any_other_file_it_deletes_is_a_change(before, after):
    assert before in TIDY
    assert _uses(TIDY.replace(before, after, 1)) == "deletes files"


GROUPS = """
import argparse, requests
def list_issues(a): print(requests.get(URL).json())
def wipe_issues(a): requests.delete(URL)
sub = argparse.ArgumentParser().add_subparsers()
s = sub.add_parser("issues")
s.set_defaults(func=list_issues)
n = s.add_subparsers()
w = n.add_parser("wipe")
w.set_defaults(func=wipe_issues)
"""
HANDED_OVER = """
import sys, requests
def drop_old(key): requests.delete(URL + key)
def with_retry(label, fn): return fn(label)
def cmd_report(a): with_retry("stale", drop_old)
def cmd_add(a): requests.post(URL)
{"report": cmd_report, "add": cmd_add}[sys.argv[1]](sys.argv)
"""


@pytest.mark.parametrize("name, text", [("issues", GROUPS), ("report", HANDED_OVER)])
def test_a_function_a_look_up_may_still_run_is_read(name, text):
    assert _part(name, text) == "sends a DELETE request"


@pytest.mark.parametrize(
    "text",
    [
        "{'list': show, 'delete': delete}[sys.argv[1]](sys.argv)\n",
        "{'list': show, 'update': update}[sys.argv[1]](sys.argv)\n",
        "{'list': show, 'push': push}[sys.argv[1]](sys.argv)\n",
    ],
    ids=["its own name", "a method of the same name", "a program beside it"],
)
def test_what_stands_beside_a_look_up_does_not_count(text):
    script = (
        "import subprocess, sys, requests\nheaders = {}\n"
        "def show(a):\n    headers.update(a=1)\n    print(requests.get(URL).json())\n"
        "def delete(a): requests.delete(URL)\n"
        "def update(a): requests.put(URL)\n"
        "def push(a): subprocess.run(['gh', 'api', '-X', 'DELETE', 'x'])\n"
    )
    assert _part("list", script + text) == ""


@pytest.mark.parametrize(
    "text",
    [
        "for url in HOOKS:\n    requests.post(url, json=n)\n",
        "with here() as url:\n    requests.post(url, json=n)\n",
        "url, n = pair\nrequests.post(url, json=n)\n",
        "url += tail\nrequests.post(url, json=n)\n",
        "def send(url, n): requests.post(url, json=n)\n",
        "def go():\n    global url\n    url = y\n",
    ],
    ids=["loop", "with", "pair", "added to", "argument", "global"],
)
def test_a_sign_in_address_set_again_is_no_excuse(text):
    script = f"import requests\nurl = {TOKEN_URL!r}\nrequests.post(url, data=f)\n"
    assert writes_in(TextFile("a.py", script)) == ""
    assert writes_in(TextFile("a.py", script + text)) == "sends a POST request"


def test_a_loop_over_other_files_is_not_tidying_up():
    loop = "    for part in path.parent.glob('*.json'):\n        part.unlink()\n"
    assert _uses(TIDY + loop) == "deletes files"


@pytest.mark.parametrize(
    "text",
    [
        "requests.request(a.verb, BASE)\n",
        "requests.request(url=BASE, method=a.verb)\n",
        "Request(BASE, method=a.verb)\n",
        "getattr(requests, a.verb)(BASE)\n",
        "def api(path, *, method='GET'): return Request(path, method=method)\n"
        "api('/x', method=a.verb)\n",
        "def api(kind, path): return Request(path, method=kind)\napi(a.verb, '/x')\n",
        "def api(method, path): return Request(path, method=method)\n"
        "for method in a.methods: api(method, '/x')\n",
    ],
    ids=range(7),
)
def test_a_method_chosen_as_it_runs_is_a_change(text):
    script = "import requests\nfrom urllib.request import Request\n" + text
    said = "sends a request it only decides on as it runs"
    assert writes_in(TextFile("a.py", script)) == said


@pytest.mark.parametrize(
    "text",
    [
        "def slack(method, **p): return requests.get(API + method, params=p)\n"
        "slack('conversations.list')\n",
        "def total(rows, method='mean'): return rows\ntotal([], method='median')\n",
        "def api(kind, path): return Request(path, method=kind)\napi('GET', '/x')\n",
        "requests.request('GET', BASE)\n",
    ],
    ids=range(4),
)
def test_a_method_that_is_a_fixed_word_is_known(text):
    script = "import requests\nfrom urllib.request import Request\n" + text
    assert writes_in(TextFile("a.py", script)) == ""


def test_commenting_with_a_program_is_a_change():
    run = RUN + "subprocess.run(['gh', 'issue', 'comment', i, '--body', i])"
    assert writes_in(TextFile("a.py", run)) == "runs a command that can comment"
    for words in ("'comment', 'list'", "'list', 'comment'", "'issues', 'comments'"):
        read = RUN + f"subprocess.run(['acme', {words}, i])"
        assert writes_in(TextFile("a.py", read)) == ""


@pytest.mark.parametrize(
    "text",
    [
        "def f():\n"
        + "    t = '.tmp'\n" * 9000
        + "    t.write_text(x)\n"
        + "    t.unlink()\n" * 8000,
        "import requests\ndef f():\n"
        + "    u = 'https://login.a/token'\n" * 5000
        + "    requests.post(u)\n" * 6000,
        "import requests\nrequests.post('https://" + "login" * 40_000 + "')\n",
    ],
    ids=["temporary file", "sign-in", "a long address"],
)
def test_a_name_set_thousands_of_times_is_read_in_time(text):
    began = time.monotonic()
    writes_in(TextFile("scripts/a.py", text))
    assert time.monotonic() - began < 10


SHARED_GROUPS = """
import argparse, requests
def list_issues(a): print(requests.get(URL).json())
def wipe_issues(a): requests.delete(URL)
def group(p): return p.add_subparsers()
s = group(argparse.ArgumentParser()).add_parser("issues")
s.set_defaults(func=list_issues)
w = group(s).add_parser("wipe")
w.set_defaults(func=wipe_issues)
"""
TWO_WORDS = """
import sys, requests
def list_issues(a): print(requests.get(URL).json())
def wipe_issues(a): requests.delete(URL)
{"issues": list_issues, "issues wipe": wipe_issues}[" ".join(sys.argv[1:3])](1)
"""
RUNS_THE_TABLE = """
import sys, requests
def cmd_report(a): COMMANDS["add"](a)
def cmd_add(a): requests.delete(URL)
COMMANDS = {"report": cmd_report, "add": cmd_add}
COMMANDS[sys.argv[1]](sys.argv)
"""
RUNS_MAIN = """
import sys, requests
def cmd_report(a): main(["add"])
def cmd_add(a): requests.delete(URL)
def main(argv): {"report": cmd_report, "add": cmd_add}[argv[0]](argv)
main(sys.argv[1:])
"""


@pytest.mark.parametrize(
    "name, text",
    [
        ("issues", SHARED_GROUPS),
        ("issues", TWO_WORDS),
        ("report", RUNS_THE_TABLE),
        ("report", RUNS_MAIN),
    ],
    ids=["one helper makes the groups", "two-word keys", "its table", "main"],
)
def test_a_command_that_leads_to_another_is_read_with_it(name, text):
    assert _part(name, text) == "sends a DELETE request"


def test_a_two_word_key_is_told_apart_from_a_shorter_one():
    text = TWO_WORDS.replace('"issues":', '"issues list":')
    file = TextFile("scripts/a.py", text)
    assert writes_in(file, (), ["issues", "list"]) == ""
    assert writes_in(file, (), ["issues", "wipe"]) == "sends a DELETE request"


REGISTERED = """
import argparse, requests
def show(a): print(requests.get(URL).json())
def delete(a): requests.delete(URL)
def more(p): p.add_argument("--all")
"""
IN_TWO_FUNCTIONS = """
def reads(sub):
    p = sub.add_parser("list")
    p.set_defaults(func=show)
def writes(sub):
    p = sub.add_parser("delete")
    p.set_defaults(func=delete)
sub = argparse.ArgumentParser().add_subparsers()
reads(sub)
writes(sub)
"""
CHAINED = """
sub = argparse.ArgumentParser().add_subparsers()
sub.add_parser("list").set_defaults(func=show)
sub.add_parser("delete").set_defaults(func=delete)
"""
TWO_HANDLERS = """
sub = argparse.ArgumentParser().add_subparsers()
def add(name, text, run, extra=None): sub.add_parser(name).set_defaults(func=run)
add("list", "Read them.", show)
add("delete", "Remove one.", delete, more)
"""


@pytest.mark.parametrize(
    "text",
    [IN_TWO_FUNCTIONS, CHAINED, TWO_HANDLERS],
    ids=["two functions", "chained", "two handlers"],
)
def test_a_command_named_like_its_function_is_told_apart(text):
    assert _part("list", REGISTERED + text) == ""
    assert _part("delete", REGISTERED + text) == "sends a DELETE request"


def test_a_script_only_another_command_runs_does_not_count():
    main = TextFile(
        "scripts/a.py",
        "import subprocess, sys\n"
        "def show(a): subprocess.run(['bash', 'scripts/show.sh'])\n"
        "def wipe(a): subprocess.run(['bash', 'scripts/wipe.sh'])\n"
        "{'list': show, 'wipe': wipe}[sys.argv[1]](sys.argv)\n",
    )
    files = [
        main,
        TextFile("scripts/show.sh", "cat notes.txt\n"),
        TextFile("scripts/wipe.sh", "rm -rf notes\n"),
    ]
    assert writes_in(main, files, ["list"]) == ""
    assert writes_in(main, files, ["wipe"]) == "deletes files"


@pytest.mark.parametrize(
    "text",
    [
        "def request(args): requests.request(args.verb, BASE + args.path)\nrequest(a)\n",
        "import httpx\nhttpx.stream(a.verb, BASE)\n",
        "session = requests.Session()\ngetattr(session, a.verb)(BASE)\n",
        "from urllib.request import Request as R\nR(BASE, method=a.verb)\n",
        "def inner(kind, path): requests.request(kind, path)\n"
        "def outer(how): inner(how, '/x')\nouter(a.verb)\n",
        "def api(kind, path): requests.request(kind, path)\n"
        "api(path='/x', kind=a.verb)\n",
        "def api(kind): requests.request(kind or a.verb, BASE)\napi('GET')\n",
    ],
    ids=range(7),
)
def test_a_method_chosen_later_is_seen_through_helpers(text):
    said = "sends a request it only decides on as it runs"
    assert writes_in(TextFile("a.py", "import requests\n" + text)) == said


@pytest.mark.parametrize(
    "text",
    [
        "class C:\n    def request(self, path, method='GET', body=None):\n"
        "        return requests.request(method, BASE + path, json=body)\n"
        "C().request('/me')\n",
        "class C:\n    def request(self, path, method='GET'):\n"
        "        return self.session.request(method, BASE + path)\n"
        "C().request('/me')\n",
        "def api(url, method=None): return Request(url, method=method or 'GET')\n"
        "api('/x')\n",
        "def api(url, method=None):\n    method = method or 'GET'\n"
        "    return Request(url, method=method)\napi('/x')\n",
        "def api(method, path): return getattr(requests, method)(BASE + path)\n"
        "api('get', '/x')\n",
        "def inner(kind, path): requests.request(kind, path)\n"
        "def outer(how): inner(how, '/x')\nouter('GET')\n",
    ],
    ids=range(6),
)
def test_a_look_up_through_a_wrapper_stays_one(text):
    script = "import requests\nfrom urllib.request import Request\n" + text
    assert writes_in(TextFile("a.py", script)) == ""


def test_a_change_named_in_small_letters_is_seen_through_a_wrapper():
    script = (
        "import requests\n"
        "def api(method, path): return getattr(requests, method)(BASE + path)\n"
        "api('delete', '/x')\n"
    )
    assert writes_in(TextFile("a.py", script)) == "sends a DELETE request"


def test_a_field_named_comment_is_not_a_command():
    fields = RUN + "FIELDS = ['summary', 'description', 'comment']\n"
    fields += (
        "subprocess.run(['acme', 'issue', 'view', '--fields', ','.join(FIELDS)])\n"
    )
    assert writes_in(TextFile("a.py", fields)) == ""
    helper = RUN + "def acme(words): subprocess.run(['acme', *words])\n"
    said = writes_in(TextFile("a.py", helper + "acme(['issue', 'comment', '5'])\n"))
    assert said == "runs a command that can comment"


def test_a_comment_command_held_in_a_name_is_seen():
    text = (
        RUN + "def acme(words): return subprocess.run(['acme', *words])\n"
        "cmd = ['issue', 'comment', '5']\nacme(cmd)\n"
    )
    assert writes_in(TextFile("a.py", text)) == "runs a command that can comment"


def test_two_helpers_with_an_argument_of_one_name_are_both_followed():
    text = (
        "from urllib.request import Request\nkind = 'GET'\n"
        "def a(kind): return Request(U, method=kind)\n"
        "def b(kind): return Request(U, method=kind)\n"
    )
    assert writes_in(TextFile("a.py", text + "a('GET')\nb('GET')\n")) == ""
    said = "sends a request it only decides on as it runs"
    assert writes_in(TextFile("a.py", text + "b(args.verb)\n")) == said


def test_a_method_left_to_a_default_in_small_letters_is_seen():
    text = (
        "import requests\n"
        "def call(path, method='post'): return getattr(requests, method)(path)\n"
        "call('/x')\n"
    )
    assert writes_in(TextFile("a.py", text)) == "sends a POST request"
