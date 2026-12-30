// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
#pragma once

#include <set>
#include <string>
#include <vector>

namespace gaia::test {

// @p count pages reading "Marker<n>." Those in @p badContent hold broken ASCII85 data, those in
// @p badEntry have an unreadable page object, those in @p blank draw nothing, and those in
// @p partly read "Marker<n>." too but lost what followed it.
inline std::string pdfWithDamagedPages(int count, const std::set<int>& badContent, const std::set<int>& badEntry = {},
                                       const std::set<int>& blank = {}, const std::set<int>& partly = {}) {
    std::string kids;
    for (int page = 1; page <= count; ++page) kids += std::to_string(2 + 2 * page) + " 0 R ";
    std::vector<std::string> objects = {
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [" + kids + "] /Count " + std::to_string(count) + " >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"};
    std::set<size_t> unreadable;
    for (int page = 1; page <= count; ++page) {
        if (badEntry.count(page)) unreadable.insert(objects.size());
        objects.push_back("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> "
                          "/Contents " + std::to_string(3 + 2 * page) + " 0 R >>");
        const bool bad = badContent.count(page) != 0;
        std::string content = bad ? "9jqo^{BlbD-BleB1DJ+*~>"
                              : blank.count(page)
                                  ? ""
                                  : "BT /F1 12 Tf 72 700 Td (Marker" + std::to_string(page) + ".) Tj ET";
        const char* filter = bad ? " /Filter /ASCII85Decode" : "";
        if (partly.count(page)) {
            std::string hex;
            for (unsigned char c : content) {
                hex += "0123456789abcdef"[c >> 4];
                hex += "0123456789abcdef"[c & 15];
            }
            content = hex + "20####";
            filter = " /Filter /ASCIIHexDecode";
        }
        objects.push_back("<< /Length " + std::to_string(content.size()) + filter + " >>\nstream\n" + content +
                          "\nendstream");
    }
    std::string pdf = "%PDF-1.4\n";
    std::vector<size_t> offsets;
    for (size_t i = 0; i < objects.size(); ++i) {
        offsets.push_back(pdf.size());
        pdf += std::to_string(i + 1) + (unreadable.count(i) ? " 0 oXj\n" : " 0 obj\n") + objects[i] + "\nendobj\n";
    }
    const size_t xref = pdf.size();
    pdf += "xref\n0 " + std::to_string(objects.size() + 1) + "\n0000000000 65535 f \n";
    for (size_t offset : offsets) {
        const std::string digits = std::to_string(offset);
        pdf += std::string(10 - digits.size(), '0') + digits + " 00000 n \n";
    }
    pdf += "trailer\n<< /Size " + std::to_string(objects.size() + 1) + " /Root 1 0 R >>\nstartxref\n" +
           std::to_string(xref) + "\n%%EOF\n";
    return pdf;
}

}  // namespace gaia::test
