// swift-tools-version: 5.9
import PackageDescription

let package = Package(
  name: "GaiaTransportNativeTests",
  platforms: [.iOS(.v16), .macOS(.v13)],
  targets: [
    .target(
      name: "ExpoModulesCoreTestSupport",
      path: "tests/SwiftSupport/ExpoModulesCore"
    ),
    .target(
      name: "GaiaTransportNative",
      dependencies: ["ExpoModulesCoreTestSupport"],
      path: "ios",
      exclude: ["GaiaTransport.podspec", "GaiaTransportModule.swift", "HomeNetwork.swift", "UploadBody.swift"],
      sources: ["DeviceVault.swift", "PinnedRequest.swift"]
    ),
    .testTarget(
      name: "GaiaTransportNativeTests",
      dependencies: ["GaiaTransportNative"],
      path: "tests/SwiftTests",
      resources: [.copy("Fixtures")]
    ),
  ]
)