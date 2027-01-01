# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""What a credential looks like in text, and how to mask it.

One copy of the token shapes and URL patterns that failure records, memory
and tool output all mask, so a shape added here is masked everywhere.
"""

import functools
import os
import re
from typing import Any, Callable, List, Optional, Tuple

REDACTED = "[redacted]"

#: Tokens a provider issues with a fixed prefix; each pattern spans the token.
#: Compile with ``re.IGNORECASE``. A prefix glued to a word or a ``-`` is part
#: of a name (``task-sk-…``), not a token.
TOKEN_SHAPES: Tuple[str, ...] = (
    r"(?<![\w-])sk-ant-[a-zA-Z0-9_-]{10,}",  # Anthropic API key
    r"(?<![\w-])sk-[a-zA-Z0-9_-]{20,}",  # OpenAI-style API key
    r"(?<![\w-])gh[pousr]_[a-zA-Z0-9]{20,}",  # GitHub token (ghp_/gho_/ghu_/ghs_/ghr_)
    r"(?<![\w-])github_pat_[a-zA-Z0-9_]{20,}",  # GitHub fine-grained PAT
    r"(?<![\w-])AKIA[0-9A-Z]{16}\b",  # AWS access key id
    r"(?<![\w-])AIza[0-9A-Za-z_-]{20,}",  # Google API key
    r"(?<![\w-])xox[baprs]-[a-zA-Z0-9-]{10,}",  # Slack token
    r"(?<![\w-])glpat-[a-zA-Z0-9_-]{20,}",  # GitLab PAT
)

#: The userinfo of a URL (``https://user:token@host``): between ``://`` and
#: the ``@`` before the host. scp-style ``git@host:repo`` and email addresses
#: have no ``://`` and are left alone.
URL_USERINFO = r"""(?<=://)[^/\s@?#]+(?:@[^/\s@?#,"'<>]*)*(?=@)"""

#: A query parameter whose value is a credential: ``?access_token=…``.
_SECRET_QUERY_NAME = (
    r"([?&](?:access_token|private_token|token|api_key|apikey|key|secret"
    r"|password|passwd|auth|sig|signature)=)"
)
_URL_SECRET_QUERY = re.compile(_SECRET_QUERY_NAME + r"[^&\s#\"'<>]+", re.IGNORECASE)

_TOKENS = tuple(re.compile(p, re.IGNORECASE) for p in TOKEN_SHAPES)
_USERINFO = re.compile(URL_USERINFO)


def redact_credentials(text: str) -> str:
    """*text* with URL userinfo, secret query values, known tokens and private keys masked."""
    if not text:
        return text
    text = _USERINFO.sub(REDACTED, text)
    text = _URL_SECRET_QUERY.sub(lambda m: m.group(1) + REDACTED, text)
    for pattern in _TOKENS:
        text = pattern.sub(REDACTED, text)
    return mask_private_keys(text)


#: What replaces a PEM private-key block.
REDACTED_PRIVATE_KEY = "[redacted private key]"

_PEM_BEGIN = "-----BEGIN "
_PEM_KEY_TAIL = "PRIVATE KEY-----"
#: The longest BEGIN line accepted, from its first dash to its last.
_PEM_HEADER_MAX = 80


def private_key_spans(text: str) -> List[Tuple[int, int]]:
    """``(start, end)`` of each PEM private key in *text*, BEGIN line to END line.

    A block cut short (no END line) runs to the end of *text*. Certificates
    and public keys are not included.
    """
    spans: List[Tuple[int, int]] = []
    if not text or _PEM_BEGIN not in text:
        return spans
    at = 0
    while (at := text.find(_PEM_BEGIN, at)) >= 0:
        dashes = text.find("-----", at + len(_PEM_BEGIN))
        if dashes < 0:
            break
        head_end = dashes + 5
        header = text[at:head_end]
        if (
            len(header) > _PEM_HEADER_MAX
            or len(header) < len(_PEM_BEGIN) + len(_PEM_KEY_TAIL)
            or not header.endswith(_PEM_KEY_TAIL)
        ):
            at += len(_PEM_BEGIN)
            continue
        end = len(text)
        footer = text.find("-----END ", head_end)
        if footer >= 0:
            close = text.find("-----", footer + 9)
            if close >= 0:
                end = close + 5
        spans.append((at, end))
        at = end
    return spans


def mask_private_keys(text: str, marker: str = REDACTED_PRIVATE_KEY) -> str:
    """*text* with each span from :func:`private_key_spans` replaced by *marker*."""
    out = []
    kept = 0
    for start, end in private_key_spans(text):
        out.append(text[kept:start])
        out.append(marker)
        kept = end
    if not out:
        return text
    out.append(text[kept:])
    return "".join(out)


def redact_url_userinfo(url: Optional[str]) -> Optional[str]:
    """*url* with its ``user:password@`` part shown as ``***@``, for messages and logs."""
    if not url:
        return url
    text = str(url)
    scheme = text.find("://")
    if scheme < 0:
        return text
    start = scheme + 3
    ends = [i for i in (text.find(c, start) for c in "/?#") if i >= 0]
    at = text.rfind("@", start, min(ends, default=len(text)))
    if at < 0:
        return text
    return text[:start] + "***" + text[at:]


#: What replaces a line that came from a credential file.
HIDDEN_LINE = "[credential file content hidden]"

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
#: Where a ``file:line`` prefix can end: a match, a context line, ``grep -Z``.
_PREFIX_ENDS = ":-\x00"
_SEPARATORS = "/\\:"
#: How far into a line a file-name prefix is looked for.
_PREFIX_SPAN = 4096


@functools.lru_cache(maxsize=1)
def _credential_names() -> Tuple[frozenset, frozenset, Any, Any]:
    """The refused names and extensions, a pattern for either, and one for a prefix.

    The prefix pattern finds a name or extension right before ``:``, ``-``,
    NUL or a colour code: where a search's file-name prefix ends.
    """
    from gaia import security

    names = frozenset(n.lower() for n in security.SENSITIVE_FILE_NAMES)
    extensions = frozenset(e.lower() for e in security.SENSITIVE_EXTENSIONS)
    words = sorted(names | extensions, key=len, reverse=True)
    alternation = "|".join(re.escape(w) for w in words)
    needle = re.compile(alternation, re.IGNORECASE)
    prefix = re.compile(f"(?:{alternation})(?=[:\\-\x00\x1b])", re.IGNORECASE)
    return names, extensions, needle, prefix


def mask_credential_file_lines(text: str) -> str:
    """*text* with every line a search printed from a credential file hidden.

    ``grep -rn``, ``findstr /s`` and ``Select-String`` put the file name in
    front of each line (``./.env:3:KEY=...``). A line whose prefix names a
    credential file keeps the prefix and loses the rest, so a search of a
    folder holding ``.env`` still runs without printing what is in it.
    """
    if not text:
        return text
    names, extensions, needle, prefix = _credential_names()
    lowered = text.lower()
    # Substring checks first: far cheaper than the pattern over all of *text*.
    if not any(word in lowered for word in names | extensions):
        return text
    if not prefix.search(text):
        return text
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if not prefix.search(line):
            continue
        prefix_end = _credential_prefix_end(line, names, extensions, needle)
        if prefix_end is not None:
            ending = line[len(line.rstrip("\r\n")) :]
            lines[index] = line[:prefix_end] + HIDDEN_LINE + ending
    return "".join(lines)


def _credential_prefix_end(
    line: str, names: frozenset, extensions: frozenset, needle: Any
) -> Optional[int]:
    """Where a ``file:`` prefix naming a credential file ends in *line*, or None."""
    coloured = "\x1b" in line
    plain = _ANSI.sub("", line[: _PREFIX_SPAN * 4]) if coloured else line
    # Select-String marks a match line with '> ' and indents context lines.
    start = len(plain) - len(plain.lstrip(" >"))
    name_start = scanned = start
    for match in needle.finditer(plain, start, start + _PREFIX_SPAN):
        end = match.end()
        if end >= len(plain) or plain[end] not in _PREFIX_ENDS:
            continue
        # The name is what follows the last folder separator (or ':') so far.
        for separator in _SEPARATORS:
            found = plain.rfind(separator, scanned, match.start())
            if found >= name_start:
                name_start = found + 1
        scanned = match.start()
        name = plain[name_start:end].lower()
        if name in names or os.path.splitext(name)[1] in extensions:
            # Colour codes move the offsets, so a coloured line goes whole.
            return 0 if coloured else end + 1
    return None


def _map_strings(value: Any, mask: Callable[[str], str]) -> Any:
    """*value* with *mask* applied to every string in it, however deeply nested."""
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, dict):
        return {key: _map_strings(item, mask) for key, item in value.items()}
    if isinstance(value, list):
        return [_map_strings(item, mask) for item in value]
    if isinstance(value, tuple):
        return tuple(_map_strings(item, mask) for item in value)
    return value


def redact_credentials_in(value: Any) -> Any:
    """*value* with :func:`redact_credentials` applied to every string in it."""
    return _map_strings(value, redact_credentials)


def _mask_command_output(text: str) -> str:
    return redact_credentials(mask_credential_file_lines(text))


def redact_tool_output(value: Any) -> Any:
    """*value* with tokens masked and credential-file lines hidden, everywhere in it."""
    return _map_strings(value, _mask_command_output)


#: A query value is a secret only at this length; ``?key=abc`` is a placeholder.
_MIN_QUERY_SECRET = 8

#: Placeholder passwords and values that documentation uses in place of a secret.
_PLACEHOLDER_WORDS = frozenset(
    {
        "password",
        "passwd",
        "pass",
        "pwd",
        "secret",
        "token",
        "changeme",
        "example",
        "mypassword",
        "yourpassword",
    }
)
#: A stand-in only when the WHOLE value has this form; a secret may contain
#: ``$``, ``%`` or braces.
_PLACEHOLDER_SHAPE = re.compile(
    r"^(?:"
    r"\{\{?[^{}]*\}\}?"  # {name}, {{ name }}
    r"|\$\{(?:[A-Z_][A-Z0-9_]*|[a-z][A-Za-z0-9]*)\}"  # ${NAME}, ${apiKey}
    r"|\$[A-Z_][A-Z0-9_]*"  # $NAME
    r"|%\([^()]*\)[sd]"  # %(name)s
    r"|<[^<>]*>"  # <token>
    r"|(?:YOUR|MY)_[A-Z0-9_]+"  # YOUR_TOKEN, YOUR_TOKEN_HERE
    r"|[A-Z0-9_]+_HERE"  # TOKEN_HERE
    r"|x+|X+|\*+|\.+"
    r")$"
)

#: A query value in file text also ends where code closes the string or call.
_FILE_SECRET_QUERY = re.compile(_SECRET_QUERY_NAME + r"[^&\s#\"'`<>()]+", re.IGNORECASE)

#: A run of key-like characters a generated token has and a hyphenated name lacks.
_RANDOM_RUN = re.compile(r"[A-Za-z0-9_]{16,}")


def _placeholder(value: str) -> bool:
    """True when *value* is a template or a stand-in, not a real secret."""
    return (
        not value
        or value.lower() in _PLACEHOLDER_WORDS
        or bool(_PLACEHOLDER_SHAPE.match(value))
    )


def _looks_generated(text: str) -> bool:
    """True when *text* holds a long run of letters mixed with digits."""
    return any(
        any(c.isdigit() for c in run) and any(c.isalpha() for c in run)
        for run in _RANDOM_RUN.findall(text)
    )


def _mask_file_userinfo(match: "re.Match[str]") -> str:
    user, colon, password = match.group(0).partition(":")
    if user and colon and not _placeholder(password):
        return REDACTED
    if not colon and len(user) >= 20 and _looks_generated(user):
        return REDACTED  # a token used as the user name
    return match.group(0)


def _mask_file_query(match: "re.Match[str]") -> str:
    value = match.group(0)[len(match.group(1)) :]
    if len(value) < _MIN_QUERY_SECRET or _placeholder(value):
        return match.group(0)
    return match.group(1) + REDACTED


def _mask_file_token(match: "re.Match[str]") -> str:
    token = match.group(0)
    # Only the bare "sk-" prefix collides with ordinary hyphenated names.
    if token[:3].lower() == "sk-" and not _looks_generated(token):
        return token
    return REDACTED


def redact_file_text(text: str) -> str:
    """*text* read out of a file, with its real credentials masked.

    Stricter than :func:`redact_credentials`, because a file is full of
    things shaped like a secret that aren't: ``git@`` and ``postgres@`` URLs,
    ``?key={api_key}`` templates, ``sk-learn-...`` names. Masking those would
    hide the file's own text and block edits to it.
    """
    if not text:
        return text
    text = _USERINFO.sub(_mask_file_userinfo, text)
    text = _FILE_SECRET_QUERY.sub(_mask_file_query, text)
    for pattern in _TOKENS:
        text = pattern.sub(_mask_file_token, text)
    return mask_private_keys(text)


_CONFIG_LINE = re.compile(r"([^\r\n]*)(\r\n|\n|\r|\Z)")

#: The start of a setting: comment marks, "- ", "export"/"set", then its name.
_CONFIG_NAME = re.compile(
    r"\ufeff?[ \t]*([#;!][#;! \t]*)?(?:-[ \t]+)?(?:(?:export|set)[ \t]+(?=[^ \t=:]))?"
    r"[\"']?([\w.\-\[\]/]+)[\"']?",
    re.IGNORECASE,
)

_COMMENT_MARK = re.compile(r"\ufeff?[ \t]*([#;!](?:[ \t]*[#;!])*)")

_COMMENTED_ITEM = re.compile(r"\ufeff?[ \t]*[#;!][#;! \t]*(?:-[ \t]+)+")

#: A flag in a command line, such as ``--db-password`` or ``-token``.
_FLAG = re.compile(r"(?<![\w\-])--?([A-Za-z][\w.\-]*)", re.ASCII)
#: How far to look back for the list a flag is in, and down for its value.
_FLAG_LOOK_BACK = 1024
_FLAG_ROWS = 100
#: Between a flag and its value: spaces, a comma, or a line that goes on.
_FLAG_GAP = re.compile(r"[ \t]*(,?)[ \t]*(?:\\(?:\r\n|\n|\r)[#;! \t]*)?")
#: A quoted item, a quote that never closes (group 1), or a bracket.
_LIST_PART = re.compile(
    r"(?:(?<=[ \t\[,])|^)(?:\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|([\"']))|[\[\]]"
)
_FLAG_TEMPLATE = re.compile(
    r"(?:\$?\{\{[^{}]*\}\}|\$?\{[^{}]*\}|\$\([^()]*\)|%\([^()]*\)[sd]|<[^<>]*>)"
    r"(?=[ \t,;\"'`\])}]|$)"
)
_NAMED_TEMPLATE = re.compile(r"\$?\{\{[^{}\"']*\}\}")
#: What follows a flag in a sentence: "use --password to set it".
_SENTENCE_WORDS = frozenset(
    "a an and are as at but by can flag for from has if in instead is isn't it must "
    "not of option or parameter so that the then to was when which will with".split()
)
_FLAG_WORD = re.compile(r"(?:[^ \t\"'`]|[\"'`](?![ \t,;\])}]|$))*")
_FLOW_WORD = re.compile(r"[^ \t,\]]*")
_LIST_ITEM_END = re.compile(r"(?:^|[ \t#;!])-[ \t]+[\"']?$")
_ITEM_MARK = re.compile(r"[ \t]*([#;!][#;! \t]*)?(-[ \t]+)?")
_ITEM_TEXT = re.compile(r"(?:[^ \t]|[ \t]+(?![ \t#]|$))*")
_LINE_BREAK = re.compile(r"\r\n|\n|\r")
_WORD = re.compile(r"[^ \t]*")
_LINE_REST = re.compile(r"[^\r\n]*")

#: The rest of a name of up to four words, such as "Admin Password =".
_MORE_WORDS = re.compile(r"((?:[ \t]+[\w.\-\[\]/]+){1,3})[\"']?[ \t]*[:=][ \t]*")

_INLINE_NAME = r"([\w.\-\[\]/]+(?:[ \t]+[\w.\-\[\]/]+){0,3})"

#: ``name: value`` inside a line: an inline table, or "Server=x;Password=y".
#: After a space or "=" only ``name=value`` counts, since prose holds colons.
_INLINE_SETTING = re.compile(
    r"(?:[{,;\"'][ \t]*[\"']?" + _INLINE_NAME + r"[\"']?[ \t]*[:=]"
    r"|(?:=[ \t]*|(?<![ \t])[ \t]+)" + _INLINE_NAME + r"[ \t]*=)[ \t]*"
)
_VALUE_BREAK = re.compile(r"[,;}]")
#: One word only: in "password=a,b host=c" the value is "a,b".
_COMMA_SETTING = re.compile(r",[ \t]*[\"']?[\w.\-\[\]/]+[\"']?[ \t]*[:=]")
#: Where a value after a space or "=" ends: the next ``name=``.
_SPACED_END = re.compile(r"(?<![ \t,;])[ \t,;]+[\w.\-\[\]/]+[ \t]*=")
_SPACED_TEMPLATE = re.compile(
    r"(?:\$\{[^} \t,;\"']*\}|\$[A-Z_][A-Z0-9_]*|\{\{[^{}]*\}\}|\{[^{}]*\}|<[^<>]*>)"
    r"(?=[ \t,;\"'}]|$)"
)
_LINE_END = re.compile(r"[ \t]*$")
#: What can follow a complete inline value.
_VALUE_ENDED = re.compile(r"[ \t]*(?:$|[,;}\])#])")
_ESCAPED_QUOTE = re.compile(r"\\+[\"']")
_QUOTE = re.compile(r"\\.|[\"']")
_INLINE_WORD = re.compile(r"[\"']?([\w.\-]+)")

#: What can quote a value; .env files also allow backticks.
_VALUE_QUOTES = ('"', "'", "`")

#: A TOML or INI section heading such as ``[app:tokens]`` or ``[a."b.c"]``. Only
#: quoted parts, or a comma, make a list.
_CONFIG_SECTION = re.compile(
    r"[ \t]*\[+((?:[\w\x80-\U0010ffff./\\:\-@* \t]|(?<=[\w\x80-\U0010ffff])'"
    r"|\"(?:[^\"\\]|\\.)*\"|(?<![\w\x80-\U0010ffff])'[^']*')+)\]+[ \t]*(?:[#;].*)?$"
)
_HEADING_BREAK = re.compile(r"[ \t:\"']")
_QUOTED_PARTS = re.compile(r"(?:[ \t]|\"(?:[^\"\\]|\\.)*\"|'[^']*')*$")
#: What comes before a setting's name in a list: ``- password: x``.
_ITEM_START = re.compile(r"[ \t]*(?:-[ \t]+)*")
#: A line below a name that is a setting of its own, not more of a value.
_CHILD_SETTING = re.compile(
    r"(?:-[ \t]+)?[^ \t:=]+[ \t]*(?::(?:[ \t]|$)|=[ \t]*[^= \t])"
)

_SECRET_NAME = re.compile(
    r"(?:password|passwd|passphrase|pwd|secret|token|credential|requirepass|masterauth"
    r"|(?:api|access|account|auth|private|secret|encryption|signing|shared)[_.\- \t]*key"
    r"|(?:^|[^a-z])pass)s?$",
    re.IGNORECASE,
)

#: Values that switch a setting on or off, or leave it empty.
_CONFIG_SWITCHES = frozenset(
    {"true", "false", "yes", "no", "on", "off", "none", "null", "~", "read", "write"}
)


def _secret_name(name: str) -> bool:
    return bool(_SECRET_NAME.search(name)) or name.endswith("Pass")


def _secret_group(name: str) -> bool:
    """True for a plural such as ``api_keys``: each setting below it is a secret.

    ``credentials`` isn't one: it also holds user names and addresses.
    """
    lower = name.lower()
    return (
        _secret_name(name)
        and lower.endswith("s")
        and not lower.endswith(("credentials", "pass"))
    )


# A bare workflow reference contains a name. Do not exempt an expression
# with a literal value, a fallback, or extra text outside the braces.
_WORKFLOW_REFERENCE = re.compile(
    r"\$\{\{[ \t]*(?:secrets|inputs|env|vars|github)(?:\.[a-zA-Z_][a-zA-Z0-9_-]*)+[ \t]*\}\}"
)


def _secret_value(name: str, value: str, *, grouped: bool = False) -> bool:
    """False for a switch, a template, an empty value or a token count."""
    value = value.strip(" \t\"';,")
    if (
        not grouped and name.lower() == "secrets" and value == "inherit"
    ) or _WORKFLOW_REFERENCE.fullmatch(value):
        return False
    if name.lower().endswith("tokens") and re.fullmatch(r"[0-9]+", value):
        return False
    return bool(value) and not (
        value.lower() in _CONFIG_SWITCHES or _PLACEHOLDER_SHAPE.match(value)
    )


def _config_setting(line: str) -> Optional[Tuple[str, int, bool]]:
    """The setting on *line*: its name, where its value starts, if commented out."""
    match = _CONFIG_NAME.match(line)
    if not match:
        return None
    name = match.group(2)
    rest = line[match.end() :]
    value = rest.lstrip(" \t")
    if value[:1] in ("=", ":"):
        value = value[1:].lstrip(" \t")
    else:
        # "requirepass VALUE": a bare space separates only when one word follows.
        one_word = value != rest and re.fullmatch(r"[^ \t]+[ \t]*", value)
        more = None
        if match.end() == match.end(2) and not (one_word and _secret_name(name)):
            more = _MORE_WORDS.match(line, match.end())
        if more:
            name += more.group(1)
            value = line[more.end() :]
        elif not one_word:
            return None
    return name, len(line) - len(value), bool(match.group(1))


def _delimited_end(
    lines: List[Tuple[str, str]], row: int, at: int, one_line: bool = False
) -> Tuple[int, int]:
    """End of a quoted value or nested list, even across lines in an inline map.

    With *one_line*, -1 when it doesn't end on its own line.
    """
    first = lines[row][0][at]
    quote = "" if first == "[" else first
    depth = 0 if quote else 1
    at += 1
    while True:
        line = lines[row][0]
        while at < len(line):
            char = line[at]
            at += 1
            if quote:
                if char == "\\":
                    at += 1
                elif char == quote:
                    if line[at : at + 1] == quote:  # doubled quote
                        at += 1
                    elif not depth:
                        return row, at
                    else:
                        quote = ""
            elif char in "\"'":
                quote = char
            elif char == "#":
                break  # ignore brackets in a trailing comment
            elif char == "[":
                depth += 1
            elif char == "]":
                depth -= 1
                if not depth:
                    return row, at
        if one_line:
            return row, -1
        if row + 1 == len(lines):
            return row, len(line)
        row += 1
        at = 0


class _Strings:
    """Which quoted string each place on a line is in, read left to right once."""

    def __init__(self, line: str):
        self.line = line
        self.quote = ""  # the string open at `at`
        self.at = 0
        self._left = {quote: line.count(quote) for quote in "\"'"}
        self._counted = 0
        self._close = {'"': 0, "'": 0}

    def move(self, to: int) -> None:
        for match in _QUOTE.finditer(self.line, self.at, to):
            if self.quote in ("", match.group()):
                self.quote = "" if self.quote else match.group()[-1]
        self.at = to

    def close(self) -> int:
        """Where the open string ends on this line, or -1."""
        found = self._close.get(self.quote, -1)
        if 0 <= found <= self.at:
            found = -1
            for match in _QUOTE.finditer(self.line, self.at + 1):
                if match.group() == self.quote:
                    found = match.start()
                    break
            self._close[self.quote] = found
        return found

    def odd_after(self, quote: str, at: int) -> bool:
        """True when the line after *at* holds an odd number of *quote*."""
        for each in self._left:
            self._left[each] -= self.line.count(each, self._counted, at)
        self._counted = at
        return self._left[quote] % 2 == 1


def _plain_value_end(line: str, at: int, close: int, spaced: bool) -> int:
    """Where an unquoted value ends, in a string that ends at *close* or in none (-1)."""
    limit = len(line) if close < 0 else close
    if spaced:
        end = _SPACED_TEMPLATE.match(line, at)
        if end:
            return end.end()
        end = _SPACED_END.search(line, at, limit)
        return end.start() if end else limit
    for match in _VALUE_BREAK.finditer(line, at, limit):
        end = match.start()
        # In a string, "a,b" is one value unless a setting follows the comma.
        following = _COMMA_SETTING if match.group() == "," else _INLINE_SETTING
        if (
            close < 0
            or match.group() == "}"
            or end + 1 == close
            or following.match(line, end)
        ):
            return end
    return limit


def _inline_value_end(
    lines: List[Tuple[str, str]],
    row: int,
    at: int,
    strings: _Strings,
    spaced: bool,
) -> Tuple[int, int]:
    """Where the inline secret at *at* ends; *spaced* when a space or "=" came first.

    A quote there can open the value or close the string around it, as in
    ``"jdbc:x;PASSWORD="``. When the end found doesn't fit what follows it, the
    rest of the line is part of the value; after several lines, the rest of the text.
    """
    line = lines[row][0]
    strings.move(at)
    around, first = strings.quote, line[at : at + 1]
    escaped = _ESCAPED_QUOTE.match(line, at)
    if escaped:
        end = line.find(escaped.group(), escaped.end())
        return row, len(line) if end < 0 else end + len(escaped.group())
    if first not in ("[", '"', "'"):
        return row, _plain_value_end(line, at, strings.close(), spaced)
    if first == around and _VALUE_ENDED.match(line, at + 1):
        return row, at
    close = strings.close()
    last, stop = _delimited_end(lines, row, at, one_line=close >= 0)
    if stop < 0:
        return row, close
    if last != row:
        line, strings = lines[last][0], _Strings(lines[last][0])
    fits = _VALUE_ENDED.match(line, stop) or (around and line[stop] == around)
    if last != row and _starts_secret(line):
        fits = None
    if fits and not (
        first in "\"'" and first != around and strings.odd_after(first, stop)
    ):
        return last, stop
    last = row if last == row else len(lines) - 1
    return last, len(lines[last][0])


def _section_name(line: str) -> str:
    """The name in a section heading, or "" when *line* isn't one."""
    section = _CONFIG_SECTION.match(line)
    if not section or _QUOTED_PARTS.match(section.group(1)):
        return ""
    return section.group(1).strip(" \t\"'")


def _heading_group(section: str) -> str:
    """The kind of secret a heading holds, such as "tokens", or "".

    Any part can name it: ``[app:tokens]``, ``[API Keys "prod"]``.
    """
    ends = [m.start() for m in _HEADING_BREAK.finditer(section)]
    for end in [len(section), *reversed(ends)]:
        part = section[max(0, end - 40) : end]
        if _secret_group(part):
            return part
    return ""


def _heading_secret(line: str) -> int:
    """Where the value starts in a heading that reads as a setting too, or 0.

    ``[password: x]`` could be either.
    """
    name, start, _ = _config_setting(line) or ("", 0, False)
    return start if _secret_name(name) and ":" in line[:start] else 0


def _starts_secret(line: str) -> bool:
    """True when *line* itself opens a secret, so no value runs on into it."""
    mark = _COMMENT_MARK.match(line)
    if mark and _heading_group(_section_name(line[mark.end() :])):
        return True
    section = _section_name(line)
    if section:
        return bool(_heading_group(section) or _heading_secret(line))
    if line.lstrip(" \t-")[:1] == "{":
        return any(
            _secret_name(m.group(1) or m.group(2))
            for m in _INLINE_SETTING.finditer(line)
        )
    name, start, _ = _config_setting(line) or ("", 0, False)
    return _secret_name(name) or (
        name.lower() in ("name", "key") and _secret_name(line[start:].strip(" \t\"',"))
    )


def _opens_quote(value: str) -> bool:
    """True when *value* starts a quoted string that doesn't end on its line."""
    return (
        value[:1] in _VALUE_QUOTES and _delimited_end([(value, "")], 0, 0, True)[1] < 0
    )


def _quoted_value_end(lines: List[Tuple[str, str]], row: int, at: int) -> int:
    """Last row of the quoted value at *at*: the last of all when its end doesn't fit."""
    quote = lines[row][0][at]
    last, stop = _delimited_end(lines, row, at)
    line = lines[last][0]
    if (
        _VALUE_ENDED.match(line, stop)
        and not _starts_secret(line)
        and line.count(quote, stop) % 2 == 0
    ):
        return last
    return len(lines) - 1


def _closed_list_end(
    lines: List[Tuple[str, str]], row: int, at: int
) -> Tuple[int, int]:
    """The row after the list that opens at *at*, and the last row looked at.

    The first is 0 when a setting or the end of the text comes before the list closes.
    """
    quote, depth = "", 0
    while True:
        line = lines[row][0]
        while at < len(line):
            char = line[at]
            if quote:
                if char == "\\":
                    at += 1
                elif char == quote:
                    quote = ""
            elif char in "\"'":
                quote = char
            elif char == "#":
                break
            elif char == "[":
                depth += 1
            elif char == "]":
                depth -= 1
                if not depth:
                    return row + 1, row + 1
            at += 1
        row += 1
        at = 0
        if row == len(lines):
            return 0, row
        body = lines[row][0].strip(" \t")
        if body and body[0] not in "[{\"'#" and _CHILD_SETTING.match(body):
            return 0, row


def _value_line_count(lines: List[Tuple[str, str]], at: int, start: int) -> int:
    """Number of rows in a secret value. Unclosed lists or blocks extend to EOF."""
    line = lines[at][0]
    value = line[start:]
    if value.endswith("\\"):
        count = 1
        while (
            at + count < len(lines)
            and lines[at + count - 1][0].endswith("\\")
            and not _starts_secret(lines[at + count][0])
        ):
            count += 1
        return count
    if value[:3] in ('"""', "'''"):
        if value[:3] in value[3:]:
            return 1
        for offset in range(at + 1, len(lines)):
            text = lines[offset][0]
            if value[:3] in text:
                opened = _config_setting(text)
                if opened and text.startswith(value[:3], opened[1]):
                    break  # this opens another block, so the first never closed
                return offset - at + 1
        return len(lines) - at
    if _opens_quote(value):
        return _quoted_value_end(lines, at, start) - at + 1
    if value[:1] == "[":
        last, _ = _delimited_end(lines, at, start)
        return last - at + 1
    # A value goes on over the lines indented below its name, and YAML lets a
    # list start level with it.
    indent = len(line) - len(line.lstrip(" \t"))
    name_column = _ITEM_START.match(line).end()  # past "- "
    level_list = value[:2] in ("", "# ") and line[indent : indent + 1] != "-"
    count, offset = 1, at
    while offset + 1 < len(lines):
        offset += 1
        text = lines[offset][0]
        body = text.lstrip(" \t")
        if not body:
            continue
        below = len(text) - len(body)
        if below < indent or (
            below == indent and not (level_list and body[:2] in ("-", "- "))
        ):
            break
        if _heading_group(_section_name(text)):
            break
        if below <= name_column and body[0] != "-" and _CHILD_SETTING.match(body):
            break  # the list item's next setting
        if count == 1 and not value.strip(" \t\"'"):
            if _CHILD_SETTING.match(body):
                return 1  # settings of their own, each judged by its name
        found = _config_setting(text)
        opened = found[1] if found else len(text) - len(body.lstrip("- \t"))
        if _opens_quote(text[opened:]):
            offset = _quoted_value_end(lines, offset, opened)
        count = offset - at + 1
    return count


def _comment_rows(lines: List[Tuple[str, str]], at: int) -> List[Tuple[str, str]]:
    """The comment that starts at row *at*, its marks blanked out to keep columns."""
    rows = []
    for row in range(at, len(lines)):
        line, end = lines[row]
        mark = _COMMENT_MARK.match(line)
        if line.strip(" \t") and not mark:
            break
        if mark:
            blank = " " * len(mark.group(1))
            line = line[: mark.start(1)] + blank + line[mark.end() :]
        rows.append((line, end))
    return rows


def _one_value(text: str) -> bool:
    """True for one word or quoted string, maybe with a note; False for a sentence."""
    if "-----BEGIN " in text:
        return True
    text = text.lstrip("- \t")
    if text[:1] in ('"', "'"):
        end = text.find(text[0], 1) + 1
        if not end:
            return True
    else:
        end = _WORD.match(text).end()
    return text[end:].lstrip(" \t,;")[:1] in ("", "#")


def _explains(rows: List[Tuple[str, str]], at: int, count: int) -> bool:
    """True when a sentence, not a value, starts below a commented-out name."""
    for row in range(at + 1, at + count):
        if rows[row][0].strip(" \t"):
            return not _one_value(rows[row][0])
    return True


class _CommentedGroup:
    """The commented-out ``api_keys:`` or ``[tokens]`` a commented line is below."""

    def __init__(self) -> None:
        self.name = ""
        self.indent = -1
        self._child: Optional[int] = None

    def holds(self, line: str) -> bool:
        """Read the next *line*: True when it is a comment in the group's first level."""
        line = line.lstrip("\ufeff")
        mark = _COMMENT_MARK.match(line)
        if not mark:
            if line.strip(" \t"):
                self.name = ""
            return False
        text = line[mark.end() :]
        column = mark.end() + len(text) - len(text.lstrip(" \t"))
        heading = _section_name(text)
        if heading:
            self.name, self.indent = _heading_group(heading), -1
            return False
        if column == len(line):
            return False
        if self.name and column <= self.indent:
            self.name = ""
        if self._child is None:
            self._child = column
        return bool(self.name) and (self.indent == -1 or column == self._child)

    def open(self, name: str, line: str) -> None:
        line = line.lstrip("\ufeff")
        text = line[_COMMENT_MARK.match(line).end() :]
        self.name, self._child = name, None
        self.indent = len(line) - len(text.lstrip(" \t-"))


def _in_open_list(before: str) -> bool:
    """True when *before* ends inside ``[`` and outside a quoted string."""
    depth = 0
    for part in _LIST_PART.finditer(before):
        if part.group(1):
            return False
        depth += {"[": 1, "]": -1}.get(part.group(), 0)
    return depth > 0


def _next_item(text: str, at: int) -> Tuple[int, bool]:
    """Where the list item below the line that ends at *at* starts, or -1, and
    whether "- " marks it.
    """
    for _ in range(_FLAG_ROWS):
        end = _LINE_BREAK.match(text, at)
        if not end:
            break
        start = _ITEM_MARK.match(text, end.end())
        at = start.end()
        if start.group(2):
            return at, True
        if text[at : at + 1] in ('"', "'"):
            return at, False
        if not start.group(1) and text[at : at + 1] not in ("", "\r", "\n"):
            break
        at = _LINE_REST.match(text, at).end()
    return -1, False


def _flag_value(text: str, flag: "re.Match[str]", row_end: int) -> Tuple[int, int]:
    """Where the value after a command-line flag is; ``(0, 0)`` without one.

    It follows on the same line, which ends at *row_end*, or is the list's next item.
    """
    before = text[max(0, flag.start() - _FLAG_LOOK_BACK) : flag.start()]
    before = before[max(before.rfind("\n"), before.rfind("\r")) + 1 :]
    name_end = flag.end()
    quoted = text[name_end : name_end + 1] in ('"', "'")
    in_list = not quoted and _in_open_list(before)
    after = _FLAG_GAP.match(text, name_end + quoted)
    at = after.end()
    comma = bool(after.group(1))
    adjacent = at == name_end + quoted and text[at : at + 1] not in ("", "\r", "\n")
    if adjacent or (comma and not (quoted or in_list)):
        return 0, 0
    item = False
    if text[at : at + 1] in ("", "\r", "\n", "#"):
        item = bool(_LIST_ITEM_END.search(before))
        if not (item or comma):
            return 0, 0
        at, marked = _next_item(text, row_end)
        if at < 0 or marked != item:
            return 0, 0
    if at > row_end:
        row_end = _LINE_REST.match(text, at).end()
    escaped = _ESCAPED_QUOTE.match(text, at)
    if escaped or text[at : at + 1] in ('"', "'"):
        mark = escaped.group() if escaped else text[at]
        at += len(mark)
        end = text.find(mark, at, row_end)
        return at, row_end if end < 0 else end
    template = _FLAG_TEMPLATE.match(text, at, row_end)
    if template:
        return template.span()
    if item:
        plain = _ITEM_TEXT.match(text, at, row_end)
        return (0, 0) if ": " in plain.group() else plain.span()
    return (_FLOW_WORD if in_list else _FLAG_WORD).match(text, at, row_end).span()


def _mask_flag_values(text: str) -> str:
    """Mask ``--password VALUE``, also as two items of a list."""
    out, copied, row_end = [], 0, 0
    for flag in _FLAG.finditer(text):
        name = flag.group(1)
        if flag.start() < copied or not _secret_name(name) or name.startswith("no-"):
            continue
        if row_end < flag.end():
            row_end = _LINE_REST.match(text, flag.end()).end()
        at, end = _flag_value(text, flag, row_end)
        value = text[at:end]
        if (
            value.startswith(("-", "$("))
            or value.rstrip(".,:;").lower() in _SENTENCE_WORDS
            or _NAMED_TEMPLATE.fullmatch(value)
        ):
            continue
        # {{ pw | default('x') }} holds a value of its own.
        own = "{{" in value and ("'" in value or '"' in value)
        if not own and not _secret_value(name, value):
            continue
        out += [text[copied:at], REDACTED]
        copied = end
    return "".join(out) + text[copied:]


def _opens_map(line: str, at: int) -> bool:
    """True when the "{" at *at* starts settings, here or on the next lines."""
    return line[at : at + 1] == "{" and bool(
        _INLINE_SETTING.match(line, at) or _LINE_END.match(line, at + 1)
    )


def _mask_inline_settings(
    lines: List[Tuple[str, str]], row: int, start: int = 0, group: str = ""
) -> Tuple[str, int]:
    """Mask inline settings and return the next row after any continued list."""
    line, end = lines[row]
    strings = _Strings(line)
    out, copied, at = [], 0, start
    names_next_value = False  # after "name: DB_PASSWORD" comes "value: ..."
    while match := _INLINE_SETTING.search(line, at):
        if "}" in line[at : match.start() + 1]:
            group, names_next_value = "", False
        at = match.end()
        spaced = match.group(1) is None
        name = match.group(2) if spaced else match.group(1)
        separator = at - 1
        while line[separator] in " \t":
            separator -= 1
        if _opens_map(line, at):
            group = name if _secret_group(name) else group
            continue
        # Only a secret's value is read: other values can hold settings of their own.
        named = names_next_value and name.lower() == "value"
        if not (group or named or _secret_name(name)):
            if name.lower() in ("name", "key"):
                word = _INLINE_WORD.match(line, at)
                names_next_value = bool(word) and _secret_name(word.group(1))
            if not names_next_value:
                at = separator  # the value can be a setting too: "dsn=password=x"
            continue
        last, stop = _inline_value_end(lines, row, at, strings, spaced)
        if last != row or _secret_value(
            group or name, line[at:stop], grouped=bool(group)
        ):
            out += [line[copied:at], REDACTED]
            if last != row:
                row = last
                line, end = lines[row]
                strings = _Strings(line)
            copied = at = strings.at = stop
        elif spaced:
            at = stop
    return "".join(out) + line[copied:] + end, row + 1


def redact_config_secrets(text: str) -> str:
    """``redact_file_text`` for a settings file: also mask named secret values.

    ``db.password = hunter2`` keeps its name and loses its value, over as many
    lines as the value takes. Best effort: a secret under an ordinary name stays.
    The cases are in tests/fixtures/config_secret_cases.json.
    """
    lines = _CONFIG_LINE.findall(_mask_flag_values(redact_file_text(text or "")))
    if lines and lines[-1] == ("", ""):
        lines.pop()  # The regex also matches an empty string at EOF.
    out = []
    at = 0
    # After "- name: DB_PASSWORD" comes "value: ...", maybe past other settings.
    names_next_value, label_column = False, 0
    group, group_indent, child_indent = "", 0, None  # the "api_keys:" it is below
    comment, comment_at = [], 0  # the comment read last and its first row
    commented_group = _CommentedGroup()
    list_end = list_tried = 0  # the rows before list_end are inside an open list
    while at < len(lines):
        line, end = lines[at]
        found = _config_setting(line)
        name, start, commented = found or ("", len(line), False)
        in_commented_group = commented_group.holds(line)
        value = line[start:]
        body = line.lstrip(" \t")
        indent = len(line) - len(body)
        if body and not commented:
            section = _section_name(line) if at >= list_end else ""
            if section:
                group, group_indent = _heading_group(section), -1
                child_indent = None
                names_next_value = False
                holds = _heading_secret(line)
                if holds:
                    masked, at = line[:holds] + REDACTED + end, at + 1
                else:
                    masked, at = _mask_inline_settings(lines, at)
                out.append(masked)
                continue
            opens = start if found and value else _ITEM_START.match(line).end()
            if at >= max(list_end, list_tried) and line[opens : opens + 1] == "[":
                list_end, list_tried = _closed_list_end(lines, at, opens)
            if indent <= group_indent:
                group = ""
            elif child_indent is None:
                child_indent = indent
        # "- x" below a heading such as [tokens].
        listed = bool(
            group and group_indent == -1 and not commented and body[:2] in ("- ", "-\t")
        )
        if in_commented_group and commented_group.indent == -1:
            item = _COMMENTED_ITEM.match(line)
            listed = bool(item) and _one_value(line[item.end() :])
        else:
            item = _ITEM_START.match(line)
        if listed:
            name, start = "", item.end()
            value = line[start:]
        in_group = bool(
            group
            and found
            and (group_indent == -1 or indent == child_indent)
            and body[0] != "-"
        ) or bool(in_commented_group and found and body[0] != "-")
        if in_group and commented and not _one_value(value):
            in_group = False
        label = (
            (commented_group.name if in_commented_group else group)
            if in_group or listed
            else name
        )
        secret = (
            in_group
            or listed
            or _secret_name(name)
            or (names_next_value and name.lower() == "value")
        )
        if _secret_group(name) and value.strip(" \t") in ("", "{"):
            if commented:
                commented_group.open(name, line)
            else:
                group, child_indent = name, None
                group_indent = len(line) - len(line.lstrip(" \t-"))
        label_line = name.lower() in ("name", "key")
        if label_line and _secret_name(value.strip(" \t\"';,")):
            names_next_value, label_column = True, _ITEM_START.match(line).end()
        elif body and body[0] not in "#;![":
            # Another name, the next list item or the end of this one.
            if label_line or body[0] == "-" or indent < label_column:
                names_next_value = False
        present = value.strip(" \t\"';,") != ""
        plain = (
            present
            and not _secret_value(label, value, grouped=in_group or listed)
            and not _opens_quote(value)
        )
        table = secret and _opens_map(value, 0)
        if table or not secret or plain:
            masked, at = _mask_inline_settings(
                lines,
                at,
                start if table else 0,
                name if table and _secret_group(name) else "",
            )
            out.append(masked)
            continue
        if commented:
            if at >= comment_at + len(comment):
                comment, comment_at = _comment_rows(lines, at), at
            row = at - comment_at
            count = _value_line_count(comment, row, start)
            if not present and _explains(comment, row, count):
                count = 1
        else:
            count = _value_line_count(lines, at, start)
        if count == 1 and not present:
            out.append(line + end)
        else:
            out.append(line[:start] + REDACTED + lines[at + count - 1][1])
        at += count
    return "".join(out)


def redact_file_content(value: Any) -> Any:
    """*value* with :func:`redact_file_text` applied everywhere; lines are never hidden.

    For text read out of a file: a line naming ``.env:`` there is the file's
    own content, not a search's file-name prefix.
    """
    return _map_strings(value, redact_file_text)


def holds_credentials(text: str) -> bool:
    """True when :func:`redact_file_text` would change *text*."""
    return bool(text) and redact_file_text(text) != text
