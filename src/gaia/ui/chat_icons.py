# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The icon and hue each chat shows in the list.

The model that writes a chat's title also names one icon from :data:`ICONS`.
The hue comes from the icon's group here, never from the model. A chat with no
stored icon gets one from the words of its title when it is read.

The Agent UI draws the same names and hues (``src/utils/chatIcons.ts``).
"""

from __future__ import annotations

import re
import time
from typing import Any, Dict, Mapping, NamedTuple, Optional, Tuple

from .chat_search import fold

#: A chat nothing else fits, and one still waiting for its title.
DEFAULT_ICON = "chat"
NEUTRAL_HUE = "neutral"

#: hue: {icon: words that name it in a title}. ``*`` ends a word stem.
#: English first, then German, Spanish, Portuguese and Arabic.
_GROUPS: Dict[str, Dict[str, str]] = {
    # Office work
    "sky": {
        "document": "document* pdf report* contract* letter memo minutes dokument* bericht* vertrag* "
        "documento* informe* contrato* carta relatorio* مستند* تقرير* عقد رساله",
        "spreadsheet": "spreadsheet* excel csv xlsx tabelle* tabellenkalkulation planilla* planilha* جدول*",
        "presentation": "presentation* slide* deck powerpoint pptx prasentation* folien presentacion* "
        "diapositiva* apresentac* عرض*",
        "chart": "chart* graph* statistic* analytics dashboard* kpi* diagramm* statistik* grafico* "
        "estadistica* estatistica* احصاء*",
        "calendar": "calendar* schedule* appointment* meeting* agenda reminder* deadline* kalender* termin* "
        "calendario* reunion* reuniao cita موعد* اجتماع* تقويم*",
        "tasks": "todo* task* checklist* aufgabe* checkliste* tarea* tarefa* مهام",
        "work": "job* career* resume cv interview* salary hiring onboarding bewerbung* lebenslauf gehalt "
        "trabajo empleo curriculum entrevista* emprego trabalho وظيف* مقابل*",
        "legal": "legal law lawyer* court lawsuit rights patent* license* recht* anwalt* gesetz* ley abogado* "
        "advogado* قانون*",
    },
    # Computers, study and ideas
    "violet": {
        "code": "code coding python javascript typescript java rust sql api script* function* program* regex "
        "html css git docker refactor* skript* codigo programar funcion* funcao بايثون برمج*",
        "bug": "bug* error* crash* debug* traceback exception* fehler* absturz* errores falla* erro erros خطا",
        "computer": "computer* laptop* windows linux mac printer* wifi router* driver* install* gpu cpu rechner "
        "drucker* computador* ordenador* impresora* impressora* حاسوب كمبيوتر طابع*",
        "web": "website* web browser* url html5 homepage webseite* internetseite sitio pagina موقع",
        "security": "security password* privacy encrypt* firewall phishing sicherheit passwort* seguridad "
        "contrasena* seguranca senha* امان",
        "science": "science physics chemistry biology astronomy experiment* planet* quantum physik chemie "
        "biologie wissenschaft fisica quimica biologia ciencia* فيزياء كيمياء علوم",
        "study": "study homework exam* essay* lesson* course* learn* school university quiz hausaufgabe* "
        "prufung* lernen schule estudi* examen* tarea deberes estudar prova escola دراس* امتحان مدرس*",
        "math": "math* algebra calculus equation* geometry probability mathe* gleichung* matematica* ecuacion* "
        "equac* رياضيات معادل*",
        "idea": "idea* brainstorm* naming slogan* idee* ideia* فكر* افكار",
    },
    # Talking to people, in any language
    "teal": {
        "mail": "email* mail* inbox newsletter* gmail outlook correo* mensagem بريد ايميل",
        "message": "message* reply sms text whatsapp slack discord nachricht* mensaje* رسائل",
        "call": "call phone telephone anruf* telefon* llamada* telefone ligacao مكالم* هاتف",
        "translate": "translat* ubersetz* traduc* traduz* ترجم*",
        "news": "news headline* nachrichten noticia* اخبار",
    },
    # Getting out
    "moss": {
        "travel": "travel* trip* flight* hotel* vacation* holiday* itinerary visa airport reise* flug urlaub "
        "viaj* vuelo* vacacion* viag* voo ferias رحل* سفر فندق",
        "car": "car cars vehicle* tire* engine garage auto autos reifen carro* coche* pneu* سيار*",
        "weather": "weather forecast rain storm* wetter regen clima tiempo tempo chuva طقس",
        "nature": "garden* plant* tree* flower* hik* tomato* garten* pflanz* wander* jardin* planta* حديق* نبات*",
        "pet": "dog dogs cat cats puppy kitten* pet pets vet hund* katze* perro* gato* cachorro* mascota* "
        "كلب قط*",
        "sport": "sport* gym workout* running marathon football soccer tennis yoga fitness training* fussball "
        "lauf* futbol futebol treino entrenamiento رياض* تمرين",
    },
    # Home and money
    "coral": {
        "money": "money budget* tax taxes invoice* invest* loan* mortgage* bank* expense* savings steuer* "
        "rechnung* geld kredit* dinero impuesto* factura* presupuesto dinheiro imposto* fatura* orcamento "
        "ميزاني* ضريب* فاتور* مال",
        "shopping": "shop* buy* gift gifts price* order* kauf* einkauf* geschenk* compra* regalo* "
        "presente* شراء تسوق هدي*",
        "food": "recipe* cook* dinner lunch breakfast food meal* bak* cake* pasta rezept* koch* essen kuchen "
        "receta* cocina* cena comida receita* cozinh* jantar وصف* طبخ عشاء",
        "home": "home house apartment* rent furniture kitchen bedroom paint haus wohnung* miete mobel casa "
        "apartamento* alquiler aluguel muebles بيت منزل شق*",
        "repair": "repair* leak* plumb* faucet* drill* reparatur* reparier* repara* conserto consertar "
        "اصلاح",
    },
    # People and play
    "rose": {
        "health": "health* doctor* symptom* sleep pain medicine headache* diet gesundheit arzt schlaf* "
        "salud medico* dolor saude dormir صح* طبيب نوم",
        "family": "family kids child* baby parent* wedding* mom dad familie kind kinder hochzeit* familia "
        "hijo* boda filho* casamento عائل* اطفال زفاف",
        "party": "birthday* party celebration* christmas geburtstag* feier* weihnacht* cumpleanos fiesta* "
        "navidad aniversario festa* natal عيد حفل*",
        "music": "music song* guitar piano playlist* lyrics concert* musik lied* gitarre musica cancion* "
        "guitarra موسيق* اغني*",
        "photo": "photo* picture* image* camera foto* bild* imagen* imagem* صور*",
        "video": "video* movie* film* series youtube serie* pelicula* filme* فيلم فيديو",
        "art": "art drawing paint* sketch* logo* design* kunst zeichn* arte dibuj* desenh* فن رسم تصميم",
        "game": "game* chess puzzle* minecraft spiel* juego* jogo* لعب*",
        "writing": "poem* story stories novel blog* write writing letter gedicht* geschichte* roman poema* "
        "cuento* historia* escrib* escrev* قصيد* قصه",
    },
    NEUTRAL_HUE: {
        DEFAULT_ICON: "",
        "search": "research* compare comparison find recherche vergleich* buscar comparar pesquisa* بحث",
        "settings": "settings setup configur* einstellung* ajustes configurac* اعدادات",
    },
}

HUES: Tuple[str, ...] = tuple(_GROUPS)
#: icon: its group's hue.
ICONS: Dict[str, str] = {icon: hue for hue, group in _GROUPS.items() for icon in group}

_WORDS: Dict[str, str] = {}
_STEMS: Dict[str, str] = {}
for _group in _GROUPS.values():
    for _icon, _keywords in _group.items():
        for _keyword in _keywords.split():
            # The first icon to list a word keeps it.
            _table = _STEMS if _keyword.endswith("*") else _WORDS
            _table.setdefault(fold(_keyword.rstrip("*")), _icon)

_TOKEN = re.compile(r"[^\W_]+")
_ARABIC_PREFIX = re.compile(r"^(?:وال|بال|لل|ال)(?=\w{2})")
_RUNNER_PREFIX = re.compile(r"^\s*(?:Schedule|Eval):", re.IGNORECASE)
#: Enough of a title to judge it by; a pasted one can run long.
_MAX_TITLE_CHARS = 300


def _icon_for_word(word: str) -> Optional[str]:
    if word in _WORDS:
        return _WORDS[word]
    # The longest stem wins: "tabellenkalkulation" before "tabelle".
    for end in range(len(word), 2, -1):
        if word[:end] in _STEMS:
            return _STEMS[word[:end]]
    return None


def icon_from_title(title: Optional[str]) -> Optional[str]:
    """The icon *title*'s own words name, or None when none of them does.

    The icon with the most matching words wins; a tie goes to the first word.
    """
    text = fold(_RUNNER_PREFIX.sub("", (title or "")[:_MAX_TITLE_CHARS]))
    hits: Dict[str, int] = {}
    for token in _TOKEN.findall(text):
        icon = _icon_for_word(_ARABIC_PREFIX.sub("", token)) or _icon_for_word(token)
        if icon:
            hits[icon] = hits.get(icon, 0) + 1
    return max(hits, key=lambda icon: hits[icon]) if hits else None


# ── The model's reply ────────────────────────────────────────────────────────

#: Added to the title prompt. The title keeps line 1, so a reply that ignores
#: this is still a title.
PROMPT = (
    "Then, on a second line, write the one word from this list that fits the "
    f"task best: {', '.join(ICONS)}."
)

#: How a model is asked, by ``ModelRequirement.title_style``: the rule after the
#: title instruction, and the prompt's last lines.
TITLE_STYLES: Dict[str, Tuple[str, str]] = {
    "title_then_icon": (f"{PROMPT}\n", "Title:"),
    "labelled_lines": (
        "",
        "Reply with exactly two lines:\nTitle: the title\n"
        f"Icon: one word from this list: {', '.join(ICONS)}",
    ),
    "title_only": ("", "Title:"),
}
DEFAULT_TITLE_STYLE = "title_then_icon"

_DECORATION = "\"'`*#-.,:;()[] \t"
_LABEL = re.compile(r"^icon\s*:\s*", re.IGNORECASE)
_TITLE_LABEL = re.compile(r"^\s*title\s*:\s*", re.IGNORECASE)


def _named_icon(text: str) -> Optional[str]:
    name = _LABEL.sub("", text.strip(_DECORATION)).strip(_DECORATION).casefold()
    return name if name in ICONS else None


def split_reply(content: str) -> Tuple[str, Optional[str]]:
    """The reply's title line, and the icon it named (None unless on the list)."""
    lines = [_TITLE_LABEL.sub("", line) for line in content[:2000].splitlines()]
    lines = [line for line in lines if line.strip()][:2]
    if not lines:
        return "", None
    first = lines[0].strip()
    if _LABEL.match(first) and _named_icon(first):
        # The icon came first, or alone.
        return (lines[1].strip() if len(lines) > 1 else ""), _named_icon(first)
    title, bar, tail = first.rpartition("|")
    if bar and title.strip() and _named_icon(tail):
        return title.strip(), _named_icon(tail)
    return first, _named_icon(lines[1]) if len(lines) > 1 else None


# ── What a chat shows ────────────────────────────────────────────────────────

#: Chats whose model title is still on its way, by when they were named. They
#: stay neutral, so the icon changes once, with the title.
_waiting: Dict[str, float] = {}
#: A title that never came (the turn was refused) stops holding the icon back.
_WAIT_LIMIT_S = 600.0


def wait_for_title(session_id: str) -> None:
    """Keep *session_id* neutral until its title is settled."""
    _waiting[session_id] = time.monotonic()


def title_settled(session_id: str) -> None:
    """The title came, or won't: the chat may show an icon from its words."""
    _waiting.pop(session_id, None)


def _is_waiting(session_id: Optional[str]) -> bool:
    since = _waiting.get(session_id or "")
    if since is None:
        return False
    if time.monotonic() - since > _WAIT_LIMIT_S:
        title_settled(session_id or "")
        return False
    return True


class ChatIcon(NamedTuple):
    """What the chat list draws beside a title."""

    name: str
    hue: str
    chosen: bool


def icon_of(session: Mapping[str, Any]) -> ChatIcon:
    """The icon a stored session shows. Writes nothing and asks no model."""
    # A name or hue this version doesn't know was saved by a newer GAIA.
    chosen = session.get("chosen_icon")
    if chosen in ICONS:
        hue = session.get("chosen_hue")
        return ChatIcon(chosen, hue if hue in HUES else ICONS[chosen], True)
    name = session.get("icon")
    if name not in ICONS:
        waiting = _is_waiting(session.get("id"))
        name = None if waiting else icon_from_title(session.get("title"))
        name = name or DEFAULT_ICON
    return ChatIcon(name, ICONS[name], False)
