// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import Foundation

let socketPingSeconds: TimeInterval = 15
let socketMaxQueuedBytes = 1 << 20
let socketMaxMessageBytes = 1 << 20
private let socketSetupSeconds: TimeInterval = 10
private let socketCloseGraceSeconds: TimeInterval = 5

/// Why a socket ended, with the code JavaScript sees and an actionable message.
struct SocketFailure: Error, Equatable {
  let code: String
  let message: String
}

/// How a socket ended. `code` and `reason` are the WebSocket close; `status` is the handshake's HTTP status when the
/// PC refused the upgrade; `failure` is set for every end the app didn't ask for with a normal close.
struct SocketEnd {
  let code: Int
  let reason: String
  let status: Int?
  let failure: SocketFailure?
}

/// Callbacks arrive one at a time on the socket's own queue; `onEnd` comes exactly once and nothing follows it.
struct PinnedSocketEvents {
  var onOpen: () -> Void
  var onText: (String) -> Void
  var onBinary: (Data) -> Void
  var onEnd: (SocketEnd) -> Void
}

/// A WebSocket over TLS pinned to a PC's certificate, with the same pin check as PinnedRequest. No cookies, cache,
/// Origin or redirects; a ping every `pingSeconds` turns a dead link into a network end. Reconnecting is the caller's.
final class PinnedSocket: NSObject, URLSessionWebSocketDelegate, @unchecked Sendable {
  private let pin: Data
  private let events: PinnedSocketEvents
  private let pingSeconds: TimeInterval
  private let maxQueuedBytes: Int
  private let maxMessageBytes: Int
  private let queue: OperationQueue = {
    let queue = OperationQueue()
    queue.maxConcurrentOperationCount = 1
    return queue
  }()
  private let timers = DispatchQueue(label: "ai.amd.gaia.transport.socket-timers")
  private let lock = NSLock()
  private var session: URLSession?
  private var task: URLSessionWebSocketTask?
  private var pinMismatch = false
  private var opened = false
  private var closing = false
  private var ended = false
  private var queuedBytes = 0
  private var pingOutstanding = false
  private var peerClose: SocketEnd?
  private var pinger: DispatchSourceTimer?

  init(
    pin: Data, events: PinnedSocketEvents, pingSeconds: TimeInterval = socketPingSeconds,
    maxQueuedBytes: Int = socketMaxQueuedBytes, maxMessageBytes: Int = socketMaxMessageBytes
  ) {
    self.maxMessageBytes = maxMessageBytes
    self.pin = pin
    self.events = events
    self.pingSeconds = pingSeconds
    self.maxQueuedBytes = maxQueuedBytes
  }

  func open(_ request: URLRequest) {
    let config = URLSessionConfiguration.ephemeral
    config.tlsMinimumSupportedProtocolVersion = .TLSv12
    config.httpCookieStorage = nil
    config.httpShouldSetCookies = false
    config.urlCache = nil
    config.urlCredentialStorage = nil
    config.requestCachePolicy = .reloadIgnoringLocalAndRemoteCacheData
    let session = URLSession(configuration: config, delegate: self, delegateQueue: queue)
    var request = request
    request.httpShouldHandleCookies = false
    let task = session.webSocketTask(with: request)
    task.maximumMessageSize = maxMessageBytes
    let endedEarly = lock.withLock { () -> Bool in
      self.session = session
      self.task = task
      return ended
    }
    guard !endedEarly else {
      session.invalidateAndCancel()
      return
    }
    task.resume()
    receive(task)
    timers.asyncAfter(deadline: .now() + socketSetupSeconds) { [weak self] in
      guard let self, self.lock.withLock({ !self.opened }) else { return }
      self.end(
        SocketEnd(
          code: 1006, reason: "", status: nil,
          failure: SocketFailure(
            code: "network",
            message: "The PC didn't finish connecting within \(Int(socketSetupSeconds)) s, so the voice connection was stopped."
          )))
    }
  }

  /// False once the socket is ending; past `maxQueuedBytes` waiting to go out, the socket ends as session_lost.
  @discardableResult
  func send(text: String) -> Bool { send(.string(text), size: text.utf8.count) }

  @discardableResult
  func send(data: Data) -> Bool { send(.data(data), size: data.count) }

  /// Starts the closing handshake; `onEnd` follows once the PC answers it, or after a short grace. Idempotent.
  func close(code: Int = 1000, reason: String = "") {
    let open = lock.withLock { () -> URLSessionWebSocketTask? in
      guard !ended, !closing else { return nil }
      closing = true
      return task
    }
    guard let open else { return }
    open.cancel(with: URLSessionWebSocketTask.CloseCode(rawValue: code) ?? .normalClosure, reason: Data(reason.utf8))
    timers.asyncAfter(deadline: .now() + socketCloseGraceSeconds) { [weak self] in
      self?.end(SocketEnd(code: code, reason: reason, status: nil, failure: nil))
    }
  }

  /// Drops the connection at once, without a closing handshake; `onEnd` reports it as aborted.
  func cancel() {
    end(
      SocketEnd(
        code: 1006, reason: "", status: nil,
        failure: SocketFailure(code: "aborted", message: "The voice connection was closed on this phone.")))
  }

  // MARK: - URLSession delegate

  func urlSession(
    _ session: URLSession,
    task: URLSessionTask,
    didReceive challenge: URLAuthenticationChallenge,
    completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void
  ) {
    answerByPin(challenge, pin: pin, onMismatch: { lock.withLock { pinMismatch = true } }, completionHandler)
  }

  func urlSession(
    _ session: URLSession,
    task: URLSessionTask,
    willPerformHTTPRedirection response: HTTPURLResponse,
    newRequest request: URLRequest,
    completionHandler: @escaping (URLRequest?) -> Void
  ) {
    completionHandler(nil)
  }

  func urlSession(
    _ session: URLSession, webSocketTask: URLSessionWebSocketTask, didOpenWithProtocol protocol: String?
  ) {
    let first = lock.withLock { () -> Bool in
      guard !ended, !opened else { return false }
      opened = true
      return true
    }
    guard first else { return }
    startPinging(webSocketTask)
    events.onOpen()
  }

  func urlSession(
    _ session: URLSession, webSocketTask: URLSessionWebSocketTask,
    didCloseWith closeCode: URLSessionWebSocketTask.CloseCode, reason: Data?
  ) {
    let end = SocketEnd(
      code: closeCode.rawValue, reason: reason.map { String(decoding: $0, as: UTF8.self) } ?? "", status: nil,
      failure: nil)
    lock.withLock { peerClose = end }
    self.end(end)
  }

  func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
    end(failure(task, error))
  }

  // MARK: - Private

  private func send(_ message: URLSessionWebSocketTask.Message, size: Int) -> Bool {
    let state = lock.withLock { () -> (URLSessionWebSocketTask?, Bool) in
      guard !ended, !closing, let task else { return (nil, false) }
      if queuedBytes + size > maxQueuedBytes { return (task, true) }
      queuedBytes += size
      return (task, false)
    }
    guard let task = state.0 else { return false }
    if state.1 {
      end(
        SocketEnd(
          code: 1006, reason: "", status: nil,
          failure: SocketFailure(
            code: "session_lost",
            message: "The connection to the PC is too slow to keep up, so the voice session was stopped. Check the Wi-Fi and try again."
          )))
      return false
    }
    task.send(message) { [weak self] _ in
      // A failed send ends the task, and didCompleteWithError reports it.
      guard let self else { return }
      self.lock.withLock { self.queuedBytes -= size }
    }
    return true
  }

  private func receive(_ task: URLSessionWebSocketTask) {
    task.receive { [weak self] result in
      // A failed receive is reported by didCompleteWithError or didCloseWith.
      guard let self, case .success(let message) = result else { return }
      guard self.lock.withLock({ !self.ended }) else { return }
      let size: Int
      switch message {
      case .string(let text): size = text.utf8.count
      case .data(let data): size = data.count
      @unknown default: size = 0
      }
      // URLSession's maximumMessageSize let a message just over it through, so the cap is checked here too.
      guard size <= self.maxMessageBytes else {
        task.cancel(with: .messageTooBig, reason: nil)
        self.end(
          SocketEnd(
            code: URLSessionWebSocketTask.CloseCode.messageTooBig.rawValue, reason: "", status: nil,
            failure: SocketFailure(
              code: "network",
              message: "The PC sent a message over \(self.maxMessageBytes / 1024) KiB, so the voice connection was closed.")))
        return
      }
      switch message {
      case .string(let text): self.events.onText(text)
      case .data(let data): self.events.onBinary(data)
      @unknown default: break
      }
      self.receive(task)
    }
  }

  private func startPinging(_ task: URLSessionWebSocketTask) {
    let timer = DispatchSource.makeTimerSource(queue: timers)
    timer.schedule(deadline: .now() + pingSeconds, repeating: pingSeconds)
    timer.setEventHandler { [weak self] in
      guard let self else { return }
      let unanswered = self.lock.withLock { () -> Bool in
        if self.pingOutstanding { return true }
        self.pingOutstanding = true
        return false
      }
      if unanswered {
        self.end(
          SocketEnd(
            code: 1006, reason: "", status: nil,
            failure: SocketFailure(
              code: "network",
              message: "The PC stopped answering for \(Int(self.pingSeconds)) s, so the voice connection was closed.")))
        return
      }
      task.sendPing { [weak self] error in
        guard let self, error == nil else { return }
        self.lock.withLock { self.pingOutstanding = false }
      }
    }
    let keep = lock.withLock { () -> Bool in
      guard !ended else { return false }
      pinger = timer
      return true
    }
    if keep { timer.resume() }
  }

  private func failure(_ task: URLSessionTask, _ error: Error?) -> SocketEnd {
    let status = (task.response as? HTTPURLResponse)?.statusCode
    return lock.withLock { () -> SocketEnd in
      // The PC's own close (a 1008 revoke) stays the reason when the link drops right after it.
      if let peerClose { return peerClose }
      let failure: SocketFailure
      if pinMismatch {
        failure = SocketFailure(
          code: "pin_mismatch",
          message: "The PC's certificate doesn't match the one this phone paired with. Pair the phone again from the PC.")
      } else if !opened, let status, status == 401 || status == 403 {
        failure = SocketFailure(code: "refused", message: "The PC refused the voice connection (HTTP \(status)).")
      } else if !opened, let status, status != 101 {
        failure = SocketFailure(
          code: "network", message: "The PC answered the voice connection with HTTP \(status) instead of opening it.")
      } else if let error {
        failure = SocketFailure(code: "network", message: "Lost the connection to the PC: \(error.localizedDescription)")
      } else {
        failure = SocketFailure(code: "network", message: "The PC closed the voice connection without a reason.")
      }
      return SocketEnd(code: 1006, reason: "", status: opened ? nil : status, failure: failure)
    }
  }

  private func end(_ end: SocketEnd) {
    let state = lock.withLock { () -> (URLSessionWebSocketTask?, URLSession?, DispatchSourceTimer?)? in
      guard !ended else { return nil }
      ended = true
      let state = (task, session, pinger)
      pinger = nil
      return state
    }
    guard let (task, session, pinger) = state else { return }
    pinger?.cancel()
    if task?.state == .running { task?.cancel(with: .goingAway, reason: nil) }
    // The session holds this delegate until it is invalidated.
    session?.invalidateAndCancel()
    queue.addOperation { self.events.onEnd(end) }
  }
}
