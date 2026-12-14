// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <gaia/speech.h>

#include <string>

using namespace gaia;

namespace {

// One MPEG-1 Layer III frame: 128 kbps, 44.1 kHz, no padding, so 417 bytes and 1152 samples.
std::string mp3Frame(unsigned char channelBits = 0x00) {
    std::string f(417, '\0');
    f[0] = static_cast<char>(0xFF);
    f[1] = static_cast<char>(0xFB);
    f[2] = static_cast<char>(0x90);
    f[3] = static_cast<char>(channelBits);
    return f;
}

}  // namespace

TEST(SpeechTest, TheVoiceListHoldsTheDefaultAndRejectsOthers) {
    EXPECT_TRUE(speech::isVoice(speech::kDefaultVoice));
    EXPECT_TRUE(speech::isVoice("bm_george"));
    EXPECT_FALSE(speech::isVoice("Bella"));
    EXPECT_FALSE(speech::isVoice(""));
}

TEST(SpeechTest, LongTextIsCutAtSentencesWithNothingDropped) {
    EXPECT_EQ(speech::splitText("Short.", 40), std::vector<std::string>{"Short."});
    const std::string text = "One two three. Four five six! Seven eight nine? Ten eleven.";
    const auto pieces = speech::splitText(text, 30);
    ASSERT_EQ(pieces.size(), 2u);
    EXPECT_EQ(pieces[0], "One two three. Four five six!");
    EXPECT_EQ(pieces[1], "Seven eight nine? Ten eleven.");

    // Full-width marks end a sentence too.
    const auto cjk = speech::splitText("\xE4\xBD\xA0\xE5\xA5\xBD\xE3\x80\x82 \xE5\x86\x8D\xE8\xA7\x81\xE3\x80\x82", 12);
    ASSERT_EQ(cjk.size(), 2u);
    EXPECT_EQ(cjk[0], "\xE4\xBD\xA0\xE5\xA5\xBD\xE3\x80\x82");
}

TEST(SpeechTest, ARunWithNoSentenceEndIsCutAtASpaceAndNeverInsideACharacter) {
    const auto words = speech::splitText("alpha beta gamma delta epsilon zeta", 12);
    for (const auto& w : words) EXPECT_LE(w.size(), 12u) << w;
    EXPECT_EQ(words.front(), "alpha beta");
    std::string joined;
    for (const auto& w : words) joined += (joined.empty() ? "" : " ") + w;
    EXPECT_EQ(joined, "alpha beta gamma delta epsilon zeta");

    std::string accents;
    for (int i = 0; i < 10; ++i) accents += "\xC3\xA9";  // é, two bytes each
    for (const auto& piece : speech::splitText(accents, 5)) {
        EXPECT_LE(piece.size(), 5u);
        EXPECT_EQ(piece.size() % 2, 0u) << "a piece ends inside a character";
    }
}

TEST(SpeechTest, AudioFarTooShortForTheWordsIsCalledCutOff) {
    const std::string twelveWords = "one two three four five six seven eight nine ten eleven twelve";
    EXPECT_EQ(speech::tooShort(twelveWords, 4.0, 1.0), "");
    EXPECT_NE(speech::tooShort(twelveWords, 0.3, 1.0).find("cut off"), std::string::npos);
    EXPECT_EQ(speech::tooShort("too few words to judge", 0.01, 1.0), "");
    // Twice the speed halves the shortest believable length.
    EXPECT_EQ(speech::tooShort(twelveWords, 0.6, 2.0), "");
}

TEST(SpeechTest, Mp3FramesDropTagsAndAnInfoHeaderAndCountTheLength) {
    const std::string frames = mp3Frame() + mp3Frame();
    const speech::Mp3 bare = speech::mp3Frames(frames);
    EXPECT_EQ(bare.frames, frames);
    EXPECT_NEAR(bare.seconds, 2 * 1152.0 / 44100, 1e-9);

    std::string tagged = std::string("ID3\x04\x00\x00\x00\x00\x00\x05", 10) + "12345" + frames;
    tagged += "TAG" + std::string(125, ' ');
    EXPECT_EQ(speech::mp3Frames(tagged).frames, frames);

    std::string info = mp3Frame();
    info.replace(4 + 32, 4, "Info");
    EXPECT_EQ(speech::mp3Frames(info + frames).frames, frames) << "a joined file must not carry one piece's length";

    EXPECT_THROW(speech::mp3Frames("not audio"), std::invalid_argument);
    EXPECT_THROW(speech::mp3Frames(frames.substr(0, 500)), std::invalid_argument);
    EXPECT_THROW(speech::mp3Frames(""), std::invalid_argument);
    EXPECT_THROW(speech::mp3Frames(std::string("ID3\x04\x00\x00\x7F\x7F\x7F\x7F", 10)), std::invalid_argument);

    EXPECT_NE(speech::mp3Shape(mp3Frame(0x00)), speech::mp3Shape(mp3Frame(0xC0))) << "stereo and mono don't join";
}

TEST(SpeechTest, TheWavHeaderDescribesSixteenBitMono) {
    const std::string h = speech::wavHeader(24000, 4800);
    ASSERT_EQ(h.size(), 44u);
    EXPECT_EQ(h.substr(0, 4), "RIFF");
    EXPECT_EQ(h.substr(8, 8), "WAVEfmt ");
    EXPECT_EQ(h.substr(36, 4), "data");
    const auto u32 = [&h](size_t at) {
        return static_cast<uint32_t>(static_cast<unsigned char>(h[at])) |
               static_cast<uint32_t>(static_cast<unsigned char>(h[at + 1])) << 8 |
               static_cast<uint32_t>(static_cast<unsigned char>(h[at + 2])) << 16 |
               static_cast<uint32_t>(static_cast<unsigned char>(h[at + 3])) << 24;
    };
    EXPECT_EQ(u32(4), 36u + 4800u);
    EXPECT_EQ(u32(24), 24000u);
    EXPECT_EQ(u32(28), 48000u);
    EXPECT_EQ(u32(40), 4800u);
}
