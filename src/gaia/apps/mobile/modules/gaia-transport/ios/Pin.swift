// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import CryptoKit
import Foundation

/// The pin as 32 bytes; nil unless it is 64 hex characters.
func pinBytes(_ hex: String) -> Data? {
  let chars = Array(hex.lowercased().utf8)
  guard chars.count == 64 else { return nil }
  var bytes = Data(capacity: 32)
  var index = 0
  while index < chars.count {
    guard let high = hexValue(chars[index]), let low = hexValue(chars[index + 1]) else { return nil }
    bytes.append(high << 4 | low)
    index += 2
  }
  return bytes
}

private func hexValue(_ char: UInt8) -> UInt8? {
  switch char {
  case 48...57: return char - 48
  case 97...102: return char - 87
  default: return nil
  }
}

private func constantTimeEqual(_ a: Data, _ b: Data) -> Bool {
  guard a.count == b.count else { return false }
  var diff: UInt8 = 0
  for (x, y) in zip(a, b) { diff |= x ^ y }
  return diff == 0
}

/// Answers a TLS challenge by the pin alone: the leaf's SHA-256 must match, and nothing else about the certificate
/// is checked. Every pinned connection (PinnedRequest, PinnedSocket) answers its challenges here; `onMismatch` runs
/// before the challenge is refused, so the failure that follows is already named.
func answerByPin(
  _ challenge: URLAuthenticationChallenge, pin: Data, onMismatch: () -> Void,
  _ completionHandler: (URLSession.AuthChallengeDisposition, URLCredential?) -> Void
) {
  guard challenge.protectionSpace.authenticationMethod == NSURLAuthenticationMethodServerTrust else {
    completionHandler(.performDefaultHandling, nil)
    return
  }
  guard let trust = challenge.protectionSpace.serverTrust, leafMatchesPin(trust, pin) else {
    onMismatch()
    completionHandler(.cancelAuthenticationChallenge, nil)
    return
  }
  completionHandler(.useCredential, URLCredential(trust: trust))
}

func leafMatchesPin(_ trust: SecTrust, _ pin: Data) -> Bool {
  guard let chain = SecTrustCopyCertificateChain(trust) as? [SecCertificate], let leaf = chain.first else {
    return false
  }
  return leafCertificateMatchesPin(SecCertificateCopyData(leaf) as Data, pin: pin)
}

func leafCertificateMatchesPin(_ certificateDER: Data, pin: Data) -> Bool {
  constantTimeEqual(Data(SHA256.hash(data: certificateDER)), pin)
}
