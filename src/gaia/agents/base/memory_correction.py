# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Decide whether a fact the user stated as a correction replaces a stored one.

A stored fact is replaced only when both are about the same thing and the value
differs. Anything less certain keeps both: a stale fact is a nuisance, a true one
removed is lost. No model is asked, so a save costs no extra time.

gaiacpp applies the same rule in ``cpp/src/memory_correction.cpp``. The word table is
the same text in both, and ``tests/fixtures/memory_correction_cases.json`` runs
against both.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Dict, FrozenSet, List, NamedTuple, Optional, Sequence, Set, Tuple

#: One word class per line. gaiacpp holds a copy; a unit test compares the two.
WORD_TABLE = """
self: i my me mine user users user's users' mein meine meinen meiner meines ich mi mis yo
the: the der die das den dem el la los las
indefinite: a an one another some ein eine einen einer un una uno
who: i we ich wir yo that which who
unclear: he she it they this that these those his her its their sie er ihr él ella ellos esto eso
lead: correction corrected update updated actually please remember note that korrektur aktualisierung eigentlich corrección actualización تصحيح تحديث
label: correction corrected korrektur corrección تصحيح
gate: update actually correction corrected now anymore longer moved switched changed rescheduled instead korrektur aktualisierung eigentlich jetzt mehr umgezogen corrección actualización realidad ahora ya cambió يعد تصحيح تحديث الآن
refusal: not never dont didnt doesnt wont cant
edit: update change correct move reschedule switch replace set updated changed corrected moved rescheduled switched replaced
request: can could would will
framing: hi hello thank thanks do does did
period: this next month months quarter year years per
past: was were previously formerly war waren früher era eran antes كان كانت
possessive: my mein meine meinen meiner meines mi mis
continuity: still again remains stays wieder sigue
usual: normal usual default old original previous regular
return: back return returns resumes resume revert reverts
change: change update arrangement switch adjustment move increase decrease
reference: it this that these those we our things everything new revised just then a 1 shift
future: will would we'll it'll
schedule: meeting time schedule timing slot
resumption: go goes going switch switches switching change changes changing be
expiry: revert reverts expire expires
later: day days weeks holiday holidays later afterwards afterward soon
temporary: temporary temporarily short-term
strong: now anymore longer moved switched changed instead jetzt mehr umgezogen ahora ya الآن
now: now currently anymore jetzt ahora ya الآن
not: not no never nicht kein keine keinen nunca لا لم ليس ليست وليس لست
longer: longer mehr يعد
also: also too another both second other additionally auch zusätzlich beide también además otro otra أيضا
joiner: and or but und oder aber y o pero و أو
condition: if when unless except sometimes usually maybe perhaps might while during only until temporarily wenn falls manchmal nur vielleicht si cuando solo أحيانا فقط إذا today tonight tomorrow heute morgen hoy mañana اليوم غدا week weekend weekends weekdays mondays tuesdays wednesdays thursdays fridays saturdays sundays
place: at in on with for by from to of near after before without bei mit für von zu nach vor en con para de por في من إلى مع
auxiliary: has have had is was been got
move: moved changed rescheduled pushed shifted verschoben
is: is are ist sind es son está están هو هي
have: have has
habe: habe
hat: hat
tengo: tengo
tiene: tiene
use: use uses verwende nutze uso
uses3: verwendet nutzt usa
need: need needs
take: take takes nehme tomo
cost: cost costs kostet cuesta
amount: beträgt
run: run runs
listen: listen listens
weigh: weigh weighs wiegt pesa
start: start starts begin begins beginnt startet empieza
end: end ends finish finishes endet termina
open: open opens öffnet abre
close: close closes schließt cierra
leave: leave leaves
arrive: arrive arrives
last: lasts dauert dura
live: live lives wohne wohnt vivo vive
work: work works arbeite arbeitet
call: heißt heiße llama llamo
called: called named
weak: start end cost open close use need take live work leave finish begin run listen
third: hat tiene uses3 cuesta
clockword: at um las الساعة
timeword: at on in by the of o'clock uhr um am las la el a de due set scheduled planned الساعة يوم في
timed: is start end open close leave arrive
scheduleword: to from for auf en hi hello thanks thank you has have been
weekday: monday tuesday wednesday thursday friday saturday sunday montag dienstag mittwoch donnerstag freitag samstag sonntag lunes martes miércoles jueves viernes sábado domingo الاثنين الثلاثاء الأربعاء الخميس الجمعة السبت الأحد
month: january february march april may june july august september october november december januar februar märz mai juni juli oktober dezember enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre يناير فبراير مارس أبريل مايو يونيو يوليو أغسطس سبتمبر أكتوبر نوفمبر ديسمبر
clock: noon midnight mittag mitternacht mediodía medianoche
zerocopula: الساعة يوم
favorite: favorite favourite favorito favorita المفضل
favoritecolor: lieblingsfarbe
colorkind: color لوني
color: red orange yellow green blue purple violet indigo pink brown black white gray grey teal ochre turquoise cyan magenta maroon navy beige gold silver lavender lilac mint olive coral crimson scarlet burgundy cream ivory peach salmon mustard khaki aqua amber emerald rot gelb grün blau lila rosa braun schwarz weiß grau türkis rojo naranja amarillo verde azul morado marrón negro blanco gris dorado plateado roja amarilla morada negra blanca dorada plateada الأحمر الأزرق الأخضر الأصفر الأسود الأبيض البنفسجي البرتقالي الوردي البني الرمادي
shade: light dark bright deep pale hell dunkel claro oscuro
namekind: name
spot: gate seat room platform desk
kind: model codename version flight seat gate email username timezone
"""

#: Spellings and number words read as one.
SAME_WORDS = (
    "favourite=favorite colour=color one=1 two=2 three=3 four=4 five=5 six=6 seven=7 "
    "eight=8 nine=9 ten=10 eleven=11 twelve=12 zwei=2 drei=3 vier=4 fünf=5 sechs=6 "
    "sieben=7 acht=8 neun=9 zehn=10 dos=2 tres=3 cuatro=4 cinco=5 seis=6 siete=7 "
    "ocho=8 nueve=9 diez=10"
)

_WORDS: Dict[str, FrozenSet[str]] = {
    name: frozenset(words.split())
    for name, _, words in (
        line.partition(":") for line in WORD_TABLE.strip().splitlines()
    )
}
_SAME = dict(pair.split("=") for pair in SAME_WORDS.split())
_RELATIONS = (
    "is have habe hat tengo tiene use uses3 need take cost weigh start end open "
    "close leave arrive last live work call amount run listen"
).split()
_RELATION_OF = {word: name for name in _RELATIONS for word in _WORDS[name]}

_MAX_TOKENS = 40
_MAX_VALUE = 8

END, COMMA, COLON, OTHER = ".", ",", ":", "("
_PAUSES = (COMMA, COLON)


class Token(NamedTuple):
    text: str
    #: "U" upper case, "l" lower case, "d" digit, "o" a script without case.
    shape: str


def _lower(ch: str) -> str:
    # ASCII and Latin-1 only, as gaiacpp does: another script must match as written.
    if "A" <= ch <= "Z" or ("À" <= ch <= "Þ" and ch != "×"):
        return chr(ord(ch) + 32)
    return ch


def _digit(ch: str) -> bool:
    return "0" <= ch <= "9"


def _word_char(ch: str) -> bool:
    if ch < "\x80":
        return ch == "_" or _digit(ch) or "a" <= _lower(ch) <= "z"
    cp = ord(ch)
    return not (
        cp in (0xA0, 0xA1, 0xAB, 0xB7, 0xBB, 0xBF, 0x60C, 0x61B, 0x61F, 0x6D4)
        or 0x2000 <= cp <= 0x206F
        or 0x3000 <= cp <= 0x3002
    )


def _shape(ch: str) -> str:
    if _digit(ch) or ch in "+-":
        return "d"
    if _lower(ch) != ch:
        return "U"
    return "l" if "a" <= ch <= "z" or "ß" <= ch <= "ÿ" else "o"


_PLAIN = str.maketrans(
    {"’": "'", "‘": "'", **{chr(0x660 + d): str(d) for d in range(10)}}
)


def _scan(text: str) -> List[Token]:
    text = text.translate(_PLAIN)
    out: List[Token] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        signed = (
            ch in "+-"
            and i + 1 < n
            and _digit(text[i + 1])
            and (i == 0 or text[i - 1] in " \t\n")
        )
        if not _word_char(ch) and not signed:
            if ch in ".!?\n؟۔。":
                out.append(Token(END, "o"))
            elif ch in ",;،؛–—":
                out.append(Token(COMMA, "o"))
            elif ch == ":":
                out.append(Token(COLON, "o"))
            elif ch in "()[]{}":
                out.append(Token(OTHER, "o"))
            elif ch in "%$&":
                out.append(Token(ch, "o"))
            i += 1
            continue
        j = i + 1
        while j < n:
            if _word_char(text[j]):
                j += 1
                continue
            after = text[j + 1] if j + 1 < n else " "
            both_digits = _digit(text[j - 1]) and _digit(after)
            if text[j] in "-./'@" and _word_char(after):
                j += 2
            elif text[j] in ",:" and both_digits:
                j += 2
            else:
                break
        while j < n and text[j] in "+#" and not _digit(text[j - 1]):
            j += 1
        out.append(Token("".join(map(_lower, text[i:j])), _shape(ch)))
        i = j
    return out


def _contraction(word: str) -> Optional[List[str]]:
    if word == "cannot" or word == "can't":
        return ["can", "not"]
    if word == "won't":
        return ["will", "not"]
    if word.endswith("n't"):
        return [word[:-3], "not"]
    for suffix, full in (("'m", "is"), ("'re", "are"), ("'ve", "have")):
        if word.endswith(suffix):
            return [word[: -len(suffix)], full]
    if word in ("it's", "that's", "he's", "she's", "who's", "there's"):
        return [word[:-2], "is"]
    return None


@lru_cache(maxsize=4096)
def tokens_of(text: str) -> Tuple[Token, ...]:
    """The words and clause marks of *text*, lower-cased, contractions opened."""
    out: List[Token] = []
    for tok in _scan(text):
        word = _SAME.get(tok.text, tok.text)
        parts = _contraction(word)
        if parts:
            out += [Token(part, tok.shape) for part in parts]
        elif word in ("am", "pm", "a.m", "p.m", "ص", "م") and _ends_in_digit(out):
            out[-1] = Token(out[-1].text + word.replace(".", ""), "d")
        elif word == "am" and (not out or out[-1].text in (END, *_PAUSES, "i")):
            out.append(Token("is", tok.shape))
        else:
            out.append(Token(word, tok.shape))
    return tuple(out)


def _ends_in_digit(out: Sequence[Token]) -> bool:
    return bool(out) and _digit(out[-1].text[-1])


def _is(word: str, name: str) -> bool:
    return word in _WORDS[name]


class _Sentence(NamedTuple):
    words: List[Token]
    question: bool


def _sentences(said: str) -> List[_Sentence]:
    # Split before tokenizing so "p.m., or ...?" stays one question.
    out: List[_Sentence] = []
    for sentence in re.split(r"(?<=[.!?؟۔。])(?=[ \t\r\n])", said):
        # Each line needs its own correction. A question can wrap across lines.
        question = "?" in sentence or "؟" in sentence
        for line in sentence.split("\n"):
            words = [t for t in tokens_of(line) if t.text != END]
            if words:
                out.append(_Sentence(words, question))
    return out


def _split_denied(tokens: List[Token]) -> Tuple[List[Token], List[Token]]:
    """``X is ochre, not teal`` into ``X is ochre`` and ``teal``."""
    for i, tok in enumerate(tokens):
        following = tokens[i + 1].text if i + 1 < len(tokens) else ""
        if i and tok.text == COMMA and _is(following, "not"):
            start = i + 2
            if start < len(tokens) and _is(tokens[start].text, "longer"):
                start += 1
            return tokens[:i], tokens[start:]
        if i and (tok.text, following) in (("instead", "of"), ("rather", "than")):
            return tokens[:i], tokens[i + 2 :]
        if i and tok.text == "statt":
            return tokens[:i], tokens[i + 1 :]
    return tokens, []


def _core(tokens: Sequence[Token]) -> List[Token]:
    return [
        t
        for t in tokens
        if not (_is(t.text, "self") or _is(t.text, "the") or _is(t.text, "now"))
    ]


class _Value(NamedTuple):
    subject: Tuple[str, ...]
    #: The subject up to a phrase about it: "model" in "the model I test with".
    head: Tuple[str, ...]
    relation: str
    moved: bool
    tail: Tuple[Token, ...]


class _Statement(NamedTuple):
    core: Tuple[Token, ...]
    negated: bool
    #: "not" came with "do", so the verb lost its ending ("does not like").
    helper: bool
    denied: Tuple[Token, ...]
    #: Whose it is: "the" car need not be "my" car.
    owner: str
    value: Optional[_Value]


@lru_cache(maxsize=4096)
def _statement(text: str) -> Optional[_Statement]:
    tokens = list(tokens_of(text))
    while tokens and (tokens[0].text in _PAUSES or _is(tokens[0].text, "lead")):
        tokens.pop(0)
    while tokens and tokens[-1].text == END:
        tokens.pop()
    if not tokens or len(tokens) > _MAX_TOKENS:
        return None
    if any(t.text in (END, OTHER) for t in tokens):
        return None
    tokens, denied = _split_denied(tokens)
    if not tokens:
        return None
    first = tokens[0].text
    owner = "the" if _is(first, "the") else "self" if _is(first, "self") else ""

    kept: List[Token] = []
    negated = helper = False
    for tok in tokens:
        if _is(tok.text, "not"):
            negated = True
            if kept and kept[-1].text in ("do", "does", "did"):
                kept.pop()
                helper = True
            continue
        if negated and _is(tok.text, "longer"):
            continue
        kept.append(tok)
    return _Statement(
        tuple(_core(kept)),
        negated,
        helper,
        tuple(_core(denied)),
        owner,
        None if negated else _turned(_value(kept)),
    )


def _value(tokens: List[Token]) -> Optional[_Value]:
    """The one ``subject relation value`` the words state, or None."""
    words = [t.text for t in tokens]
    at = [i for i, w in enumerate(words) if w in _RELATION_OF and not _is(w, "weak")]
    at = at or [i for i, w in enumerate(words) if w in _RELATION_OF]
    moved = False
    move = next((i for i, w in enumerate(words) if _is(w, "move")), None)
    if move is not None:
        to = next(
            (
                i
                for i in range(move + 1, len(words))
                if words[i] in ("to", "for", "auf")
            ),
            None,
        )
        if to is None or any(i > move for i in at):
            return None
        if to != move + 1 and words[move + 1] != "from":
            return None
        start = move
        while start and _is(words[start - 1], "auxiliary"):
            start -= 1
        if any(i < start for i in at):
            return None
        relation, moved, end = "is", True, to + 1
    elif len(at) == 1:
        start, end = at[0], at[0] + 1
        relation = _RELATION_OF[words[start]]
    elif not at:
        # "Favorite color: teal", or Arabic's "my meeting, the hour 9:05".
        start = next(
            (
                i
                for i, w in enumerate(words)
                if i and (w == COLON or _is(w, "zerocopula"))
            ),
            None,
        )
        if start is None:
            return None
        relation, end = "is", start + (words[start] == COLON)
    else:
        return None

    subject = [t.text for t in _core(tokens[:start])]
    if subject and subject[0] in ("next", "upcoming"):
        subject.pop(0)
    if any(
        _is(w, "indefinite") or _is(w, "unclear") or w in _PAUSES for w in words[:start]
    ):
        return None
    if not subject and (_is(relation, "third") or _is(words[start], "third") or moved):
        return None

    tail = [t for t in tokens[end:] if not _is(t.text, "now")]
    if tail and relation == "is" and _is(tail[0].text, "called"):
        relation, tail = "call", tail[1:]
    if relation in ("live", "work"):
        place = ("in", "en") if relation == "live" else ("at", "bei")
        if not tail or tail[0].text not in place:
            return None
        tail = tail[1:]
    if not tail or len(tail) > _MAX_VALUE:
        return None
    return _Value(tuple(subject), _head(words[:start]), relation, moved, tuple(tail))


def _head(words: Sequence[str]) -> Tuple[str, ...]:
    out: List[str] = []
    for word in words:
        if _is(word, "place") or (out and _is(word, "who")):
            break
        if not (_is(word, "self") or _is(word, "the")):
            out.append(word)
    return tuple(out)


def _has_digit(word: str) -> bool:
    return any(map(_digit, word))


_CLOCK = re.compile(r"[0-9]{1,2}[:.][0-9]{2}(?:am|pm|ص|م)?|[0-9]{1,2}(?:am|pm|ص|م)")
_DAY = re.compile(r"[0-9]{1,2}(?:st|nd|rd|th)?")
_YEAR = re.compile(r"(?:19|20)[0-9]{2}")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _times(tail: Sequence[Token]) -> Dict[str, str]:
    """The clock time, weekday and date *tail* names; empty if it says more."""
    out: Dict[str, str] = {}
    words = [t.text for t in tail]
    for i, word in enumerate(words):
        before = words[i - 1] if i else ""
        around = words[max(0, i - 2) : i] + words[i + 1 : i + 3]
        if _CLOCK.fullmatch(word) or _is(word, "clock"):
            kind = "clock"
        elif _is(word, "weekday"):
            kind = "weekday"
        elif _is(word, "month"):
            kind = "month"
        elif _DATE.fullmatch(word):
            kind = "day"
        elif _DAY.fullmatch(word) and any(_is(w, "month") for w in around):
            kind = "day"
        elif _DAY.fullmatch(word) and (
            _is(before, "clockword") or words[i + 1 : i + 2] in (["uhr"], ["o'clock"])
        ):
            kind = "clock"
        elif _YEAR.fullmatch(word):
            kind = "year"
        elif _is(word, "timeword"):
            continue
        else:
            return {}
        if kind in out:
            return {}
        out[kind] = word
    return out


def _new_time(new: _Value, old: _Value) -> bool:
    """Whether *new* gives another time and repeats every part *old* had."""
    after, before = _times(new.tail), _times(old.tail)
    if not after or not before or not set(before) <= set(after):
        return False
    changed = [kind for kind in before if before[kind] != after[kind]]
    if len(changed) <= 1 or new.moved:
        return bool(changed)
    # Another weekday at another hour can be a second slot; a dated event moved.
    return "day" in before


def _mask(word: str) -> str:
    return re.sub(r"[0-9]+(?:[-.:/,][0-9]+)*", "#", word.lstrip("+-"))


def _new_number(new: _Value, old: _Value) -> bool:
    """Whether the values are the same words around one other number."""
    a, b = [t.text for t in new.tail], [t.text for t in old.tail]
    if len(a) != len(b):
        return False
    changed = [i for i in range(len(a)) if a[i] != b[i]]
    if len(changed) != 1:
        return False
    at = changed[0]
    x, y = a[at], b[at]
    if new.relation in ("have", "habe", "hat", "tengo", "tiene") and a[0] != x:
        return False
    if at and _is(a[at - 1], "spot") and _code_kind(x) == _code_kind(y) == "#":
        return True  # from gate C4 to gate D11
    return _has_digit(x) and _has_digit(y) and _mask(x) == _mask(y)


def _new_name(new: _Value, old: _Value, strong: bool) -> bool:
    """Whether a thing that has one name, home or favorite color got another."""
    a, b = new.tail, old.tail
    for tail in (a, b):
        if any(
            _is(t.text, name) or t.text in _PAUSES
            for t in tail
            for name in ("indefinite", "joiner", "place", "weekday", "month")
        ):
            return False
    if [t.text for t in a] == [t.text for t in b]:
        return False
    named = a[0].shape == b[0].shape == "U" and len(a) <= 4 and len(b) <= 4
    if new.relation in ("live", "work", "call"):
        return strong and named
    if new.relation != "is" or new.moved or old.moved:
        return False
    colors = all(_is(t.text, "color") or _is(t.text, "shade") for t in (*a, *b))
    head = new.head
    last = head[-1] if head else ""
    if _is(last, "namekind"):
        return strong and named
    if any(_is(w, "favoritecolor") for w in head) or (
        any(_is(w, "favorite") for w in head) and any(_is(w, "colorkind") for w in head)
    ):
        # "My favorite color is calming" says something else about it.
        return colors
    if colors and strong:
        return True
    if _is(last, "kind") and len(a) == len(b) == 1:
        return _code_kind(a[0].text) == _code_kind(b[0].text) != "" or (
            named and last == "codename"
        )
    if last == "address":
        return all(t[0].shape == "d" and any(w.shape == "U" for w in t) for t in (a, b))
    return last == "number" and all(t.shape == "d" for t in (*a, *b))


def _code_kind(word: str) -> str:
    """ "@" for an email address, "#" for a mix such as BA117, else empty."""
    if "@" in word:
        return "@"
    letters = any(not _digit(ch) and _word_char(ch) for ch in word)
    return "#" if letters and _has_digit(word) else ""


def _turned(value: Optional[_Value]) -> Optional[_Value]:
    """``Teal is my favorite color`` read as ``my favorite color is teal``."""
    if value is None:
        return None
    words = [t.text for t in value.tail]
    if value.relation != "is" or not value.subject or not _is(words[0], "self"):
        return value
    core = tuple(t.text for t in _core(value.tail))
    if not any(_is(w, "favorite") for w in core):
        return value
    return _Value(core, core, "is", False, tuple(Token(w, "") for w in value.subject))


def _refuses_edit(words: Sequence[Token]) -> bool:
    # "Don't update ... now" refuses a change. "I don't drink coffee
    # anymore" states one. Contractions have already expanded to "not".
    negated = False
    for tok in words:
        negated = negated or _is(tok.text, "refusal")
        if negated and _is(tok.text, "edit"):
            return True
    return False


def states_correction(said: str) -> bool:
    """Whether a sentence of the user's message, not a question, marks a change."""
    return any(
        (not question or _asks_for_edit(words))
        and not _refuses_edit(words)
        and any(_is(t.text, "gate") or t.text in ("change", "correct") for t in words)
        for words, question in _sentences(said)
    )


def _asks_for_edit(words: Sequence[Token]) -> bool:
    """A polite request to update, as distinct from a request to check."""
    if len(words) >= 2 and words[0].text in ("hi", "hello") and words[1].text == COMMA:
        words = words[2:]
    lead = [t.text for t in words[:5] if t.text != "please"]
    return (
        len(lead) >= 3
        and _is(lead[0], "request")
        and lead[1] == "you"
        and _is(lead[2], "edit")
    )


def _targets_fact(words: Sequence[Token], value: Optional[_Value]) -> bool:
    """Check the object of 'could you change X to Y?', not an example or label."""
    if not value:
        return False
    start = next(
        (i + 1 for i, t in enumerate(words) if _is(t.text, "edit")), len(words)
    )
    if start >= len(words) or words[start].text == "me":
        return False
    end = next(
        (
            i
            for i in range(start, len(words))
            if words[i].text == COMMA or _is(words[i].text, "joiner")
        ),
        len(words),
    )
    # Never drop a qualifier after the requested value.
    ending = tuple(t.text for t in words[end:])
    if ending not in (
        (),
        (COMMA, "please"),
        (COMMA, "thanks"),
        (COMMA, "thank", "you"),
    ):
        return False
    to = next((i for i in range(start, end) if words[i].text == "to"), end)
    if to == end:
        return False
    timed = bool(_times(value.tail))
    stop = to - 2 if timed and to >= start + 2 and words[to - 2].text == "from" else to
    subject = tuple(t.text for t in _core(words[start:stop]))
    if subject != value.subject:
        return False
    if timed:
        return _times(words[to + 1 : end]) == _times(value.tail)
    return [t.text for t in words[to + 1 : end]] == [t.text for t in value.tail]


def _supports_clause(body: Sequence[Token], needed: Set[str], negated: bool) -> bool:
    # A sentence can assign one value to the GPU and another to the CPU.
    # Don't combine the subject from one clause with a value from another.
    clause: Set[str] = set()
    negative = False
    for t in [*body, Token(COMMA, "o")]:
        if t.text == COMMA or _is(t.text, "joiner"):
            if negative == negated and needed <= clause:
                return True
            clause.clear()
            negative = False
        else:
            clause.add(_RELATION_OF.get(t.text, t.text))
            negative |= _is(t.text, "not")
    return False


_FRAMING = frozenset(_PAUSES).union(
    _WORDS["self"],
    _WORDS["the"],
    _WORDS["is"],
    _WORDS["now"],
    _WORDS["lead"],
    _WORDS["gate"],
    _WORDS["edit"],
    _WORDS["not"],
    _WORDS["longer"],
    _WORDS["framing"],
)


def _keeps_scope(
    body: Sequence[Token], fact: _Statement, needed: Set[str], request: bool
) -> bool:
    # The saved wording may omit a person, place or period. Only discard
    # words that frame the correction, even for a number or a denial.
    kept = {_RELATION_OF.get(t.text, t.text) for t in fact.core}
    allowed = _FRAMING | kept
    if request:
        allowed = allowed.union(_WORDS["request"], ("you",))
    if request or _targets_fact(body, fact.value):
        allowed = allowed.union(("to",))
    clause: List[Token] = []
    for token in [*body, Token(COMMA, "o")]:
        if token.text != COMMA and not _is(token.text, "joiner"):
            if clause or not (_is(token.text, "lead") or token.text in _PAUSES):
                clause.append(token)
            continue
        words = {_RELATION_OF.get(t.text, t.text) for t in clause}
        if len(clause) == 2 and clause[0].text == "thank" and clause[1].text == "you":
            words.discard("you")
        if words - allowed:
            # A separate assignment can coexist with the correction, e.g.
            # "the GPU uses build-16, the CPU uses build-64".
            other = _value(clause)
            if (
                needed <= words
                or not fact.value
                or not other
                or not other.subject
                or other.relation != fact.value.relation
                or other.subject == fact.value.subject
            ):
                return False
        clause = []
    return True


# Words that frame a request to move an event without changing its scope.
_SCHEDULE_WORDS = frozenset(_PAUSES).union(
    _WORDS["self"],
    _WORDS["the"],
    _WORDS["is"],
    _WORDS["now"],
    _WORDS["timeword"],
    _WORDS["move"],
    _WORDS["lead"],
    _WORDS["edit"],
    _WORDS["gate"],
    _WORDS["scheduleword"],
)


def _schedule_scope(
    body: List[Token],
    denied: List[Token],
    needed: Set[str],
    request: bool,
    previous: Dict[str, str],
) -> Optional[Dict[str, str]]:
    # Treat "from 9:05 to 10:15" like "10:15, not 9:05". A
    # different slot, or a time the user ruled out, must survive.
    for i in range(len(body) - 1):
        if body[i].text == "for" and body[i + 1].text == "now":
            return None
        if body[i].text == "from" and i + 3 < len(body) and body[i + 2].text == "to":
            if denied or body[i + 3].text not in needed:
                return None
            denied = [body[i + 1]]
    if denied:
        old = _times(denied)
        if not old or (previous and previous != old):
            return None
        previous = old
    # Extra words could limit the new time to one person or occasion.
    spoken = {_RELATION_OF.get(t.text, t.text) for t in body}
    extra = spoken - needed - _SCHEDULE_WORDS - set(previous.values())
    for i, t in enumerate(body[:-1]):
        if t.text in ("was", "got") and _is(body[i + 1].text, "move"):
            extra.discard(t.text)
    if request:
        extra -= _WORDS["request"]
    if extra:
        return None
    return previous


def _detached_limit(words: Sequence[Token], question: bool) -> bool:
    # Qualifications can stand alone: "Only for March." or "It is for March."
    # Do not borrow the date from "In March I start school" or "thanks for ...".
    i = 0
    while i < len(words) and (
        _is(words[i].text, "joiner") or words[i].text in ("hi", "hello", "just", COMMA)
    ):
        i += 1
    if (
        i + 1 < len(words)
        and _is(words[i].text, "unclear")
        and _is(words[i + 1].text, "is")
    ):
        i += 2
    if i < len(words) and words[i].text == "just":
        i += 1
    if i == len(words):
        return False
    first = words[i].text
    if question and first in ("when", "may"):
        return False
    if _is(first, "condition") or first in ("starting", "assuming"):
        return True
    if len(words) - i > _MAX_VALUE:
        return False
    if words[-1].text == "only":
        return True
    if not any(_is(first, group) for group in ("weekday", "month", "place", "period")):
        return False
    # "work" is a noun in "for work", a verb in "in March I work ...".
    return not any(
        t.text in _RELATION_OF or _is(t.text, "move") for t in words[i + 2 :]
    )


def _spoken_owner(
    body: Sequence[Token], value: Optional[_Value], owner: str
) -> Optional[str]:
    # A model can turn either "my budget" or "the budget" into "budget".
    if not value or not value.subject:
        return owner
    for i, token in enumerate(body):
        if not i or token.text != value.subject[0]:
            continue
        before = body[i - 1].text
        for named in ("the", "self"):
            if _is(before, named):
                if owner and owner != named:
                    return None
                owner = named
    return owner


def _amount_change(
    body: List[Token], value: Optional[_Value]
) -> Optional[Tuple[str, ...]]:
    """Read 'update X from A to B' or 'X changed to B' only for this exact X and B."""
    if not value or not any(_has_digit(t.text) for t in value.tail):
        return None
    words = [t.text for t in body]
    target = ["to", *(t.text for t in value.tail)]
    if words[-len(target) :] != target:
        return None
    prefix = body[: -len(target)]
    if (
        len(prefix) >= 2
        and prefix[0].text in ("hi", "hello")
        and prefix[1].text == COMMA
    ):
        prefix = prefix[2:]
    if len(prefix) >= 2 and prefix[1].text == COLON and _is(prefix[0].text, "lead"):
        prefix = prefix[2:]
    previous: Tuple[str, ...] = ()
    for i, t in enumerate(prefix):
        if t.text == "from":
            previous = tuple(p.text for p in prefix[i + 1 :])
            if not previous or len(previous) > _MAX_VALUE:
                return None
            prefix = prefix[:i]
            break
    if prefix and prefix[-1].text == "changed":
        subject = prefix[:-1]
    else:
        prefix = [t for t in prefix if t.text != "please"]
        if _asks_for_edit(prefix):
            prefix = prefix[2:]
        if not prefix or prefix[0].text not in ("update", "change", "set"):
            return None
        subject = prefix[1:]
    if not value.subject or tuple(t.text for t in _core(subject)) != value.subject:
        return None
    return previous


def _mention_key(word: str) -> str:
    # A leading zero or a dot can vary between mentions of the same time.
    if _CLOCK.fullmatch(word):
        word = word.replace(".", ":")
        if word[0] == "0" and _digit(word[1]):
            return word[1:]
    return word


def _return_to_place(words: List[str], i: int, value: Optional[_Value]) -> bool:
    # "We go back to the office on Monday" names a destination. Read
    # through modifiers in "our early morning slot" before deciding.
    if i + 2 >= len(words) or words[i + 1] not in ("to", "at", "in"):
        return False
    if not any(w in ("we", "we'll") for w in words[:i]):
        return False
    named = False
    for w in words[i + 2 :]:
        if w in ("the", "our", "a"):
            continue
        if _is(w, "place"):
            break
        if _is(w, "schedule") or _is(w, "usual") or (value and w in value.subject):
            return False
        if _has_digit(w) or any(
            _is(w, k)
            for k in ("period", "month", "weekday", "condition", "later", "clock")
        ):
            break
        named = True
    return named


def _temporary_change(words: List[str], value: Optional[_Value]) -> bool:
    # A temporary limit or a return to normal need not repeat the old value.
    subject = True
    returning = usual = dated = change = False
    for i, word in enumerate(words):
        if word == "not":
            return words[i + 1 : i + 2] == ["permanent"] or words[i + 1 : i + 3] == [
                "a",
                "permanent",
            ]
        if _is(word, "past") or _is(word, "not") or word == "used":
            return False
        # "It goes back next week" and "Next week it goes back" are
        # equivalent. A date alone could describe another appointment.
        date = any(
            _is(word, k) for k in ("weekday", "period", "month", "condition", "later")
        )
        dated |= date
        returning |= _is(word, "return")
        usual |= _is(word, "usual")
        change |= _is(word, "change")
        if _is(word, "return") and _return_to_place(words, i, value):
            return False
        if returning and (usual or dated):
            return True
        if word == "back" and i and _is(words[i - 1], "resumption"):
            return True
        if usual and (_is(word, "continuity") or word == "unchanged"):
            return not any(_is(w, "not") for w in words[i + 1 :])
        # An end to the change differs from "It ends at 11:15".
        if _is(word, "expiry") or (change and _is(word, "end")):
            return True
        # In "my temporary job" the subject still follows the adjective.
        if _is(word, "temporary") and subject and i and i + 1 < len(words):
            if _is(words[i - 1], "possessive") or _is(words[i - 1], "the"):
                continue
        if (
            _is(word, "temporary")
            or (
                word == "only"
                and i + 1 < len(words)
                and words[i + 1] in ("for", "lasts")
            )
            or (word == "until" and (change or (i and words[i - 1] == "lasts")))
            or words[i : i + 2] == ["for", "now"]
        ):
            return True
        # "Next week we're back to normal" can qualify the change. "My flight
        # schedule is temporary" names another subject before the verb.
        if returning or _is(word, "is") or _is(word, "resumption") or _is(word, "last"):
            subject = False
        if (
            not subject
            or date
            or _is(word, "future")
            or (i and _is(words[i - 1], "future") and word.endswith("ly"))
            or any(
                _is(word, k)
                for k in (
                    "reference",
                    "change",
                    "usual",
                    "possessive",
                    "the",
                    "lead",
                    "place",
                )
            )
        ):
            continue
        # The new value itself can be the subject, e.g. "10:15 is temporary".
        if value and (
            word in value.subject
            or (_is(word, "schedule") and _times(value.tail))
            or any(_mention_key(word) == _mention_key(t.text) for t in value.tail)
        ):
            continue
        return False
    return False


def _still_in_use(words: List[Token], value: Optional[_Value]) -> Optional[Set[str]]:
    """Return ongoing values, or None if the change itself is temporary."""

    def unrelated(clause: List[Token]) -> bool:
        # Another subject can share the value, e.g. rent or a morning bus.
        # "The default is still 9:05" can refer to the corrected fact.
        if (
            not clause
            or not value
            or not (_is(clause[0].text, "possessive") or _is(clause[0].text, "the"))
        ):
            return False
        other = _value(clause)
        return bool(
            other
            and other.subject
            and not set(other.subject).intersection(value.subject)
            and not any(
                (
                    _is(t.text, "continuity")
                    or _is(t.text, "return")
                    or _is(t.text, "usual")
                )
                and not (
                    t.text == "still"
                    and _is(clause[0].text, "possessive")
                    and not _times(value.tail)
                )
                for t in clause
            )
            and not any(_has_digit(s) or _is(s, "unclear") for s in other.subject)
        )

    result: Set[str] = set()
    clause: List[Token] = []
    for token in [*words, Token(COMMA, "o")]:
        if token.text != COMMA and not _is(token.text, "joiner"):
            clause.append(token)
            continue
        if token.text == COMMA and len(clause) == 1 and _is(clause[0].text, "past"):
            continue  # "Previously, it started at 9:05."
        text = [t.text for t in clause]
        if _temporary_change(text, value):
            return None
        past = any(_is(w, "past") or _is(w, "not") for w in text) or any(
            a == "used" and b == "to" for a, b in zip(text, text[1:])
        )
        # "Do not change the 9:05 meeting" protects it. "Do not move it
        # back to 9:05" rejects that time as a destination.
        if _refuses_edit(clause):
            editing = False
            for word in text:
                if editing and word == "to":
                    break
                editing |= _is(word, "edit")
                result.add(_mention_key(word))
        elif not past and not unrelated(clause):
            result.update(_mention_key(w) for w in text)
        clause.clear()
    return result


class _Prior(NamedTuple):
    still_used: Set[str]
    owner: str
    time: Dict[str, str]
    amount: Tuple[str, ...]


def _correction_scope(
    fact: _Statement, sentences: Sequence[_Sentence]
) -> Optional[_Prior]:
    """Constrain a replacement to the previous time or amount named by the user."""
    owner = fact.owner
    still_used: Set[str] = set()
    if not sentences:
        return _Prior(still_used, owner, {}, ())
    # Match the verb in "I use" and "uses" with the same vocabulary as _value.
    needed = {
        _RELATION_OF.get(t.text, t.text)
        for t in fact.core
        if not (_is(t.text, "is") or _is(t.text, "timeword") or _is(t.text, "move"))
    }
    if not needed:
        return None
    schedule = fact.value is not None and bool(_times(fact.value.tail))
    previous: Dict[str, str] = {}
    amount: Tuple[str, ...] = ()
    matched = False
    for words, question in sentences:
        # A refusal can undo a matching request in another sentence.
        refused = _refuses_edit(words)
        body, denied = _split_denied(words)
        if refused or not _supports_clause(body, needed, fact.negated):
            if refused:
                spoken = {_RELATION_OF.get(t.text, t.text) for t in words}
                if needed <= spoken:
                    return None
            elif len(sentences) > 1 and _detached_limit(words, question):
                return None
            ongoing = _still_in_use(words, fact.value)
            if ongoing is None:
                return None
            still_used.update(ongoing)
            continue
        request = _asks_for_edit(words)
        owner = _spoken_owner(body, fact.value, owner)
        if (question and not request) or owner is None:
            return None
        prior = None if schedule or denied else _amount_change(body, fact.value)
        if prior is not None:
            if prior and amount and amount != prior:
                return None
            amount = prior or amount
        elif request and not _targets_fact(body, fact.value):
            return None
        if any(
            t.text == "update" and body[i + 1].text == "me"
            for i, t in enumerate(body[:-1])
        ):
            return None
        if schedule:
            old_time = _schedule_scope(body, denied, needed, request, previous)
            if old_time is None:
                return None
            previous = old_time
        elif prior is None and not _keeps_scope(body, fact, needed, request):
            return None
        if len(sentences) == 1 or any(
            _is(t.text, "gate") or t.text in ("change", "correct") for t in words
        ):
            matched = True
    # Only a part of the old value that changed can distinguish it, e.g.
    # "500" in "500 euros" and "650 euros".
    still_used.difference_update(_mention_key(t.text) for t in fact.core)
    return _Prior(still_used, owner, previous, amount) if matched else None


class _Evidence(NamedTuple):
    #: The user's own words say this value is a change.
    strong: bool
    #: Words of theirs that add or limit rather than replace.
    limits: Set[str]
    denied: List[Tuple[Set[str], Tuple[str, ...]]]


def _evidence(
    fact: str, value: Optional[_Value], sentences: List[List[Token]]
) -> _Evidence:
    tail = {t.text for t in value.tail} if value else set()
    limits: Set[str] = set()
    denied: List[Tuple[Set[str], Tuple[str, ...]]] = []
    strong = any(_is(t.text, "strong") for t in tokens_of(fact))
    about = []
    for sentence in sentences:
        relevant = not tail or tail <= {t.text for t in sentence}
        if tail and relevant:
            about.append(sentence)
        body, no = _split_denied(sentence)
        # Check for a limit dropped from the same denial, e.g. "at night".
        # "Of" in "instead of coffee" is outside the body.
        if relevant and (no or any(_is(t.text, "not") for t in body)):
            limits.update(t.text for t in body if _is(t.text, "place"))
        if no:
            words = tuple(t.text for t in _core(no))
            # A limit can follow the old value too: "not 500 for March".
            if relevant and not (value and _times(value.tail)):
                limits.update(words)
            denied.append(({t.text for t in body}, words))
    for sentence in about or sentences:
        limits |= {
            t.text
            for t in sentence
            if _is(t.text, "also") or _is(t.text, "condition") or _is(t.text, "weekday")
        }
    for sentence in about:
        labelled = _is(sentence[0].text, "label")
        clause: List[str] = []
        for tok in [*sentence, Token(COMMA, "o")]:
            if tok.text not in _PAUSES and not _is(tok.text, "joiner"):
                clause.append(tok.text)
                continue
            content = [w for w in clause if not _is(w, "lead")]
            if tail <= set(clause) and (
                labelled or any(_is(w, "strong") for w in clause)
            ):
                strong = True
            if content:
                labelled = False
            clause = []
    limits |= {t.text for t in tokens_of(fact) if _is(t.text, "also")}
    return _Evidence(strong, limits, denied)


def _denies_same(new: _Statement, old: _Statement) -> bool:
    """One says the other is not so: ``not allergic to nuts anymore``."""
    if new.negated == old.negated:
        return False
    a, b = [t.text for t in new.core], [t.text for t in old.core]
    if len(a) != len(b) or not a:
        return False
    changed = [(x, y) for x, y in zip(a, b) if x != y]
    if not changed:
        return True
    x, y = changed[0]
    return (
        len(changed) == 1
        and (new.helper or old.helper)
        and (x + "s" == y or y + "s" == x or {x, y} <= {"have", "has"})
    )


def _names_old(
    new: _Statement, old: _Statement, denied: List[Tuple[Set[str], Tuple[str, ...]]]
) -> bool:
    """The user named the old value as wrong: ``ochre, not teal``."""
    if new.negated or old.negated:
        return False
    a, b = [t.text for t in new.core], tuple(t.text for t in old.core)
    options = [(set(a), tuple(t.text for t in new.denied)), *denied]
    for spoken, no in options:
        keep = len(b) - len(no)
        if not no or keep < 1 or keep >= len(a) or b != (*a[:keep], *no):
            continue
        value = a[keep:]
        extra = [
            w
            for w in value
            if w not in no
            and (
                _is(w, "place")
                or _is(w, "condition")
                or _is(w, "weekday")
                or _is(w, "joiner")
                or w in _PAUSES
            )
        ]
        if set(value) <= spoken and len(value) <= len(no) + 2 and not extra:
            return True
    return False


def _same_slot(
    before: Optional[_Value], after: Optional[_Value], prior_time: Dict[str, str]
) -> bool:
    # A clock alone may select Tuesday's meeting if the new time still
    # says Tuesday. It must not select the same time on another day.
    if not before or not after:
        return False
    old, new = _times(before.tail), _times(after.tail)
    return prior_time.items() <= old.items() and all(
        k in prior_time or new.get(k) == v for k, v in old.items()
    )


def replaced_facts(fact: str, existing: Sequence[str], said: str = "") -> List[int]:
    """Indexes of the *existing* facts that *fact* replaces.

    *said* is the user's own message, which holds what a stored fact often drops:
    the value they called wrong, or that the new one is only for Fridays. When
    several stored facts differ from each other, which one was meant is unknown and
    none is replaced, unless the user named it.
    """
    new = _statement(fact)
    if new is None:
        return []
    value = new.value
    sentences = _sentences(said)
    prior = _correction_scope(new, sentences)
    if prior is None:
        return []
    evidence = _evidence(fact, value, [s.words for s in sentences])
    known = {t.text for t in tokens_of(fact)}
    out: Set[int] = set()
    owners: Set[str] = set()
    named: Set[Tuple[str, ...]] = set()
    changed: Dict[Tuple[str, ...], List[int]] = {}
    for i, text in enumerate(existing):
        old = _statement(text)
        if old is None or {prior.owner, old.owner} == {"the", "self"}:
            continue
        before = old.value
        if (
            before
            and prior.still_used
            and any(
                _mention_key(t.text) in prior.still_used and not _is(t.text, "timeword")
                for t in before.tail
            )
        ):
            continue
        if prior.time and not _same_slot(before, value, prior.time):
            continue
        if prior.amount and (
            not before or tuple(t.text for t in before.tail) != prior.amount
        ):
            continue
        seen = known | {t.text for t in tokens_of(text)}
        if any(_is(w, "also") or w not in seen for w in evidence.limits):
            continue
        if _denies_same(new, old) or _names_old(new, old, evidence.denied):
            out.add(i)
            owners.add(old.owner)
            if before is not None:
                named.add(tuple(t.text for t in _core(before.tail)))
            continue
        if value is None or before is None:
            continue
        if (value.subject, value.relation) != (before.subject, before.relation):
            continue
        if (
            (_is(value.relation, "timed") and _new_time(value, before))
            or (
                not _times(value.tail)
                and not _times(before.tail)
                and _new_number(value, before)
            )
            or _new_name(value, before, evidence.strong)
        ):
            key = tuple(t.text for t in _core(before.tail))
            changed.setdefault(key, []).append(i)
            owners.add(old.owner)
    # A shared amount alone cannot choose between "my" and "the" budget.
    if {"self", "the"} <= owners:
        return []
    if not out and len(changed) == 1:
        named = set(changed)
    for key in named:
        out.update(changed.get(key, ()))
    return sorted(out)
