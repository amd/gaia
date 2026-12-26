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
    // Sources that ship in the app import ExpoModulesCore by name; here that is the stub.
    .target(
      name: "ExpoModulesCore",
      dependencies: ["ExpoModulesCoreTestSupport"],
      path: "tests/SwiftSupport/ExpoModulesCoreName"
    ),
    .target(
      name: "GaiaTransportNative",
      dependencies: ["ExpoModulesCore", "ExpoModulesCoreTestSupport"],
      path: "ios",
      sources: ["DeviceVault.swift", "Pin.swift", "PinnedRequest.swift"]
    ),
    .testTarget(
      name: "GaiaTransportNativeTests",
      dependencies: ["GaiaTransportNative"],
      path: "tests/SwiftTests",
      resources: [.copy("Fixtures")]
    ),
  ]
)