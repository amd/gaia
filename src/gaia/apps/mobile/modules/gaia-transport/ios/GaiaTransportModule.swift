// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import ExpoModulesCore
import Foundation
import Network

private let pairRoute = "/api/devices/pair"
private let probeRoute = "/api/health"
private let tokenPrefix = "gaiad_"
private let probeSeconds: TimeInterval = 5
private let redeemSeconds: TimeInterval = 30
// Longer than the app's own longest wait for a quiet stream (a turn queued for the model).
private let requestIdleSeconds: TimeInterval = 17 * 60

/// Talks to a paired PC over TLS pinned to its certificate. The device token stays in the
/// Keychain: native code adds it to each request, and JavaScript never sees it.
public class GaiaTransportModule: Module {
  private let open = OpenRequests()

  public func definition() -> ModuleDefinition {
    Name("GaiaTransport")

    // An upload's bytes sent so far, by request id; never its body.
    Events("onUploadProgress")

    // Redeems a pairing code; the PC's answer without the token, which is kept here.
    AsyncFunction("pair") {
      (pcId: String, origins: [String], pin: String, headers: [String: String], body: String, promise: Promise) in
      Pairing(pcId: pcId, pinHex: pin, headers: headers, body: body, promise: promise).run(origins)
    }

    // Why a home address gave no answer; it opens a bare TCP connection and sends nothing.
    AsyncFunction("checkLocalNetwork") { (origin: String, promise: Promise) in
      guard let home = homeNetworkOrigin(origin), let url = URL(string: home), let host = url.host,
        let port = url.port.flatMap({ NWEndpoint.Port(rawValue: UInt16($0)) })
      else {
        promise.reject(transportError("invalid_origin", "\(origin) isn't a home network address, so it wasn't checked."))
        return
      }
      LocalNetworkCheck(host: host, port: port).run { promise.resolve($0) }
    }

    AsyncFunction("start") {
      (id: String, pcId: String, method: String, url: String, headers: [String: String], body: String?, promise: Promise) in
      self.start(id: id, pcId: pcId, method: method, url: url, headers: headers, body: body, promise: promise)
    }

    // As start, with a body from disk: one picked file, or a multipart form JavaScript laid out.
    AsyncFunction("upload") {
      (
        id: String, pcId: String, method: String, url: String, headers: [String: String], segments: [BodySegment],
        promise: Promise
      ) in
      self.upload(id: id, pcId: pcId, method: method, url: url, headers: headers, segments: segments, promise: promise)
    }

    AsyncFunction("read") { (id: String, promise: Promise) in
      guard let request = self.open.get(id) else {
        promise.reject(transportError("unknown_request", "No request \(id) is open."))
        return
      }
      request.read { result in
        switch result {
        case .success(let chunk?):
          promise.resolve(chunk as Any)
        case .success(nil):
          self.open.remove(id)
          promise.resolve(nil)
        case .failure(let error):
          self.open.remove(id)
          promise.reject(error)
        }
      }
    }

    Function("cancel") { (id: String) in
      if let request = self.open.remove(id) { request.cancel() }
    }

    Function("isPaired") { (pcId: String) throws -> Bool in
      try DeviceVault.load(pcId) != nil
    }

    AsyncFunction("drop") { (pcId: String) throws in
      try DeviceVault.delete(pcId)
    }

    AsyncFunction("dropAll") { () throws in
      try DeviceVault.deleteAll()
    }

    // Makes a secret saved by `pair` under a staging id the one for that PC, once the PC allows it.
    AsyncFunction("promote") { (stagedId: String, pcId: String) throws in
      guard let staged = try DeviceVault.load(stagedId) else {
        throw transportError("not_paired", "The new pairing's key isn't on this phone anymore. Pair the phone again.")
      }
      try DeviceVault.save(pcId, staged)
      try DeviceVault.delete(stagedId)
    }

    // Replaces the addresses a paired PC answers at with the routes it reported, each checked by its kind.
    AsyncFunction("setOrigins") { (pcId: String, json: String) throws in
      guard let secret = try DeviceVault.load(pcId) else {
        throw transportError("not_paired", "This phone isn't paired with that PC. Pair it again from the PC.")
      }
      try DeviceVault.save(pcId, DeviceSecret(origins: try checkedRoutes(json), pin: secret.pin, token: secret.token))
    }
  }

  private func start(
    id: String, pcId: String, method: String, url: String, headers: [String: String], body: String?, promise: Promise
  ) {
    guard let (prepared, pin) = authorized(pcId: pcId, method: method, url: url, headers: headers, promise: promise)
    else { return }
    var request = prepared
    if let body { request.httpBody = Data(body.utf8) }
    let pinned = PinnedRequest(pin: pin)
    open.add(id, pinned)
    send(id, pinned, request, upload: nil, promise: promise)
  }

  private func upload(
    id: String, pcId: String, method: String, url: String, headers: [String: String], segments: [BodySegment],
    promise: Promise
  ) {
    guard let (request, pin) = authorized(pcId: pcId, method: method, url: url, headers: headers, promise: promise)
    else { return }
    // Open before the body is written, so a cancel while a large file is copied still lands.
    let pinned = PinnedRequest(pin: pin)
    open.add(id, pinned)
    let body: UploadBody
    do {
      body = try UploadBody.make(segments)
    } catch {
      open.remove(id)
      promise.reject(error)
      return
    }
    send(id, pinned, request, upload: body, promise: promise) { [weak self] sent, total in
      self?.sendEvent("onUploadProgress", ["id": id, "sent": Double(sent), "total": Double(total)])
    }
  }

  /// The request to the paired PC with its device token, or nil once the promise is rejected.
  private func authorized(
    pcId: String, method: String, url: String, headers: [String: String], promise: Promise
  ) -> (URLRequest, Data)? {
    do {
      let (authorized, pin) = try authorizedRequest(pcId: pcId, url: url, headers: headers)
      var request = authorized
      request.httpMethod = method
      return (request, pin)
    } catch {
      promise.reject(error)
      return nil
    }
  }

  private func send(
    _ id: String, _ pinned: PinnedRequest, _ request: URLRequest, upload: UploadBody?, promise: Promise,
    onProgress: ((Int64, Int64) -> Void)? = nil
  ) {
    pinned.start(request, idleSeconds: requestIdleSeconds, upload: upload, onProgress: onProgress) { result in
      switch result {
      case .success(let response):
        promise.resolve(describe(response))
      case .failure(let error):
        self.open.remove(id)
        promise.reject(error)
      }
    }
  }
}

/// `url` on the paired PC with `headers` and the device token as a bearer; JavaScript's own Authorization is dropped.
func authorizedRequest(pcId: String, url: String, headers: [String: String]) throws -> (URLRequest, Data) {
  guard let secret = try DeviceVault.load(pcId) else {
    throw transportError("not_paired", "This phone isn't paired with that PC. Pair it again from the PC.")
  }
  guard let target = URL(string: url), secret.origins.contains(where: { sameOrigin(target, $0.origin) }) else {
    throw transportError("origin_mismatch", "That address isn't the paired PC's, so the request wasn't sent.")
  }
  guard let pin = pinBytes(secret.pin) else {
    throw transportError("keychain", "The paired PC's saved pin is damaged. Pair the phone again.")
  }
  guard isDeviceToken(secret.token) else {
    throw transportError("keychain", "The paired PC's saved token is damaged. Pair the phone again.")
  }
  var request = URLRequest(url: target)
  for (name, value) in headers where name.lowercased() != "authorization" {
    request.setValue(value, forHTTPHeaderField: name)
  }
  request.setValue("Bearer \(secret.token)", forHTTPHeaderField: "Authorization")
  return (request, pin)
}

/// Opens a WebSocket to the paired PC: `url` must be `wss://` on one of its saved origins, with no query or user
/// info, and the device token goes only in the upgrade's Authorization header.
func openPinnedSocket(pcId: String, url: String, events: PinnedSocketEvents) throws -> PinnedSocket {
  guard var parts = URLComponents(string: url), parts.scheme?.lowercased() == "wss" else {
    throw transportError("origin_mismatch", "A voice connection goes to the paired PC's wss:// address only.")
  }
  guard parts.query == nil, parts.user == nil, parts.password == nil, parts.fragment == nil else {
    throw transportError(
      "origin_mismatch", "A voice address carries no query or user info, so the connection wasn't opened.")
  }
  // The saved origins are https; the upgrade is checked against them under that scheme, then dialed as checked.
  parts.scheme = "https"
  guard let checked = parts.string else {
    throw transportError("origin_mismatch", "That address isn't the paired PC's, so the connection wasn't opened.")
  }
  let (authorized, pin) = try authorizedRequest(pcId: pcId, url: checked, headers: [:])
  parts.scheme = "wss"
  guard let dialed = parts.url else {
    throw transportError("origin_mismatch", "That address isn't a valid wss:// address, so the connection wasn't opened.")
  }
  var request = authorized
  request.url = dialed
  let socket = PinnedSocket(pin: pin, events: events)
  socket.open(request)
  return socket
}

private func describe(_ response: HTTPURLResponse) -> [String: Any] {
  var headers: [String: String] = [:]
  for (name, value) in response.allHeaderFields {
    if let name = name as? String { headers[name.lowercased()] = "\(value)" }
  }
  return ["status": response.statusCode, "headers": headers]
}

/// The routes JSON `[{kind, origin}]`, every one valid for its kind; any other entry refuses the whole set.
private func checkedRoutes(_ json: String) throws -> [RouteOrigin] {
  guard let entries = (try? JSONSerialization.jsonObject(with: Data(json.utf8))) as? [[String: Any]], !entries.isEmpty
  else {
    throw transportError("invalid_origin", "The PC's addresses for this phone weren't a list of routes, so none were saved.")
  }
  var routes: [RouteOrigin] = []
  for entry in entries {
    guard let kind = entry["kind"] as? String, let origin = entry["origin"] as? String,
      let checked = routeOrigin(kind: kind, origin: origin)
    else {
      throw transportError(
        "invalid_origin", "The PC reported an address this phone won't use (a \((entry["kind"] as? String) ?? "unnamed") route), so none were saved.")
    }
    let route = RouteOrigin(kind: kind, origin: checked)
    if !routes.contains(route) { routes.append(route) }
  }
  return routes
}

/// Same scheme (https only), host and port, the port defaulted to 443 when the URL names none.
private func sameOrigin(_ url: URL, _ origin: String) -> Bool {
  guard let expected = URL(string: origin), url.scheme == "https", expected.scheme == "https" else { return false }
  return url.host?.lowercased() == expected.host?.lowercased() && (url.port ?? 443) == (expected.port ?? 443)
}

/// Whether `token` is a device token as the PC issues them; anything else is refused before it is saved or sent.
func isDeviceToken(_ token: String) -> Bool {
  token.count > tokenPrefix.count && token.hasPrefix(tokenPrefix)
    && token.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "_" || $0 == "-") }
}

private final class OpenRequests: @unchecked Sendable {
  private let lock = NSLock()
  private var byId: [String: PinnedRequest] = [:]

  func add(_ id: String, _ request: PinnedRequest) { lock.withLock { byId[id] = request } }
  func get(_ id: String) -> PinnedRequest? { lock.withLock { byId[id] } }
  @discardableResult
  func remove(_ id: String) -> PinnedRequest? { lock.withLock { byId.removeValue(forKey: id) } }
}

/// Every offered address is tried at once; the first to finish the pinned handshake gets the
/// pairing request. The invitation is single use, so it goes to one address only.
private final class Pairing: @unchecked Sendable {
  private let pcId: String
  private let pinHex: String
  private let headers: [String: String]
  private let body: String
  private let promise: Promise
  private var homeOrigins: [String] = []
  private let lock = NSLock()
  private var probes: [PinnedRequest] = []
  private var pending = 0
  private var decided = false
  private var sawPinMismatch = false

  init(pcId: String, pinHex: String, headers: [String: String], body: String, promise: Promise) {
    self.pcId = pcId
    self.pinHex = pinHex
    self.headers = headers
    self.body = body
    self.promise = promise
  }

  func run(_ origins: [String]) {
    guard let pin = pinBytes(pinHex) else {
      promise.reject(transportError("invalid_pin", "The pairing code's pin isn't 64 hex characters."))
      return
    }
    let home = origins.map(homeNetworkOrigin)
    guard home.allSatisfy({ $0 != nil }) else {
      promise.reject(
        transportError(
          "not_home_origin",
          "This code isn't from a GAIA PC on your home network, so this phone won't pair with it. On your PC, open Settings, then Phones and tablets, and show a new code."
        ))
      return
    }
    let targets = home.compactMap { origin -> (String, URL)? in
      guard let origin, let url = URL(string: origin + probeRoute) else { return nil }
      return (origin, url)
    }
    guard !targets.isEmpty else {
      promise.reject(transportError("unreachable", "The pairing code offers no address this phone can use."))
      return
    }
    homeOrigins = targets.map { $0.0 }
    lock.withLock { pending = targets.count }
    for (origin, url) in targets {
      let probe = PinnedRequest(pin: pin)
      lock.withLock { probes.append(probe) }
      probe.start(URLRequest(url: url), idleSeconds: probeSeconds) { result in
        self.probed(origin, pin: pin, result)
      }
    }
  }

  private func probed(_ origin: String, pin: Data, _ result: Result<HTTPURLResponse, Exception>) {
    lock.lock()
    if decided {
      lock.unlock()
      return
    }
    pending -= 1
    switch result {
    case .success(let response):
      decided = true
      let probes = self.probes
      lock.unlock()
      probes.forEach { $0.cancel() }
      if response.statusCode == 403 {
        promise.reject(transportError("not_home_network", "The PC answers devices on its home network only."))
        return
      }
      redeem(origin, pin: pin)
    case .failure(let error):
      if error.code == "pin_mismatch" { sawPinMismatch = true }
      let last = pending == 0
      if last { decided = true }
      let mismatch = sawPinMismatch
      lock.unlock()
      guard last else { return }
      promise.reject(
        mismatch
          ? transportError(
            "pin_mismatch",
            "The PC's certificate doesn't match its pairing code. Show a new code on the PC and scan it again.")
          : transportError(
            "unreachable",
            "Couldn't reach the PC at any address in its pairing code. Connect this phone to the same Wi-Fi as the PC.")
      )
    }
  }

  private func redeem(_ origin: String, pin: Data) {
    guard let url = URL(string: origin + pairRoute) else {
      promise.reject(transportError("unreachable", "The pairing code's address \(origin) isn't valid."))
      return
    }
    var request = URLRequest(url: url)
    request.httpMethod = "POST"
    for (name, value) in headers { request.setValue(value, forHTTPHeaderField: name) }
    request.httpBody = Data(body.utf8)
    let pinned = PinnedRequest(pin: pin)
    pinned.start(request, idleSeconds: redeemSeconds) { result in
      switch result {
      case .failure(let error):
        self.promise.reject(error)
      case .success(let response):
        pinned.readAll { read in
          switch read {
          case .failure(let error):
            self.promise.reject(error)
          case .success(let data):
            self.finish(origin, status: response.statusCode, data: data)
          }
        }
      }
    }
  }

  private func finish(_ origin: String, status: Int, data: Data) {
    guard status == 200 else {
      promise.resolve(["status": status, "origin": origin, "body": String(decoding: withoutToken(data), as: UTF8.self)])
      return
    }
    guard var answer = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
      let token = answer.removeValue(forKey: "token") as? String, isDeviceToken(token)
    else {
      promise.reject(transportError("bad_response", "The PC's pairing answer had no device token."))
      return
    }
    do {
      try DeviceVault.save(pcId, DeviceSecret(
          origins: homeOrigins.map { RouteOrigin(kind: "home", origin: $0) }, pin: pinHex.lowercased(), token: token))
      let rest = try JSONSerialization.data(withJSONObject: answer)
      promise.resolve(["status": status, "origin": origin, "body": String(decoding: rest, as: UTF8.self)])
    } catch {
      promise.reject(error)
    }
  }
}
