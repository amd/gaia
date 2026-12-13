import CryptoKit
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

  func testPinnedRequestMatchesTheLeafCertificateDER() throws {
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

    XCTAssertTrue(PinnedRequest(pin: pin).matchesPin(trust))
    XCTAssertFalse(PinnedRequest(pin: Data(repeating: 0, count: 32)).matchesPin(trust))
  }

  func testDeviceVaultSavesLoadsReplacesAndDeletesASecret() throws {
    let pcID = "xctest-\(UUID().uuidString)"
    defer { try? DeviceVault.delete(pcID) }
    let pin = try fixturePin()
    let first = DeviceSecret(origin: "https://pc.example:443", pin: pin, token: "gaiad_first")
    let replacement = DeviceSecret(origin: "https://pc.example:443", pin: pin, token: "gaiad_second")

    try DeviceVault.save(pcID, first)
    XCTAssertEqual(try DeviceVault.load(pcID)?.pin, pin)
    XCTAssertEqual(try DeviceVault.load(pcID)?.token, first.token)

    try DeviceVault.save(pcID, replacement)
    XCTAssertEqual(try DeviceVault.load(pcID)?.token, replacement.token)

    try DeviceVault.delete(pcID)
    XCTAssertNil(try DeviceVault.load(pcID))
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