import Foundation

public protocol Record {}

@propertyWrapper
public struct Field<Value> {
  public var wrappedValue: Value

  public init(wrappedValue: Value) {
    self.wrappedValue = wrappedValue
  }

  public init() where Value == String? {
    wrappedValue = nil
  }
}

public struct Exception: Error {
  public let name: String
  public let description: String
  public let code: String

  public init(name: String, description: String, code: String) {
    self.name = name
    self.description = description
    self.code = code
  }
}

public struct UploadBody {
  // Mirrors ios/UploadBody.swift without pulling its Expo Record dependency into this focused test target.
  public let file: URL
  public let temporary: URL?
}

public func removeTemporary(_ url: URL) {}