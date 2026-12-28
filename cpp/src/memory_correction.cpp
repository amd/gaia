// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Whether a fact the user stated as a correction replaces a stored one: only when both are
// about the same thing and the value differs. A stale fact is a nuisance, a true one removed
// is lost, so anything less certain keeps both. Mirrors Python's memory_correction.py; both run
// tests/fixtures/memory_correction_cases.json, and a unit test compares the word tables.

#include "memory_correction.h"

#include <algorithm>
#include <cstdint>
#include <map>
#include <optional>
#include <regex>
#include <set>
#include <sstream>
#include <string_view>
#include <unordered_set>
#include <utility>

#include "text_util.h"

namespace gaia {
namespace detail {
namespace {

const char* const kWordTable =
    R"WORDS(self: i my me mine user users user's users' mein meine meinen meiner meines ich mi mis yo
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
)WORDS";

const char* const kSameWords =
    "favourite=favorite colour=color one=1 two=2 three=3 four=4 five=5 six=6 seven=7 eight=8 nine=9 "
    "ten=10 eleven=11 twelve=12 zwei=2 drei=3 vier=4 fünf=5 sechs=6 sieben=7 acht=8 neun=9 zehn=10 "
    "dos=2 tres=3 cuatro=4 cinco=5 seis=6 siete=7 ocho=8 nueve=9 diez=10";

constexpr size_t kMaxTokens = 40, kMaxValue = 8;

using Words = std::vector<std::string>;

Words split(const std::string& text) {
    std::istringstream in(text);
    Words out;
    for (std::string w; in >> w;) out.push_back(w);
    return out;
}

const std::map<std::string, std::unordered_set<std::string>, std::less<>>& wordClasses() {
    static const auto classes = [] {
        std::map<std::string, std::unordered_set<std::string>, std::less<>> out;
        std::istringstream in(kWordTable);
        for (std::string line; std::getline(in, line);) {
            const size_t colon = line.find(':');
            if (colon == std::string::npos) continue;
            const Words words = split(line.substr(colon + 1));
            out[line.substr(0, colon)] = {words.begin(), words.end()};
        }
        return out;
    }();
    return classes;
}

bool is(const std::string& word, std::string_view name) {
    const auto found = wordClasses().find(name);
    return found != wordClasses().end() && found->second.count(word) > 0;
}

// The relation a word states ("lives" is "live"), or "".
std::string relationOf(const std::string& word) {
    for (const char* name : {"is", "have", "habe", "hat", "tengo", "tiene", "use", "uses3", "need", "take", "cost",
                             "weigh", "start", "end", "open", "close", "leave", "arrive", "last", "live", "work",
                             "call", "amount", "run", "listen"}) {
        if (is(word, name)) return name;
    }
    return "";
}

struct Token {
    std::string text;
    char shape = 'o';  // U upper case, l lower case, d digit, o a script without case
};
using Tokens = std::vector<Token>;

Words texts(const Tokens& tokens) {
    Words out;
    for (const auto& t : tokens) out.push_back(t.text);
    return out;
}

const std::string kEnd = ".", kComma = ",", kColon = ":", kOther = "(";

bool pause(const std::string& word) { return word == kComma || word == kColon; }

bool digit(char32_t c) { return c >= U'0' && c <= U'9'; }
bool digitByte(char c) { return c >= '0' && c <= '9'; }

// ASCII and Latin-1 only: another script must match as written.
char32_t lower(char32_t c) {
    return (c >= U'A' && c <= U'Z') || (c >= 0xC0 && c <= 0xDE && c != 0xD7) ? c + 32 : c;
}

bool wordChar(char32_t c) {
    if (c < 0x80) return c == U'_' || digit(c) || (lower(c) >= U'a' && lower(c) <= U'z');
    for (const char32_t mark : {0xA0, 0xA1, 0xAB, 0xB7, 0xBB, 0xBF, 0x60C, 0x61B, 0x61F, 0x6D4}) {
        if (c == mark) return false;
    }
    return !(c >= 0x2000 && c <= 0x206F) && !(c >= 0x3000 && c <= 0x3002);
}

char shapeOf(char32_t c) {
    if (digit(c) || c == U'+' || c == U'-') return 'd';
    if (lower(c) != c) return 'U';
    return (c >= U'a' && c <= U'z') || (c >= 0xDF && c <= 0xFF) ? 'l' : 'o';
}

// Invalid bytes become U+FFFD, one each.
std::u32string decode(const std::string& text) {
    std::u32string out;
    for (size_t i = 0; i < text.size();) {
        const unsigned char lead = static_cast<unsigned char>(text[i]);
        const size_t n = lead < 0x80 ? 1 : lead >= 0xC2 && lead < 0xE0 ? 2 : (lead & 0xF0) == 0xE0 ? 3
                         : lead >= 0xF0 && lead < 0xF5 ? 4 : 0;
        char32_t c = n == 1 ? lead : n == 2 ? lead & 0x1F : n == 3 ? lead & 0x0F : lead & 0x07;
        bool ok = n > 0 && i + n <= text.size();
        for (size_t k = 1; ok && k < n; ++k) {
            const unsigned char next = static_cast<unsigned char>(text[i + k]);
            ok = (next & 0xC0) == 0x80;
            c = (c << 6) | (next & 0x3F);
        }
        i += ok ? n : 1;
        if (!ok) c = 0xFFFD;
        if (c == 0x2018 || c == 0x2019) c = U'\'';
        if (c >= 0x660 && c <= 0x669) c = U'0' + (c - 0x660);
        out.push_back(c);
    }
    return out;
}

void append(std::string& out, char32_t c) {
    if (c < 0x80) {
        out.push_back(static_cast<char>(c));
    } else if (c < 0x800) {
        out.push_back(static_cast<char>(0xC0 | (c >> 6)));
        out.push_back(static_cast<char>(0x80 | (c & 0x3F)));
    } else if (c < 0x10000) {
        out.push_back(static_cast<char>(0xE0 | (c >> 12)));
        out.push_back(static_cast<char>(0x80 | ((c >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (c & 0x3F)));
    } else {
        out.push_back(static_cast<char>(0xF0 | (c >> 18)));
        out.push_back(static_cast<char>(0x80 | ((c >> 12) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | ((c >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (c & 0x3F)));
    }
}

bool among(char32_t c, std::u32string_view set) { return set.find(c) != std::u32string_view::npos; }

Tokens scan(const std::u32string& text) {
    Tokens out;
    const size_t n = text.size();
    for (size_t i = 0; i < n;) {
        const char32_t c = text[i];
        const bool sign = (c == U'+' || c == U'-') && i + 1 < n && digit(text[i + 1]) &&
                          (i == 0 || among(text[i - 1], U" \t\n"));
        if (!wordChar(c) && !sign) {
            if (among(c, U".!?\n\u061F\u06D4\u3002")) out.push_back({kEnd, 'o'});
            else if (c == U':') out.push_back({kColon, 'o'});
            else if (among(c, U",;\u060C\u061B\u2013\u2014")) out.push_back({kComma, 'o'});
            else if (among(c, U"()[]{}")) out.push_back({kOther, 'o'});
            else if (among(c, U"%$&")) out.push_back({std::string(1, static_cast<char>(c)), 'o'});
            ++i;
            continue;
        }
        size_t j = i + 1;
        while (j < n) {
            if (wordChar(text[j])) {
                ++j;
                continue;
            }
            const char32_t after = j + 1 < n ? text[j + 1] : U' ';
            if ((among(text[j], U"-./'@") && wordChar(after)) ||
                (among(text[j], U",:") && digit(text[j - 1]) && digit(after))) {
                j += 2;
            } else {
                break;
            }
        }
        while (j < n && (text[j] == U'+' || text[j] == U'#') && !digit(text[j - 1])) ++j;
        std::string word;
        for (size_t k = i; k < j; ++k) append(word, lower(text[k]));
        out.push_back({word, shapeOf(c)});
        i = j;
    }
    return out;
}

// "doesn't" as "does", "not"; empty when the word is no contraction.
Words contraction(const std::string& word) {
    if (word == "cannot" || word == "can't") return {"can", "not"};
    if (word == "won't") return {"will", "not"};
    if (endsWith(word, "n't")) return {word.substr(0, word.size() - 3), "not"};
    static const std::vector<std::pair<std::string, std::string>> endings = {
        {"'m", "is"}, {"'re", "are"}, {"'ve", "have"}};
    for (const auto& [suffix, full] : endings) {
        if (endsWith(word, suffix)) return {word.substr(0, word.size() - suffix.size()), full};
    }
    for (const char* w : {"it's", "that's", "he's", "she's", "who's", "there's"}) {
        if (word == w) return {word.substr(0, word.size() - 2), "is"};
    }
    return {};
}

Tokens tokensOf(const std::string& text) {
    static const std::map<std::string, std::string> same = [] {
        std::map<std::string, std::string> out;
        for (const auto& pair : split(kSameWords)) {
            const size_t eq = pair.find('=');
            out[pair.substr(0, eq)] = pair.substr(eq + 1);
        }
        return out;
    }();
    Tokens out;
    for (auto& tok : scan(decode(text))) {
        const auto alias = same.find(tok.text);
        const std::string word = alias == same.end() ? tok.text : alias->second;
        const Words parts = contraction(word);
        if (!parts.empty()) {
            for (const auto& part : parts) out.push_back({part, tok.shape});
        } else if ((word == "am" || word == "pm" || word == "a.m" || word == "p.m" || word == "\xD8\xB5" ||
                    word == "\xD9\x85") &&
                   !out.empty() && !out.back().text.empty() && digitByte(out.back().text.back())) {
            for (const char c : word) {
                if (c != '.') out.back().text.push_back(c);
            }
            out.back().shape = 'd';
        } else if (word == "am" && (out.empty() || out.back().text == kEnd || pause(out.back().text) ||
                                    out.back().text == "i")) {
            out.push_back({"is", tok.shape});
        } else {
            out.push_back({word, tok.shape});
        }
    }
    return out;
}

struct Sentence {
    Tokens words;
    bool question;
};

std::vector<Sentence> sentencesOf(const std::string& said) {
    // Split before tokenizing so "p.m., or ...?" stays one question.
    std::vector<Sentence> out;
    const std::u32string text = decode(said);
    std::string sentence;
    bool question = false;
    for (size_t i = 0; i < text.size(); ++i) {
        append(sentence, text[i]);
        question = question || among(text[i], U"?\u061F");
        const bool last = i + 1 == text.size();
        if (!last && !(among(text[i], U".!?\u061F\u06D4\u3002") && among(text[i + 1], U" \t\r\n"))) continue;
        // Each line needs its own correction. A question can wrap across lines.
        std::istringstream lines(sentence);
        std::string line;
        while (std::getline(lines, line)) {
            Tokens words;
            for (const auto& t : tokensOf(line)) {
                if (t.text != kEnd) words.push_back(t);
            }
            if (!words.empty()) out.push_back({std::move(words), question});
        }
        sentence.clear();
        question = false;
    }
    return out;
}

Tokens slice(const Tokens& t, size_t from, size_t to) {
    return Tokens(t.begin() + static_cast<std::ptrdiff_t>(from), t.begin() + static_cast<std::ptrdiff_t>(to));
}

// "X is ochre, not teal" into "X is ochre" and "teal".
std::pair<Tokens, Tokens> splitDenied(const Tokens& t) {
    for (size_t i = 1; i < t.size(); ++i) {
        const std::string following = i + 1 < t.size() ? t[i + 1].text : "";
        if (t[i].text == kComma && is(following, "not")) {
            size_t start = i + 2;
            if (start < t.size() && is(t[start].text, "longer")) ++start;
            return {slice(t, 0, i), slice(t, std::min(start, t.size()), t.size())};
        }
        if ((t[i].text == "instead" && following == "of") || (t[i].text == "rather" && following == "than")) {
            return {slice(t, 0, i), slice(t, i + 2, t.size())};
        }
        if (t[i].text == "statt") return {slice(t, 0, i), slice(t, i + 1, t.size())};
    }
    return {t, {}};
}

Tokens coreOf(const Tokens& tokens) {
    Tokens out;
    for (const auto& t : tokens) {
        if (!is(t.text, "self") && !is(t.text, "the") && !is(t.text, "now")) out.push_back(t);
    }
    return out;
}

struct Value {
    Words subject;
    Words head;  // the subject up to a phrase about it: "model" in "the model I test with"
    std::string relation;
    bool moved = false;
    Tokens tail;
};

struct Statement {
    Tokens core;
    bool negated = false;
    bool helper = false;  // "not" came with "do", so the verb lost its ending
    Tokens denied;
    char owner = ' ';  // t "the", s the user's: "the" car need not be "my" car
    std::optional<Value> value;
};

Words headOf(const Words& words) {
    Words out;
    for (const auto& word : words) {
        if (is(word, "place") || (!out.empty() && is(word, "who"))) break;
        if (!is(word, "self") && !is(word, "the")) out.push_back(word);
    }
    return out;
}

bool contains(const std::vector<size_t>& at, bool (*test)(size_t, size_t), size_t mark) {
    return std::any_of(at.begin(), at.end(), [&](size_t i) { return test(i, mark); });
}

// The one "subject relation value" the words state, or nullopt.
std::optional<Value> valueOf(const Tokens& tokens) {
    const Words words = texts(tokens);
    const size_t n = words.size();
    std::vector<size_t> at;
    for (size_t i = 0; i < n; ++i) {
        if (!relationOf(words[i]).empty() && !is(words[i], "weak")) at.push_back(i);
    }
    for (size_t i = 0; at.empty() && i < n; ++i) {
        if (relationOf(words[i]).empty()) continue;
        for (size_t k = i; k < n; ++k) {
            if (!relationOf(words[k]).empty()) at.push_back(k);
        }
    }
    Value v;
    size_t start = 0, end = 0;
    size_t move = 0;
    while (move < n && !is(words[move], "move")) ++move;
    if (move < n) {
        size_t to = move + 1;
        while (to < n && words[to] != "to" && words[to] != "for" && words[to] != "auf") ++to;
        if (to >= n || contains(at, [](size_t i, size_t m) { return i > m; }, move)) return std::nullopt;
        if (to != move + 1 && words[move + 1] != "from") return std::nullopt;
        start = move;
        while (start > 0 && is(words[start - 1], "auxiliary")) --start;
        if (contains(at, [](size_t i, size_t m) { return i < m; }, start)) return std::nullopt;
        v.relation = "is";
        v.moved = true;
        end = to + 1;
    } else if (at.size() == 1) {
        start = at[0];
        end = start + 1;
        v.relation = relationOf(words[start]);
    } else if (at.empty()) {
        // "Favorite color: teal", or Arabic's "my meeting, the hour 9:05".
        start = 1;
        while (start < n && words[start] != kColon && !is(words[start], "zerocopula")) ++start;
        if (start >= n) return std::nullopt;
        v.relation = "is";
        end = start + (words[start] == kColon ? 1 : 0);
    } else {
        return std::nullopt;
    }

    v.subject = texts(coreOf(slice(tokens, 0, start)));
    if (!v.subject.empty() && (v.subject[0] == "next" || v.subject[0] == "upcoming")) {
        v.subject.erase(v.subject.begin());
    }
    for (size_t i = 0; i < start; ++i) {
        if (is(words[i], "indefinite") || is(words[i], "unclear") || pause(words[i])) return std::nullopt;
    }
    if (v.subject.empty() && (is(v.relation, "third") || is(words[start], "third") || v.moved)) return std::nullopt;
    v.head = headOf(Words(words.begin(), words.begin() + static_cast<std::ptrdiff_t>(start)));

    for (size_t i = end; i < n; ++i) {
        if (!is(words[i], "now")) v.tail.push_back(tokens[i]);
    }
    if (!v.tail.empty() && v.relation == "is" && is(v.tail[0].text, "called")) {
        v.relation = "call";
        v.tail.erase(v.tail.begin());
    }
    if (v.relation == "live" || v.relation == "work") {
        const std::string first = v.tail.empty() ? "" : v.tail[0].text;
        if (v.relation == "live" ? first != "in" && first != "en" : first != "at" && first != "bei") {
            return std::nullopt;
        }
        v.tail.erase(v.tail.begin());
    }
    if (v.tail.empty() || v.tail.size() > kMaxValue) return std::nullopt;
    return v;
}

// "Teal is my favorite color" read as "my favorite color is teal".
std::optional<Value> turned(std::optional<Value> v) {
    if (!v || v->relation != "is" || v->subject.empty() || !is(v->tail[0].text, "self")) return v;
    const Words core = texts(coreOf(v->tail));
    if (std::none_of(core.begin(), core.end(), [](const std::string& w) { return is(w, "favorite"); })) return v;
    Value out;
    out.subject = out.head = core;
    out.relation = "is";
    for (const auto& w : v->subject) out.tail.push_back({w, ' '});
    return out;
}

std::optional<Statement> statementOf(const std::string& text) {
    Tokens tokens = tokensOf(text);
    size_t from = 0, to = tokens.size();
    while (from < to && (pause(tokens[from].text) || is(tokens[from].text, "lead"))) ++from;
    while (to > from && tokens[to - 1].text == kEnd) --to;
    if (from == to || to - from > kMaxTokens) return std::nullopt;
    tokens = slice(tokens, from, to);
    for (const auto& t : tokens) {
        if (t.text == kEnd || t.text == kOther) return std::nullopt;
    }
    auto [body, denied] = splitDenied(tokens);
    Statement s;
    s.denied = coreOf(denied);
    s.owner = is(body[0].text, "the") ? 't' : is(body[0].text, "self") ? 's' : ' ';
    Tokens kept;
    for (const auto& tok : body) {
        if (is(tok.text, "not")) {
            s.negated = true;
            if (!kept.empty() &&
                (kept.back().text == "do" || kept.back().text == "does" || kept.back().text == "did")) {
                kept.pop_back();
                s.helper = true;
            }
            continue;
        }
        if (s.negated && is(tok.text, "longer")) continue;
        kept.push_back(tok);
    }
    s.core = coreOf(kept);
    if (!s.negated) s.value = turned(valueOf(kept));
    return s;
}

bool hasDigit(const std::string& word) { return std::any_of(word.begin(), word.end(), digitByte); }

// The clock time, weekday and date a value names; nullopt if it says more.
using TimeParts = std::map<std::string, std::string>;

const std::regex& clockPattern() {
    static const std::regex clock(
        "[0-9]{1,2}[:.][0-9]{2}(?:am|pm|\xD8\xB5|\xD9\x85)?|[0-9]{1,2}(?:am|pm|\xD8\xB5|\xD9\x85)");
    return clock;
}

std::optional<TimeParts> timesOf(const Tokens& tail) {
    static const std::regex day("[0-9]{1,2}(?:st|nd|rd|th)?"), year("(?:19|20)[0-9]{2}"), date("[0-9]{4}-[0-9]{2}-[0-9]{2}");
    constexpr size_t kLongest = 16;  // std::regex recurses per character
    std::map<std::string, std::string> out;
    const Words words = texts(tail);
    for (size_t i = 0; i < words.size(); ++i) {
        const std::string& word = words[i];
        const bool shortWord = word.size() <= kLongest;
        const auto matches = [&](const std::regex& shape) { return shortWord && std::regex_match(word, shape); };
        bool byMonth = false;
        for (size_t k = i > 2 ? i - 2 : 0; k < std::min(words.size(), i + 3); ++k) {
            if (k != i && is(words[k], "month")) byMonth = true;
        }
        const std::string next = i + 1 < words.size() ? words[i + 1] : "";
        std::string kind;
        if (matches(clockPattern()) || is(word, "clock")) kind = "clock";
        else if (is(word, "weekday")) kind = "weekday";
        else if (is(word, "month")) kind = "month";
        else if (matches(date)) kind = "day";
        else if (matches(day) && byMonth) kind = "day";
        else if (matches(day) && ((i > 0 && is(words[i - 1], "clockword")) || next == "uhr" || next == "o'clock"))
            kind = "clock";
        else if (matches(year)) kind = "year";
        else if (is(word, "timeword")) continue;
        else return std::nullopt;
        if (!out.emplace(kind, word).second) return std::nullopt;
    }
    if (out.empty()) return std::nullopt;
    return out;
}

// Whether `fresh` gives another time and repeats every part `old` had.
bool newTime(const Value& fresh, const Value& old) {
    const auto after = timesOf(fresh.tail), before = timesOf(old.tail);
    if (!after || !before) return false;
    size_t changed = 0;
    for (const auto& [kind, word] : *before) {
        const auto found = after->find(kind);
        if (found == after->end()) return false;
        if (found->second != word) ++changed;
    }
    if (changed <= 1 || fresh.moved) return changed > 0;
    // Another weekday at another hour can be a second slot; a dated event moved.
    return before->count("day") > 0;
}

// The word with each number as "#": "build-64" is "build-#".
std::string maskOf(const std::string& word) {
    std::string out;
    size_t i = word.find_first_not_of("+-");
    while (i < word.size()) {
        if (!digitByte(word[i])) {
            out.push_back(word[i++]);
            continue;
        }
        out.push_back('#');
        while (i < word.size() &&
               (digitByte(word[i]) || (std::string_view("-.:/,").find(word[i]) != std::string_view::npos &&
                                       i + 1 < word.size() && digitByte(word[i + 1])))) {
            ++i;
        }
    }
    return out;
}

// '@' for an email address, '#' for a mix such as BA117, else 0.
char codeKind(const std::string& word) {
    if (word.find('@') != std::string::npos) return '@';
    bool letters = false;
    for (const char32_t c : decode(word)) letters = letters || (!digit(c) && wordChar(c));
    return letters && hasDigit(word) ? '#' : 0;
}

// Whether the values are the same words around one other number.
bool newNumber(const Value& fresh, const Value& old) {
    const Tokens &a = fresh.tail, &b = old.tail;
    if (a.size() != b.size()) return false;
    std::vector<size_t> changed;
    for (size_t i = 0; i < a.size(); ++i) {
        if (a[i].text != b[i].text) changed.push_back(i);
    }
    if (changed.size() != 1) return false;
    const std::string &x = a[changed[0]].text, &y = b[changed[0]].text;
    const std::string& r = fresh.relation;
    if ((r == "have" || r == "habe" || r == "hat" || r == "tengo" || r == "tiene") && a[0].text != x) return false;
    if (changed[0] > 0 && is(a[changed[0] - 1].text, "spot") && codeKind(x) == '#' && codeKind(y) == '#') {
        return true;  // from gate C4 to gate D11
    }
    return hasDigit(x) && hasDigit(y) && maskOf(x) == maskOf(y);
}

template <typename Test>
bool every(const Tokens& a, const Tokens& b, Test test) {
    return std::all_of(a.begin(), a.end(), test) && std::all_of(b.begin(), b.end(), test);
}

// Whether a thing that has one name, home or favorite color got another.
bool newName(const Value& fresh, const Value& old, bool strong) {
    const Tokens &a = fresh.tail, &b = old.tail;
    if (!every(a, b, [](const Token& t) {
            return !pause(t.text) && !is(t.text, "indefinite") && !is(t.text, "joiner") && !is(t.text, "place") &&
                   !is(t.text, "weekday") && !is(t.text, "month");
        })) {
        return false;
    }
    if (texts(a) == texts(b)) return false;
    const bool named = a[0].shape == 'U' && b[0].shape == 'U' && a.size() <= 4 && b.size() <= 4;
    if (fresh.relation == "live" || fresh.relation == "work" || fresh.relation == "call") return strong && named;
    if (fresh.relation != "is" || fresh.moved || old.moved) return false;
    const bool colors = every(a, b, [](const Token& t) { return is(t.text, "color") || is(t.text, "shade"); });
    const Words& head = fresh.head;
    const std::string last = head.empty() ? "" : head.back();
    if (is(last, "namekind")) return strong && named;
    const auto has = [&](std::string_view name) {
        return std::any_of(head.begin(), head.end(), [&](const std::string& w) { return is(w, name); });
    };
    if (has("favoritecolor") || (has("favorite") && has("colorkind"))) {
        // "My favorite color is calming" says something else about it.
        return colors;
    }
    if (colors && strong) return true;
    if (is(last, "kind") && a.size() == 1 && b.size() == 1) {
        const char code = codeKind(a[0].text);
        return (code && code == codeKind(b[0].text)) || (named && last == "codename");
    }
    if (last == "address") {
        const auto street = [](const Tokens& t) {
            return t[0].shape == 'd' && std::any_of(t.begin(), t.end(), [](const Token& w) { return w.shape == 'U'; });
        };
        return street(a) && street(b);
    }
    return last == "number" && every(a, b, [](const Token& t) { return t.shape == 'd'; });
}

struct Denial {
    std::set<std::string> spoken;
    Words words;
};

struct Evidence {
    bool strong = false;           // the user's own words say this value is a change
    std::set<std::string> limits;  // words of theirs that add or limit rather than replace
    std::vector<Denial> denied;
};

std::set<std::string> setOf(const Tokens& tokens) {
    std::set<std::string> out;
    for (const auto& t : tokens) out.insert(t.text);
    return out;
}

bool within(const std::set<std::string>& part, const std::set<std::string>& whole) {
    return std::includes(whole.begin(), whole.end(), part.begin(), part.end());
}

// "Don't update ... now" refuses a change. "I don't drink coffee anymore" states one.
bool refusesEdit(const Tokens& words) {
    bool negated = false;
    for (const auto& t : words) {
        negated = negated || is(t.text, "refusal");
        if (negated && is(t.text, "edit")) return true;
    }
    return false;
}

// A polite request to update, as distinct from a request to check.
bool asksForEdit(const Tokens& words) {
    Words lead;
    const size_t start = words.size() >= 2 && (words[0].text == "hi" || words[0].text == "hello") &&
                         words[1].text == kComma ? 2 : 0;
    for (size_t i = start; i < words.size() && i < start + 5; ++i) {
        if (words[i].text != "please") lead.push_back(words[i].text);
    }
    return lead.size() >= 3 && is(lead[0], "request") && lead[1] == "you" && is(lead[2], "edit");
}

// Normalize "I use" and "uses" with the same vocabulary as valueOf.
std::string correctionWord(const Token& t) {
    auto relation = relationOf(t.text);
    return relation.empty() ? t.text : relation;
}

// Check the object of "could you change X to Y?", not an example or label.
bool targetsFact(const Tokens& words, const std::optional<Value>& value) {
    if (!value) return false;
    auto start = std::find_if(words.begin(), words.end(), [](const Token& t) { return is(t.text, "edit"); });
    if (start == words.end() || ++start == words.end() || start->text == "me") return false;
    const auto end = std::find_if(start, words.end(), [](const Token& t) {
        return t.text == kComma || is(t.text, "joiner");
    });
    // Never drop a qualifier after the requested value.
    if (end != words.end()) {
        if (words.end() - end > 3) return false;
        const Words suffix = texts(Tokens(end, words.end()));
        if (suffix != Words{kComma, "please"} && suffix != Words{kComma, "thanks"} &&
            suffix != Words{kComma, "thank", "you"}) return false;
    }
    const auto to = std::find_if(start, end, [](const Token& t) { return t.text == "to"; });
    if (to == end) return false;
    const auto timed = timesOf(value->tail);
    const auto stop = timed && to - start >= 2 && (to - 2)->text == "from" ? to - 2 : to;
    if (texts(coreOf(Tokens(start, stop))) != value->subject) return false;
    const Tokens replacement(to + 1, end);
    if (timed) return timesOf(replacement) == timed;
    return texts(replacement) == texts(value->tail);
}

// The subject and value must occur in the same clause with the same polarity.
// "The GPU uses build-64, the CPU uses build-32" does not assign 64 to the CPU.
bool supportsClause(const Tokens& body, const std::set<std::string>& needed, bool negated) {
    std::set<std::string> clause;
    bool negative = false;
    for (const auto& t : body) {
        if (t.text == kComma || is(t.text, "joiner")) {
            if (negative == negated && within(needed, clause)) return true;
            clause.clear();
            negative = false;
        } else {
            clause.insert(correctionWord(t));
            negative = negative || is(t.text, "not");
        }
    }
    return negative == negated && within(needed, clause);
}

// If the saved wording omits a person, place or period, keep the old fact.
// Only let the framing of a correction disappear, even for a denial or a number.
bool keepsScope(const Tokens& body, const Statement& fact, const std::set<std::string>& needed,
                bool request) {
    std::set<std::string> kept;
    for (const auto& t : fact.core) kept.insert(correctionWord(t));
    const bool directed = request || targetsFact(body, fact.value);
    const auto allowed = [&](const std::string& w) {
        return kept.count(w) || pause(w) || is(w, "self") || is(w, "the") || is(w, "is") ||
               is(w, "now") || is(w, "lead") || is(w, "gate") || is(w, "edit") || is(w, "not") ||
               is(w, "longer") || is(w, "framing") || (request && (is(w, "request") || w == "you")) ||
               (directed && w == "to");
    };
    Tokens clause;
    const auto explained = [&]() {
        if (clause.size() == 2 && clause[0].text == "thank" && clause[1].text == "you") return true;
        std::set<std::string> words;
        for (const auto& t : clause) words.insert(correctionWord(t));
        if (std::all_of(words.begin(), words.end(), allowed)) return true;
        // A separate assignment can coexist with the correction, e.g.
        // "the GPU uses build-16, the CPU uses build-64".
        if (within(needed, words) || !fact.value) return false;
        const auto other = valueOf(clause);
        return other && !other->subject.empty() && other->relation == fact.value->relation &&
               other->subject != fact.value->subject;
    };
    for (const auto& t : body) {
        if (t.text == kComma || is(t.text, "joiner")) {
            if (!explained()) return false;
            clause.clear();
        } else if (!clause.empty() || (!is(t.text, "lead") && !pause(t.text))) {
            clause.push_back(t);
        }
    }
    return explained();
}

// "From 9:05 to 10:15" and "10:15, not 9:05" both identify the old slot.
// Omitted words can narrow a time to one person or occasion.
bool scheduleScope(const Tokens& body, Tokens denied, const std::set<std::string>& needed, bool request,
                   TimeParts& previous) {
    for (size_t i = 0; i + 1 < body.size(); ++i) {
        if (body[i].text == "for" && body[i + 1].text == "now") return false;
        if (body[i].text == "from" && i + 3 < body.size() && body[i + 2].text == "to") {
            if (!denied.empty() || !needed.count(body[i + 3].text)) return false;
            denied = {body[i + 1]};
        }
    }
    if (!denied.empty()) {
        const auto old = timesOf(denied);
        if (!old || (!previous.empty() && previous != *old)) return false;
        previous = *old;
    }
    for (size_t i = 0; i < body.size(); ++i) {
        const auto word = correctionWord(body[i]);
        if ((word == "was" || word == "got") && i + 1 < body.size() && is(body[i + 1].text, "move")) continue;
        if (needed.count(word) || pause(word) || (request && is(word, "request"))) continue;
        if (std::any_of(previous.begin(), previous.end(), [&](const auto& item) { return item.second == word; })) continue;
        if (!is(word, "self") && !is(word, "the") && !is(word, "is") && !is(word, "now") &&
            !is(word, "timeword") && !is(word, "move") && !is(word, "lead") && !is(word, "edit") &&
            !is(word, "gate") && !is(word, "scheduleword")) {
            return false;
        }
    }
    return true;
}

// A qualification may stand alone: "Only for March." or "It is for March."
// Don't borrow the date from "In March I start school" or "thanks for ...".
bool detachedLimit(const Tokens& words, bool question) {
    size_t i = 0;
    while (i < words.size()) {
        const auto& s = words[i].text;
        if (!is(s, "joiner") && s != "hi" && s != "hello" && s != "just" && s != kComma) break;
        ++i;
    }
    if (i + 1 < words.size() && is(words[i].text, "unclear") && is(words[i + 1].text, "is")) i += 2;
    if (i < words.size() && words[i].text == "just") ++i;
    if (i == words.size()) return false;
    const auto& first = words[i].text;
    if (question && (first == "when" || first == "may")) return false;
    if (is(first, "condition") || first == "starting" || first == "assuming") return true;
    if (words.size() - i > kMaxValue) return false;
    if (words.back().text == "only") return true;
    if (!is(first, "weekday") && !is(first, "month") && !is(first, "place") && !is(first, "period")) {
        return false;
    }
    // "work" is a noun in "for work", a verb in "in March I work ...".
    for (i += 2; i < words.size(); ++i) {
        if (!relationOf(words[i].text).empty() || is(words[i].text, "move")) return false;
    }
    return true;
}

// A model can turn either "my budget" or "the budget" into "budget".
bool spokenOwner(const Tokens& body, const std::optional<Value>& value, char& owner) {
    if (!value || value->subject.empty()) return true;
    for (size_t i = 1; i < body.size(); ++i) {
        if (body[i].text != value->subject.front()) continue;
        const auto& before = body[i - 1].text;
        const char named = is(before, "the") ? 't' : is(before, "self") ? 's' : ' ';
        if (named == ' ') continue;
        if (owner != ' ' && owner != named) return false;
        owner = named;
    }
    return true;
}

// Read "update X from A to B" or "X changed to B" only for this exact X and B.
std::optional<Words> amountChange(const Tokens& body, const std::optional<Value>& value) {
    if (!value || std::none_of(value->tail.begin(), value->tail.end(),
                               [](const Token& t) { return hasDigit(t.text); })) return std::nullopt;
    Words target{"to"};
    for (const auto& t : value->tail) target.push_back(t.text);
    if (body.size() < target.size()) return std::nullopt;
    const size_t end = body.size() - target.size();
    if (texts(slice(body, end, body.size())) != target) return std::nullopt;
    Tokens prefix = slice(body, 0, end);
    if (prefix.size() >= 2 && (prefix[0].text == "hi" || prefix[0].text == "hello") && prefix[1].text == kComma) {
        prefix = slice(prefix, 2, prefix.size());
    }
    if (prefix.size() >= 2 && prefix[1].text == kColon && is(prefix[0].text, "lead")) {
        prefix = slice(prefix, 2, prefix.size());
    }
    Words previous;
    for (size_t i = 0; i < prefix.size(); ++i) {
        if (prefix[i].text != "from") continue;
        previous = texts(slice(prefix, i + 1, prefix.size()));
        if (previous.empty() || previous.size() > kMaxValue) return std::nullopt;
        prefix = slice(prefix, 0, i);
        break;
    }
    if (!prefix.empty() && prefix.back().text == "changed") {
        prefix.pop_back();
    } else {
        prefix.erase(std::remove_if(prefix.begin(), prefix.end(),
                                    [](const Token& t) { return t.text == "please"; }), prefix.end());
        if (asksForEdit(prefix)) prefix = slice(prefix, 2, prefix.size());
        if (prefix.empty()) return std::nullopt;
        const auto& verb = prefix.front().text;
        if (verb != "update" && verb != "change" && verb != "set") return std::nullopt;
        prefix.erase(prefix.begin());
    }
    if (value->subject.empty() || texts(coreOf(prefix)) != value->subject) return std::nullopt;
    return previous;
}

// A leading zero or a dot can vary between mentions of the same time.
std::string mentionKey(std::string word) {
    if (word.empty() || word.size() > 16 || !digitByte(word.front()) ||
        !std::regex_match(word, clockPattern())) return word;
    std::replace(word.begin(), word.end(), '.', ':');
    if (word.size() > 1 && word[0] == '0' && digitByte(word[1])) word.erase(0, 1);
    return word;
}

// "We go back to the office on Monday" names a destination. Read
// through modifiers in "our early morning slot" before deciding.
bool returnToPlace(const Tokens& clause, size_t i, const std::optional<Value>& value) {
    if (i + 2 >= clause.size()) return false;
    const auto& prep = clause[i + 1].text;
    if (prep != "to" && prep != "at" && prep != "in") return false;
    if (std::none_of(clause.begin(), clause.begin() + i, [](const Token& t) {
            return t.text == "we" || t.text == "we'll";
        })) return false;
    bool named = false;
    for (size_t j = i + 2; j < clause.size(); ++j) {
        const auto& w = clause[j].text;
        if (w == "the" || w == "our" || w == "a") continue;
        if (is(w, "place")) break;
        if (is(w, "schedule") || is(w, "usual") ||
            (value && std::find(value->subject.begin(), value->subject.end(), w) != value->subject.end())) return false;
        if (hasDigit(w) || is(w, "period") || is(w, "month") || is(w, "weekday") || is(w, "condition") ||
            is(w, "later") || is(w, "clock")) break;
        named = true;
    }
    return named;
}

// "It's temporary" and "It goes back to normal" need not repeat the old value.
bool temporaryChange(const Tokens& clause, const std::optional<Value>& value) {
    bool subject = true, returning = false, usual = false, dated = false, change = false;
    for (size_t i = 0; i < clause.size(); ++i) {
        const auto& word = clause[i].text;
        if (word == "not") {
            const size_t next = i + 1 < clause.size() && clause[i + 1].text == "a" ? i + 2 : i + 1;
            return next < clause.size() && clause[next].text == "permanent";
        }
        if (is(word, "past") || is(word, "not") || word == "used") return false;
        // "It goes back next week" and "Next week it goes back" are
        // equivalent. A date alone could describe another appointment.
        const bool date = is(word, "weekday") || is(word, "period") || is(word, "month") ||
                          is(word, "condition") || is(word, "later");
        dated = dated || date;
        returning = returning || is(word, "return");
        usual = usual || is(word, "usual");
        change = change || is(word, "change");
        if (is(word, "return") && returnToPlace(clause, i, value)) return false;
        if (returning && (usual || dated)) return true;
        if (word == "back" && i && is(clause[i - 1].text, "resumption")) return true;
        if (usual && (is(word, "continuity") || word == "unchanged")) {
            return std::none_of(clause.begin() + i + 1, clause.end(),
                                [](const Token& t) { return is(t.text, "not"); });
        }
        // An end to the change differs from "It ends at 11:15".
        if (is(word, "expiry") || (change && is(word, "end"))) return true;
        // In "my temporary job" the subject still follows the adjective.
        if (is(word, "temporary") && subject && i && i + 1 < clause.size() &&
            (is(clause[i - 1].text, "possessive") || is(clause[i - 1].text, "the"))) continue;
        if (is(word, "temporary") ||
            (word == "only" && i + 1 < clause.size() &&
             (clause[i + 1].text == "for" || clause[i + 1].text == "lasts")) ||
            (word == "until" && (change || (i && clause[i - 1].text == "lasts"))) ||
            (word == "for" && i + 1 < clause.size() && clause[i + 1].text == "now")) return true;
        // "Next week we're back to normal" can qualify the change. "My flight
        // schedule is temporary" names another subject before the verb.
        if (returning || is(word, "is") || is(word, "resumption") || is(word, "last")) subject = false;
        if (!subject || date || is(word, "future") ||
            (i && is(clause[i - 1].text, "future") && endsWith(word, "ly")) ||
            is(word, "reference") || is(word, "change") || is(word, "usual") ||
            is(word, "possessive") || is(word, "the") || is(word, "lead") || is(word, "place")) continue;
        // The new value itself can be the subject, e.g. "10:15 is temporary".
        if (value && (std::find(value->subject.begin(), value->subject.end(), word) != value->subject.end() ||
                      (is(word, "schedule") && timesOf(value->tail)) ||
                      std::any_of(value->tail.begin(), value->tail.end(), [&](const Token& t) {
                          return mentionKey(word) == mentionKey(t.text);
                      }))) continue;
        return false;
    }
    return false;
}

// Record ongoing values. Stop the replacement if the change itself is temporary.
bool recordContinuingValues(const Tokens& words, const std::optional<Value>& value, std::set<std::string>& result) {
    // Another subject can share the value, e.g. rent or a morning bus.
    // "The default is still 9:05" can refer to the corrected fact.
    const auto unrelated = [&](const Tokens& clause) {
        if (clause.empty() || !value ||
            (!is(clause[0].text, "possessive") && !is(clause[0].text, "the"))) return false;
        const auto other = valueOf(clause);
        if (!other || other->subject.empty()) return false;
        for (const auto& subject : other->subject) {
            if (std::find(value->subject.begin(), value->subject.end(), subject) != value->subject.end() ||
                hasDigit(subject) || is(subject, "unclear")) return false;
        }
        return std::none_of(clause.begin(), clause.end(), [&](const Token& t) {
            return (is(t.text, "continuity") || is(t.text, "return") || is(t.text, "usual")) &&
                   !(t.text == "still" && is(clause[0].text, "possessive") && !timesOf(value->tail));
        });
    };
    Tokens clause;
    bool past = false;
    for (size_t i = 0; i <= words.size(); ++i) {
        const auto& word = i < words.size() ? words[i].text : kComma;
        if (word != kComma && !is(word, "joiner")) {
            past = past || is(word, "past") || is(word, "not") ||
                   (word == "to" && !clause.empty() && clause.back().text == "used");
            clause.push_back(words[i]);
            continue;
        }
        if (word == kComma && clause.size() == 1 && is(clause[0].text, "past")) continue;
        if (temporaryChange(clause, value)) return false;
        // "Do not change the 9:05 meeting" protects it. "Do not move it
        // back to 9:05" rejects that time as a destination.
        if (refusesEdit(clause)) {
            bool editing = false;
            for (const auto& t : clause) {
                if (editing && t.text == "to") break;
                editing = editing || is(t.text, "edit");
                result.insert(mentionKey(t.text));
            }
        } else if (!past && !unrelated(clause)) {
            for (const auto& t : clause) result.insert(mentionKey(t.text));
        }
        clause.clear();
        past = false;
    }
    return true;
}

struct Prior {
    std::set<std::string> stillUsed;
    char owner;
    TimeParts time;
    Words amount;
};

// Constrain a replacement to the previous time or amount named by the user.
std::optional<Prior> correctionScope(const Statement& fact, const std::vector<Sentence>& sentences) {
    Prior previous{{}, fact.owner, {}, {}};
    if (sentences.empty()) return previous;
    std::set<std::string> needed;
    for (const auto& t : fact.core) {
        if (!is(t.text, "is") && !is(t.text, "timeword") && !is(t.text, "move")) needed.insert(correctionWord(t));
    }
    if (needed.empty()) return std::nullopt;
    const bool schedule = fact.value && timesOf(fact.value->tail).has_value();
    bool matched = false;
    for (const auto& sentence : sentences) {
        const auto& words = sentence.words;
        // A refusal can undo a matching request in another sentence.
        const bool refused = refusesEdit(words);
        const auto [body, denied] = splitDenied(words);
        if (refused || !supportsClause(body, needed, fact.negated)) {
            if (refused) {
                std::set<std::string> spoken;
                for (const auto& t : words) spoken.insert(correctionWord(t));
                if (within(needed, spoken)) return std::nullopt;
            } else if (sentences.size() > 1 && detachedLimit(words, sentence.question)) {
                return std::nullopt;
            }
            if (!recordContinuingValues(words, fact.value, previous.stillUsed)) return std::nullopt;
            continue;
        }
        const bool request = asksForEdit(words);
        if ((sentence.question && !request) || !spokenOwner(body, fact.value, previous.owner)) return std::nullopt;
        const auto prior = schedule || !denied.empty() ? std::nullopt : amountChange(body, fact.value);
        if (prior) {
            if (!prior->empty() && !previous.amount.empty() && previous.amount != *prior) return std::nullopt;
            if (!prior->empty()) previous.amount = *prior;
        } else if (request && !targetsFact(body, fact.value)) {
            return std::nullopt;
        }
        for (size_t i = 0; i + 1 < body.size(); ++i) {
            if (body[i].text == "update" && body[i + 1].text == "me") return std::nullopt;
        }
        if (schedule) {
            if (!scheduleScope(body, denied, needed, request, previous.time)) return std::nullopt;
        } else if (!prior && !keepsScope(body, fact, needed, request)) {
            return std::nullopt;
        }
        if (sentences.size() == 1) return previous;
        for (const auto& t : words) {
            if (is(t.text, "gate") || t.text == "change" || t.text == "correct") matched = true;
        }
    }
    if (!matched) return std::nullopt;
    // Distinguish "500" from the shared "euros" in "500 euros" and "650 euros".
    for (const auto& t : fact.core) previous.stillUsed.erase(mentionKey(t.text));
    return previous;
}

// When only the old clock is named, a weekday on the old entry must
// still be present and unchanged in the new one.
bool sameSlot(const std::optional<Value>& before, const std::optional<Value>& after, const TimeParts& prior) {
    if (!before || !after) return false;
    const auto old = timesOf(before->tail), fresh = timesOf(after->tail);
    if (!old || !fresh || !std::includes(old->begin(), old->end(), prior.begin(), prior.end())) return false;
    for (const auto& [k, v] : *old) {
        if (!prior.count(k) && (!fresh->count(k) || fresh->at(k) != v)) return false;
    }
    return true;
}

Evidence evidenceOf(const Tokens& fact, const std::optional<Value>& value, const std::vector<Sentence>& sentences) {
    Evidence out;
    const std::set<std::string> tail = value ? setOf(value->tail) : std::set<std::string>();
    for (const auto& t : fact) {
        if (is(t.text, "strong")) out.strong = true;
        if (is(t.text, "also")) out.limits.insert(t.text);
    }
    std::vector<Sentence> about;
    for (const auto& sentence : sentences) {
        const auto& s = sentence.words;
        const bool relevant = tail.empty() || within(tail, setOf(s));
        if (!tail.empty() && relevant) about.push_back(sentence);
        const auto [body, no] = splitDenied(s);
        // Keep a limit such as "at work" that the save dropped. "Of" in "instead of" is outside the body.
        const auto negative = [](const Token& t) { return is(t.text, "not"); };
        if (relevant && (!no.empty() || std::any_of(body.begin(), body.end(), negative))) {
            for (const auto& t : body) {
                if (is(t.text, "place")) out.limits.insert(t.text);
            }
        }
        if (!no.empty()) {
            const auto words = texts(coreOf(no));
            // The limit may follow the old value too: "not 500 for March".
            if (relevant && !(value && timesOf(value->tail))) out.limits.insert(words.begin(), words.end());
            out.denied.push_back({setOf(body), words});
        }
    }
    for (const auto& sentence : about.empty() ? sentences : about) {
        for (const auto& t : sentence.words) {
            if (is(t.text, "also") || is(t.text, "condition") || is(t.text, "weekday")) out.limits.insert(t.text);
        }
    }
    for (const auto& sentence : about) {
        const auto& s = sentence.words;
        bool labelled = is(s[0].text, "label");
        std::set<std::string> clause;
        for (size_t i = 0; i <= s.size(); ++i) {
            if (i < s.size() && !pause(s[i].text) && !is(s[i].text, "joiner")) {
                clause.insert(s[i].text);
                continue;
            }
            const auto any = [&](auto test) { return std::any_of(clause.begin(), clause.end(), test); };
            if (within(tail, clause) && (labelled || any([](const std::string& w) { return is(w, "strong"); }))) {
                out.strong = true;
            }
            if (any([](const std::string& w) { return !is(w, "lead"); })) labelled = false;
            clause.clear();
        }
    }
    return out;
}

// One says the other is not so: "not allergic to nuts anymore".
bool deniesSame(const Statement& fresh, const Statement& old) {
    if (fresh.negated == old.negated || fresh.core.size() != old.core.size() || fresh.core.empty()) return false;
    std::vector<size_t> changed;
    for (size_t i = 0; i < fresh.core.size(); ++i) {
        if (fresh.core[i].text != old.core[i].text) changed.push_back(i);
    }
    if (changed.empty()) return true;
    if (changed.size() != 1 || !(fresh.helper || old.helper)) return false;
    const std::string &x = fresh.core[changed[0]].text, &y = old.core[changed[0]].text;
    return x + "s" == y || y + "s" == x || (x == "have" && y == "has") || (x == "has" && y == "have");
}

// The user named the old value as wrong: "ochre, not teal".
bool namesOld(const Statement& fresh, const Statement& old, const std::vector<Denial>& denied) {
    if (fresh.negated || old.negated) return false;
    const Words a = texts(fresh.core), b = texts(old.core);
    std::vector<Denial> options{{setOf(fresh.core), texts(fresh.denied)}};
    options.insert(options.end(), denied.begin(), denied.end());
    for (const auto& [spoken, no] : options) {
        if (no.empty() || b.size() <= no.size()) continue;
        const size_t keep = b.size() - no.size();
        if (keep >= a.size() || !std::equal(a.begin(), a.begin() + static_cast<std::ptrdiff_t>(keep), b.begin()) ||
            !std::equal(no.begin(), no.end(), b.begin() + static_cast<std::ptrdiff_t>(keep))) {
            continue;
        }
        const Words value(a.begin() + static_cast<std::ptrdiff_t>(keep), a.end());
        bool extra = false, said = true;
        for (const auto& w : value) {
            said = said && spoken.count(w) > 0;
            extra = extra || (std::find(no.begin(), no.end(), w) == no.end() &&
                              (is(w, "place") || is(w, "condition") || is(w, "weekday") || is(w, "joiner") ||
                               pause(w)));
        }
        if (said && value.size() <= no.size() + 2 && !extra) return true;
    }
    return false;
}

}  // namespace

bool statesCorrection(const std::string& said) {
    const auto marked = [](const Token& t) { return is(t.text, "gate") || t.text == "change" || t.text == "correct"; };
    for (const auto& sentence : sentencesOf(said)) {
        const auto& words = sentence.words;
        if ((!sentence.question || asksForEdit(words)) && !refusesEdit(words) &&
            std::any_of(words.begin(), words.end(), marked)) return true;
    }
    return false;
}

std::vector<size_t> replacedFacts(const std::string& fact, const std::vector<std::string>& existing,
                                  const std::string& said) {
    const std::optional<Statement> fresh = statementOf(fact);
    if (!fresh) return {};
    const std::optional<Value>& value = fresh->value;
    const Tokens factTokens = tokensOf(fact);
    const auto sentences = sentencesOf(said);
    const auto prior = correctionScope(*fresh, sentences);
    if (!prior) return {};
    const Evidence evidence = evidenceOf(factTokens, value, sentences);
    std::set<size_t> out;
    std::set<char> owners;
    std::set<Words> named;
    std::map<Words, std::vector<size_t>> changed;
    for (size_t i = 0; i < existing.size(); ++i) {
        const std::optional<Statement> old = statementOf(existing[i]);
        if (!old || (prior->owner == 't' && old->owner == 's') || (prior->owner == 's' && old->owner == 't')) continue;
        if (old->value && !prior->stillUsed.empty() &&
            std::any_of(old->value->tail.begin(), old->value->tail.end(), [&](const Token& t) {
                return prior->stillUsed.count(mentionKey(t.text)) && !is(t.text, "timeword");
            })) continue;
        if (!prior->time.empty() && !sameSlot(old->value, value, prior->time)) continue;
        if (!prior->amount.empty() && (!old->value || texts(old->value->tail) != prior->amount)) continue;
        std::set<std::string> seen = setOf(factTokens);
        seen.merge(setOf(tokensOf(existing[i])));
        if (std::any_of(evidence.limits.begin(), evidence.limits.end(),
                        [&](const std::string& w) { return is(w, "also") || !seen.count(w); })) {
            continue;
        }
        if (deniesSame(*fresh, *old) || namesOld(*fresh, *old, evidence.denied)) {
            out.insert(i);
            owners.insert(old->owner);
            if (old->value) named.insert(texts(coreOf(old->value->tail)));
            continue;
        }
        if (!value || !old->value) continue;
        const Value& before = *old->value;
        if (value->subject != before.subject || value->relation != before.relation) continue;
        if ((is(value->relation, "timed") && newTime(*value, before)) ||
            (!timesOf(value->tail) && !timesOf(before.tail) && newNumber(*value, before)) ||
            newName(*value, before, evidence.strong)) {
            changed[texts(coreOf(before.tail))].push_back(i);
            owners.insert(old->owner);
        }
    }
    // A shared amount alone cannot choose between "my" and "the" budget.
    if (owners.count('s') && owners.count('t')) return {};
    if (out.empty() && changed.size() == 1) named.insert(changed.begin()->first);
    for (const auto& key : named) {
        const auto found = changed.find(key);
        if (found != changed.end()) out.insert(found->second.begin(), found->second.end());
    }
    return {out.begin(), out.end()};
}

}  // namespace detail
}  // namespace gaia
