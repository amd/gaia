// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The check that stops a reply made of unrelated words, and the ordinary
// answers it must leave alone, however the stream is cut into tokens.

#include <gtest/gtest.h>

#include <algorithm>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

#include "../src/word_salad.h"

using gaia::detail::WordSaladCheck;

namespace {

// The words quoted in #3735. The issue gives only these 53 of thousands.
const std::string kQuoted =
    "crease bend shape form mold cast model sculpt carve whittle cut slice chop hack slash gash wound injury "
    "hurt ache pain suffer endure bear tolerate stand accept take welcome embrace receive get acquire obtain "
    "gain earn win achieve attain reach arrive come approach near close shut seal close open unlock release "
    "free liberate ";
// More words in the same way, written for this test, to reach the length such a reply has.
const std::string kSalad =
    kQuoted +
    "rescue save protect guard defend shield cover hide conceal mask veil cloak shroud wrap bundle package "
    "parcel deliver send ship transport carry haul drag pull tug yank jerk twist turn spin rotate revolve "
    "orbit circle ring loop curve arc bow bend fold pleat tuck stuff fill load pack crowd throng mob swarm "
    "flock herd drive steer guide lead direct manage run operate work labor toil sweat drip leak seep ooze "
    "flow stream river brook creek spring jump leap bound hop skip dance sway swing rock stone pebble gravel "
    "sand dust powder flour grain seed plant grow sprout bud bloom blossom flower petal leaf branch limb arm "
    "hand finger thumb nail hammer pound beat strike hit punch kick shove push press squeeze crush grind mill "
    "factory plant workshop studio stage theater drama play game sport match contest race sprint dash rush "
    "hurry hasten speed pace step walk stroll wander roam drift float sail boat vessel craft skill talent "
    "gift present offer bid tender soft gentle mild calm quiet silent still motionless frozen icy cold chilly "
    "cool fresh new novel book page sheet paper document record log trunk chest box crate carton case "
    "instance example sample specimen test exam ";

// A story told without any punctuation.
const std::string kStory =
    "okay so here is what happened yesterday I got to the office around nine and the printer was already "
    "making that awful grinding noise again so I called the company and they said someone would come before "
    "lunch but nobody showed up until almost four in the afternoon meanwhile Karen needed forty copies of the "
    "budget for her meeting and we had to run down to the shop on the corner which was closed because of some "
    "family emergency so in the end we emailed the file to her sister who works at the library and she "
    "printed everything there and brought it over on her bike in the rain which was really kind of her anyway "
    "when the repair guy finally arrived he opened the back pulled out a tiny plastic dinosaur and asked if "
    "any of us had kids and everyone looked at Dave who turned completely red and said his son had visited "
    "last Friday so now there is a new rule about children and office equipment and Dave has to buy cake for "
    "the whole team next week I will bring coffee and maybe some fruit too because not everybody eats sugar "
    "these days let me know if you want to come along ";

// The same in Finnish, which has far fewer short words.
const std::string kFinnish =
    "kun palvelin saa pyynnön se tarkistaa ensin onko vastaus jo välimuistissa ja jos sivu löytyy sieltä se "
    "lähetetään suoraan selaimelle ilman että tietokantaa tarvitsee kuormittaa muussa tapauksessa palvelin "
    "hakee tarvittavat rivit tietokannasta rakentaa sivun uudelleen ja tallentaa sen välimuistiin seuraavaa "
    "pyyntöä varten tämä nopeuttaa sivuston toimintaa huomattavasti etenkin silloin kun samaa sivua katsovat "
    "tuhannet käyttäjät yhtä aikaa välimuistin koko on kuitenkin rajallinen joten vanhimmat sivut poistetaan "
    "kun tila loppuu ylläpitäjä voi itse määrittää kuinka kauan sivua säilytetään ja mitkä sivut jätetään "
    "kokonaan välimuistin ulkopuolelle esimerkiksi ostoskoria tai käyttäjän omia tietoja ei pidä koskaan "
    "tallentaa yhteiseen välimuistiin koska silloin toinen käyttäjä voisi nähdä ne jos sivulla näkyy "
    "vanhentunutta tietoa kannattaa ensin tyhjentää välimuisti ja ladata sivu uudelleen ellei se auta syy "
    "löytyy yleensä palvelimen asetuksista tai selaimen omasta muistista joka kannattaa myös tyhjentää ennen "
    "kuin ongelmasta ilmoitetaan ylläpidolle ilmoitukseen on hyvä liittää kuvakaappaus sekä tieto siitä mitä "
    "selainta ja käyttöjärjestelmää käytettiin sekä milloin virhe tapahtui ensimmäisen kerran viime kesänä "
    "lähdimme perheen kanssa junalla Rovaniemelle ja sieltä vuokra autolla kohti pohjoista ensimmäisen yön "
    "vietimme pienessä mökissä järven rannalla missä ei ollut sähköä eikä juoksevaa vettä mutta maisema oli "
    "uskomattoman kaunis aamulla heräsimme aikaisin keitimme kahvit nuotiolla ja lähdimme vaeltamaan "
    "tunturiin polku oli alussa helppo mutta muuttui pian kiviseksi ja jyrkäksi lapset jaksoivat yllättävän "
    "hyvin vaikka reppu painoi ja hyttysiä oli paljon huipulta näkyi monta järveä ja kaukana siintivät Norjan "
    "vuoret söimme eväät tuulen suojassa ja palasimme illaksi takaisin mökille seuraavana päivänä satoi koko "
    "ajan joten pelasimme korttia luimme kirjoja ja lämmitimme saunan paluumatkalla pysähdyimme pienessä "
    "kylässä jossa vanha mies kertoi meille tarinoita poroista ja talvista jolloin lunta oli ollut kattoon "
    "saakka ostimme häneltä kuivattua lihaa ja käsin tehdyn puukon kotona katselimme valokuvia ja päätimme "
    "että ensi vuonna menemme uudestaan mutta silloin varaamme enemmän aikaa ja paremmat sadevaatteet "
    "kaikille ";

/// How many bytes were read before the reply was stopped; npos when it never was.
size_t stoppedAfter(const std::string& reply, size_t pieceSize = 1) {
    WordSaladCheck check;
    for (size_t i = 0; i < reply.size(); i += pieceSize) {
        if (check.add(reply.substr(i, pieceSize))) return (std::min)(i + pieceSize, reply.size());
    }
    return std::string::npos;
}

/// The salad's words with `separator` between them.
std::string wordsJoinedBy(const std::string& separator) {
    std::istringstream words(kSalad);
    std::string out;
    for (std::string word; words >> word;) out += word + separator;
    return out;
}

}  // namespace

TEST(WordSalad, AReplyLikeTheReportedOneIsStoppedAtItsTwoHundredthWord) {
    for (const size_t pieceSize : {1, 3, 7, 4096}) {
        EXPECT_NE(stoppedAfter(kSalad, pieceSize), std::string::npos) << pieceSize;
    }
    const std::string read = kSalad.substr(0, stoppedAfter(kSalad));
    EXPECT_EQ(std::count(read.begin(), read.end(), ' '), 200);
}

TEST(WordSalad, AReplyThatStartsWellAndThenCollapsesIsStopped) {
    const std::string start = "## Release steps\n\nTag the commit, then push it. After that, ";
    EXPECT_GT(stoppedAfter(start + kSalad), start.size());
    EXPECT_NE(stoppedAfter(start + kSalad), std::string::npos);
}

TEST(WordSalad, ABackticksMentionInASentenceDoesNotTurnTheCheckOff) {
    EXPECT_NE(stoppedAfter("Wrap the code in ``` fences. " + kSalad), std::string::npos);
}

TEST(WordSalad, ApostrophesAndHyphensArePartOfTheWord) {
    for (const std::string word : {"don't", "don\xE2\x80\x99t", "well-known"}) {
        std::string salad = kSalad;
        salad.insert(salad.find("rescue "), word + " ");
        salad = salad.substr(0, stoppedAfter(kSalad)) + "instance ";
        EXPECT_NE(stoppedAfter(salad), std::string::npos) << word;
    }
}

TEST(WordSalad, AccentedWordsCountAsWords) {
    std::string reply;
    for (char a = 'a'; a <= 'z'; ++a) {
        for (char b = 'a'; b <= 'h'; ++b) reply += std::string("\xC3\xA9t\xC3\xA9") + a + b + " ";
    }
    EXPECT_NE(stoppedAfter(reply), std::string::npos);
}

TEST(WordSalad, OrdinaryAnswersAreLeftAlone) {
    const std::vector<std::pair<std::string, std::string>> answers = {
        {"a long sentence with no punctuation",
         "so the way that it works is that the server gets the request and then it looks in the cache to see if the "
         "page is there and if it is there it sends the page back to the browser but if it is not there it has to ask "
         "the database for the rows and then it builds the page and puts it in the cache so that the next request for "
         "the same page is fast and the database does not have to do the work again "},
        {"a long story with no punctuation", kStory},
        {"a long Finnish text with no punctuation", kFinnish},
        {"a hundred words for a typing test", kSalad.substr(0, 600)},
        {"a poem with no punctuation",
         "the harbour holds its breath\nwhile gulls unpick the morning\nrope and rust and salt\na kettle somewhere "
         "singing\nnobody owns this hour\nit drifts between the houses\nsoft as folded linen\nand leaves before the "
         "ferry\ncarrying small secrets\nout past the last green buoy\nwhere every wave forgets\nthe name it came "
         "ashore with\n"},
        {"a list, one word a line", wordsJoinedBy("\n")},
        {"a bulleted list", "- " + wordsJoinedBy("\n- ")},
        {"a comma-separated list", wordsJoinedBy(", ")},
        {"a table", "| " + wordsJoinedBy(" | ")},
        {"tab-separated values", wordsJoinedBy("\t")},
        {"a JSON array", "[\"" + wordsJoinedBy("\", \"") + "\"]"},
        {"words in a code block", "Here they are:\n\n```text\n" + kSalad + "\n```\nAnything else?"},
        {"words in a code block in a list", "1. Here they are:\n\n   - ```text\n" + kSalad + "\n     ```\n"},
        {"words between spaced dashes", wordsJoinedBy(" - ")},
        {"words between em dashes", wordsJoinedBy("\xE2\x80\x94")},
        {"code",
         "for (const auto& row : rows) {\n    if (row.empty()) continue;\n    total += parse(row, separator);\n}\n"
         "return total > limit ? std::nullopt : std::make_optional(total);\n"},
        {"a shell command", "sudo apt install build-essential cmake ninja-build git curl wget python3 pkg-config jq\n"},
        {"German",
         "Der Server pr\xC3\xBC" "ft zuerst den Zwischenspeicher. Liegt die Seite dort, schickt er sie sofort zur\xC3\xBC"
         "ck; sonst fragt er die Datenbank, baut die Seite neu auf und legt sie f\xC3\xBCr die n\xC3\xA4"
         "chste Anfrage ab.\n"},
        // Thai puts spaces between phrases, not words, and has no full stop.
        {"Thai", [] {
             std::string text;
             for (int i = 0; i < 240; ++i) {
                 text += std::string("\xE0\xB8") + static_cast<char>(0x81 + i % 40) + "\xE0\xB8" +
                         static_cast<char>(0x81 + i / 40) + " ";
             }
             return text;
         }()},
    };
    for (const auto& [name, answer] : answers) EXPECT_EQ(stoppedAfter(answer), std::string::npos) << name;
}
