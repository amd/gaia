// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <filesystem>
#include <fstream>
#include <random>

#include <gaia/render_cards.h>

using namespace gaia;
namespace fs = std::filesystem;

TEST(RenderCards, ASkillCardIsTheInnerDataOfASuccessfulEnvelopeOfItsKind) {
    const json guide = {{"ok", true}, {"message", "shown"}, {"data", {{"kind", "guide"}, {"title", "Soup"}}}};
    const auto card = renderCardFor("guides/show_recipe", guide);
    ASSERT_TRUE(card);
    EXPECT_EQ(card->kind, "guide");
    EXPECT_EQ(card->data["title"], "Soup");

    const auto fromText = renderCardFor("calculators/show_tip_calculator",
                                        json(R"({"ok":true,"data":{"kind":"calculator","bill":40}})"));
    ASSERT_TRUE(fromText);
    EXPECT_EQ(fromText->kind, "calculator");

    EXPECT_FALSE(renderCardFor("guides/show_recipe", json{{"ok", false}, {"data", {{"kind", "guide"}}}}));
    EXPECT_FALSE(renderCardFor("guides/show_recipe", json{{"ok", true}, {"data", {{"kind", "calculator"}}}}));
    EXPECT_FALSE(renderCardFor("guides/show_recipe", json{{"ok", "yes"}, {"data", {{"kind", "guide"}}}}));
    EXPECT_FALSE(renderCardFor("show_recipe", guide)) << "only the skill's own tool draws its card";
    EXPECT_FALSE(renderCardFor("guides/show_recipe", json("not json")));
}

TEST(RenderCards, AMediaCardNeedsAnExistingLocalFileTheToolWrote) {
    const fs::path dir = fs::temp_directory_path() / ("render-cards-" + std::to_string(std::random_device{}()));
    fs::create_directories(dir);
    const fs::path song = dir / "song.wav";
    std::ofstream(song, std::ios::binary) << "RIFF0000WAVE";
    const json made = {{"status", "success"}, {"audio_path", song.u8string()}, {"model", "ACE"}, {"note", "x"}};
    const auto card = renderCardFor("generate_music", made);
    ASSERT_TRUE(card);
    EXPECT_EQ(card->kind, "media");
    EXPECT_EQ(card->data["media_type"], "audio");
    EXPECT_EQ(card->data["audio_path"], song.u8string());
    EXPECT_EQ(card->data["size_bytes"], 12);
    EXPECT_EQ(card->data["model"], "ACE");
    EXPECT_FALSE(card->data.contains("note"));

    const auto mixed = renderCardFor("generate_music", json{{"status", "success"}, {"audio_path", song.generic_u8string()}});
    ASSERT_TRUE(mixed);
    EXPECT_EQ(mixed->data["path"], fs::path(song).make_preferred().u8string());

    const fs::path picture = dir / "cat.PNG";
    std::ofstream(picture, std::ios::binary) << "png";
    const auto image = renderCardFor("generate_image", json{{"status", "success"}, {"image_path", picture.u8string()}});
    ASSERT_TRUE(image);
    EXPECT_EQ(image->data["media_type"], "image");

    EXPECT_FALSE(renderCardFor("generate_music", json{{"status", "error"}, {"audio_path", song.u8string()}}));
    EXPECT_FALSE(renderCardFor("generate_music", json{{"status", "success"}, {"audio_path", "song.wav"}}))
        << "a relative path";
    EXPECT_FALSE(renderCardFor("generate_music", json{{"status", "success"}, {"audio_path", (dir / "gone.wav").u8string()}}));
    const fs::path script = dir / "run.bat";
    std::ofstream(script) << "echo";
    EXPECT_FALSE(renderCardFor("text_to_speech", json{{"status", "success"}, {"file_path", script.u8string()}}))
        << "never a card that would open a program";
    EXPECT_FALSE(renderCardFor("text_to_speech", json{{"status", "success"}, {"file_path", "\\\\server\\share\\a.wav"}}));
    EXPECT_FALSE(renderCardFor("text_to_speech", json{{"status", "success"}, {"file_path", "//server/share/a.wav"}}));
    EXPECT_FALSE(renderCardFor("file_write", json{{"status", "success"}, {"file_path", song.u8string()}}));
    std::error_code ec;
    fs::remove_all(dir, ec);
}

TEST(RenderCards, AFieldOfTheWrongTypeIsAPlainResultNotAnException) {
    EXPECT_FALSE(renderCardFor("generate_music", json{{"status", 1}, {"audio_path", "/x.wav"}}));
    EXPECT_FALSE(renderCardFor("guides/show_recipe", json{{"ok", true}, {"data", {{"kind", 7}}}}));
    EXPECT_FALSE(renderCardFor("guides/show_recipe", json::array()));
    EXPECT_FALSE(renderCardFor("guides/show_recipe", json("not json")));
}
