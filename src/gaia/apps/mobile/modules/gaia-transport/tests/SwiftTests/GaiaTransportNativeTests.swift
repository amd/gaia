import CryptoKit
import Darwin
import Foundation
import Security
import XCTest
@testable import GaiaTransportNative

final class GaiaTransportNativeTests: XCTestCase {
  func testPinBytesAndLeafMatchUseThePCsLowercaseSHA256DERPin() throws {
    let certificateDER = try fixtureCertificateDER()
    let pin = try fixturePin()
    let decodedPin = try XCTUnwrap(pinBytes(pin))

    XCTAssertEqual(pin.count, 64)
    XCTAssertEqual(pin, pin.lowercased())
    XCTAssertEqual(decodedPin.count, 32)
    XCTAssertEqual(decodedPin, Data(SHA256.hash(data: certificateDER)))
    XCTAssertTrue(leafCertificateMatchesPin(certificateDER, pin: decodedPin))
    XCTAssertFalse(leafCertificateMatchesPin(certificateDER + Data([0]), pin: decodedPin))
    XCTAssertEqual(pinBytes(pin.uppercased()), decodedPin)
  }

  func testPinBytesRejectsWrongLengthAndNonHexCharacters() {
    XCTAssertNil(pinBytes(String(repeating: "a", count: 63)))
    XCTAssertNil(pinBytes(String(repeating: "a", count: 65)))
    XCTAssertNil(pinBytes(String(repeating: "g", count: 64)))
  }

  func testLeafMatchesPinChecksTheLeafCertificateDER() throws {
    let certificateDER = try fixtureCertificateDER()
    let certificate = try XCTUnwrap(SecCertificateCreateWithData(nil, certificateDER as CFData))
    var trustReference: SecTrust?
    XCTAssertEqual(
      SecTrustCreateWithCertificates(certificate, SecPolicyCreateBasicX509(), &trustReference),
      errSecSuccess
    )
    let trust = try XCTUnwrap(trustReference)
    XCTAssertEqual(SecTrustSetAnchorCertificates(trust, [certificate] as CFArray), errSecSuccess)
    XCTAssertEqual(SecTrustSetAnchorCertificatesOnly(trust, true), errSecSuccess)
    XCTAssertEqual(
      SecTrustSetVerifyDate(trust, Date(timeIntervalSince1970: 1_893_456_000) as CFDate),
      errSecSuccess
    )
    var trustError: CFError?
    XCTAssertTrue(SecTrustEvaluateWithError(trust, &trustError), "\(String(describing: trustError))")
    let pin = try XCTUnwrap(pinBytes(try fixturePin()))

    XCTAssertTrue(leafMatchesPin(trust, pin))
    XCTAssertFalse(leafMatchesPin(trust, Data(repeating: 0, count: 32)))
  }

  func testARequestThatNeverConnectsStopsAtItsSetupBudgetNotItsIdleTime() throws {
    let (silentPC, port) = try silentListener()
    defer { Darwin.close(silentPC) }
    let stopped = expectation(description: "the request is stopped")
    let url = try XCTUnwrap(URL(string: "https://127.0.0.1:\(port)/api/health"))
    PinnedRequest(pin: Data(repeating: 0, count: 32)).start(URLRequest(url: url), idleSeconds: 60, setupSeconds: 1) { result in
      switch result {
      case .success:
        XCTFail("A PC that never finishes the handshake answered.")
      case .failure(let error):
        XCTAssertEqual(error.code, "network")
      }
      stopped.fulfill()
    }
    wait(for: [stopped], timeout: 10)
  }

  func testDeviceVaultSavesLoadsReplacesAndDeletesASecret() throws {
    let pcID = "xctest-\(UUID().uuidString)"
    defer { try? DeviceVault.delete(pcID) }
    let pin = try fixturePin()
    let first = DeviceSecret(origins: [RouteOrigin(kind: "home", origin: "https://pc.example:443")], pin: pin, token: "gaiad_first")
    let replacement = DeviceSecret(origins: [RouteOrigin(kind: "home", origin: "https://pc.example:443")], pin: pin, token: "gaiad_second")

    try DeviceVault.save(pcID, first)
    XCTAssertEqual(try DeviceVault.load(pcID)?.pin, pin)
    XCTAssertEqual(try DeviceVault.load(pcID)?.token, first.token)

    try DeviceVault.save(pcID, replacement)
    XCTAssertEqual(try DeviceVault.load(pcID)?.token, replacement.token)

    try DeviceVault.delete(pcID)
    XCTAssertNil(try DeviceVault.load(pcID))
  }

  /// A port that takes a TCP connection and never says a word, as a PC that went to sleep does.
  private func silentListener() throws -> (Int32, UInt16) {
    let listener = Darwin.socket(AF_INET, SOCK_STREAM, 0)
    XCTAssertGreaterThanOrEqual(listener, 0)
    var address = sockaddr_in()
    address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
    address.sin_family = sa_family_t(AF_INET)
    address.sin_addr.s_addr = inet_addr("127.0.0.1")
    var size = socklen_t(MemoryLayout<sockaddr_in>.size)
    let bound = withUnsafeMutablePointer(to: &address) { pointer in
      pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) { raw in
        Darwin.bind(listener, raw, size) == 0 && Darwin.listen(listener, 4) == 0 && getsockname(listener, raw, &size) == 0
      }
    }
    XCTAssertTrue(bound)
    return (listener, UInt16(bigEndian: address.sin_port))
  }

  private func fixtureCertificateDER() throws -> Data {
    let pemURL = try XCTUnwrap(Bundle.module.url(forResource: "pc-certificate", withExtension: "pem", subdirectory: "Fixtures"))
    let pem = try String(contentsOf: pemURL, encoding: .utf8)
    let base64 = pem.split(whereSeparator: \.isNewline).filter { !$0.hasPrefix("-----") }.joined()
    return try XCTUnwrap(Data(base64Encoded: base64))
  }

  private func fixturePin() throws -> String {
    let pinURL = try XCTUnwrap(Bundle.module.url(forResource: "pc-certificate", withExtension: "pin", subdirectory: "Fixtures"))
    return try String(contentsOf: pinURL, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines)
  }
}