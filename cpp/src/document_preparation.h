// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include "gaia/document_index.h"
#include "gaia/file_changes.h"
#include "gaia/secrets.h"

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

    static File prepare(const DocumentIndex& reader, const std::string& path, const Check& check,
                        const Checkpoint& checkpoint = {}) {
        if (reader.usesEmbeddings() && reader.embeddingModel().empty())
            throw std::invalid_argument("Name the embedding model before sharing prepared documents.");
        return reader.prepareFile(checkedPath(path, check), checkpoint);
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
