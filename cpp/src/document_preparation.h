// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include "gaia/document_index.h"
#include "gaia/file_changes.h"
#include "gaia/file_tools.h"
#include "gaia/secrets.h"

#include <optional>
#include <stdexcept>

namespace gaia::detail {

// A job owns the handle only while its revision is current. It contains no agent or grants.
class DocumentPreparation {
public:
    using File = std::shared_ptr<const DocumentIndex::PreparedFile>;
    // The caller verifies the current grant, file revision and embedding source at each use.
    // Capture the revision before prepare(), so an edit during the read fails the install check.
    using Check = std::function<std::string(const std::string&)>;
    using Checkpoint = DocumentIndex::Checkpoint;
    using Install = std::function<size_t(const Check& workspace, std::vector<std::string>& evicted)>;

    // Run the registered tool, including all its normal policy and path checks.
    static GAIA_API json indexViaTool(ToolRegistry& tools, DocumentIndex& target, const std::string& path,
                                     const Install& install);

    // Supplied only by the trusted library owner. It must pin a private, immutable
    // copy through extraction and check its identity and lease, including its parents.
    // Neither this name nor the grant belongs to a chunk, tool argument or citation.
    struct Snapshot {
        std::string path;
        std::string sha256;
        Check check;
        // Acquire on the worker, including after a yield. Keep the reader's
        // OS handle alive across both checks and extraction, never in the cache.
        std::function<std::shared_ptr<const void>()> pin = {};

        bool matches(const std::string& file) const {
            namespace fs = std::filesystem;
            if (!check || path.find('\0') != std::string::npos || sha256.size() != 64 ||
                sha256.find_first_not_of("0123456789abcdef") != std::string::npos)
                return false;
            const auto source = fs::u8path(path);
            const auto original = fs::u8path(file);
            if (!source.is_absolute() || source != source.lexically_normal() ||
                source.extension() != original.extension() || !check(path).empty())
                return false;
            if (!fs::is_regular_file(fs::symlink_status(source)) || fs::hard_link_count(source) != 1 ||
                fs::equivalent(source, original) || !credentialFileReason(path).empty() || isUndoStore(path))
                return false;
            return fs::file_size(source) == fs::file_size(original) && FileStateTracker::hashFile(path) == sha256;
        }

        void verify(const std::string& file) const {
            try {
                if (matches(file)) return;
            } catch (const std::exception&) {
                // A filesystem or owner error can name a private staging location.
                throw std::runtime_error("Cannot verify the temporary document copy. Request it again.");
            }
            throw std::runtime_error("The temporary document copy is unavailable or changed. Request it again.");
        }

        auto read(const std::string& file, std::vector<int>* missing, const Checkpoint& checkpoint) const {
            const auto held = pin ? pin() : nullptr;
            if (pin && !held) throw std::runtime_error("Cannot open the temporary document copy. Request it again.");
            verify(file);
            if (checkpoint) checkpoint("reading", 0, 0);
            std::vector<std::pair<int, std::string>> pages;
            try {
                pages = DocumentIndex::extractPages(path, missing);
            } catch (const MissingDocumentReader& e) {
                throw MissingDocumentReader(file, e.program);
            } catch (const std::exception& e) {
                // Readers report either the full path or just the file name.
                namespace fs = std::filesystem;
                std::string why = e.what();
                auto source = fs::u8path(path);
                const auto name = fs::u8path(file).filename().u8string();
                for (const auto& part : {path, source.generic_u8string(), source.make_preferred().u8string(),
                                         source.filename().u8string()}) {
                    size_t pos = 0;
                    while ((pos = why.find(part, pos)) != std::string::npos) {
                        why.replace(pos, part.size(), name);
                        pos += name.size();
                    }
                }
                throw std::runtime_error(why);
            }
            if (checkpoint) checkpoint("checking", 0, 0);
            verify(file);  // Never send a changed copy to the embedder.
            return pages;
        }
    };

    static File prepare(const DocumentIndex& reader, const std::string& path, const Check& check,
                        const Checkpoint& checkpoint = {}, const std::optional<Snapshot>& snapshot = {}) {
        if (reader.usesEmbeddings() && reader.embeddingModel().empty())
            throw std::invalid_argument("Name the embedding model before sharing prepared documents.");
        const auto file = checkedPath(path, check);
        if (!snapshot) return reader.prepareFile(file, checkpoint);
        return reader.prepareFile(file, checkpoint, [&](auto* missing) {
            return snapshot->read(file, missing, checkpoint);
        });
    }

    static size_t bytes(const File& file) { return file ? DocumentIndex::preparedBytes(*file) : 0; }

    static size_t install(DocumentIndex& target, const std::string& path, File prepared,
                          const Check& check, std::vector<std::string>& evicted) {
        if (!prepared) throw std::invalid_argument("No prepared document to install.");
        return target.installPrepared(checkedPath(path, check), *prepared, evicted);
    }

    static std::string checkedPath(const std::string& path, const Check& check) {
        if (!check) throw std::invalid_argument("Check document access and revision before reuse.");
        const auto file = std::filesystem::absolute(std::filesystem::u8path(path)).lexically_normal().u8string();
        if (const auto why = check(file); !why.empty()) throw std::runtime_error(why);
        if (const auto why = credentialFileReason(file); !why.empty()) throw std::runtime_error(why);
        if (isUndoStore(file)) throw std::runtime_error("GAIA's undo copies are never indexed.");
        return file;
    }
};

}  // namespace gaia::detail
