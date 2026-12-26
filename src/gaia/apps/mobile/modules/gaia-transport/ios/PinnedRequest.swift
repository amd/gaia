// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import ExpoModulesCore
import Foundation

private let progressSeconds: TimeInterval = 0.1

/// How long a request may take to reach a pinned TLS session; the PC's listener allows a handshake 10 s too.
let setupSecondsLimit: TimeInterval = 10

/// One request over TLS pinned to a PC's certificate: the leaf's SHA-256 must match, and nothing
/// else about the certificate is checked. Redirects are refused, and nothing is cached or stored.
final class PinnedRequest: NSObject, URLSessionDataDelegate, @unchecked Sendable {
  typealias Read = (Result<Data?, Exception>) -> Void

  private let pin: Data
  private let lock = NSLock()
  private var task: URLSessionDataTask?
  private var onResponse: ((Result<HTTPURLResponse, Exception>) -> Void)?
  private var pinMismatch = false
  private var cancelled = false
  private var connected = false
  private var stalledAfter: TimeInterval?
  private var buffer = Data()
  private var ended = false
  private var failure: Exception?
  private var waiting: Read?
  private var temporary: URL?
  private var onProgress: ((Int64, Int64) -> Void)?
  private var lastProgressAt: TimeInterval = 0

  init(pin: Data) {
    self.pin = pin
  }

  /// With `upload`, the body is sent from its file, and a temporary one is deleted when the request ends.
  /// `onProgress` hears the bytes sent of the body's total, at most every `progressSeconds`, and once at the end.
  /// A request that reaches no pinned TLS session within `setupSeconds` is stopped as a network failure.
  func start(
    _ request: URLRequest,
    idleSeconds: TimeInterval,
    upload: UploadBody? = nil,
    onProgress: ((Int64, Int64) -> Void)? = nil,
    setupSeconds: TimeInterval = setupSecondsLimit,
    onResponse: @escaping (Result<HTTPURLResponse, Exception>) -> Void
  ) {
    let config = URLSessionConfiguration.ephemeral
    config.tlsMinimumSupportedProtocolVersion = .TLSv12
    config.timeoutIntervalForRequest = idleSeconds
    config.httpCookieStorage = nil
    config.httpShouldSetCookies = false
    config.urlCache = nil
    config.urlCredentialStorage = nil
    config.requestCachePolicy = .reloadIgnoringLocalAndRemoteCacheData
    let queue = OperationQueue()
    queue.maxConcurrentOperationCount = 1
    let session = URLSession(configuration: config, delegate: self, delegateQueue: queue)
    var request = request
    request.httpShouldHandleCookies = false
    let task: URLSessionDataTask
    if let upload {
      task = session.uploadTask(with: request, fromFile: upload.file)
    } else {
      task = session.dataTask(with: request)
    }
    let cancelledEarly = lock.withLock { () -> Bool in
      self.onResponse = onResponse
      self.task = task
      self.temporary = upload?.temporary
      self.onProgress = onProgress
      return cancelled
    }
    task.resume()
    if cancelledEarly { task.cancel() }
    DispatchQueue.global().asyncAfter(deadline: .now() + setupSeconds) { [weak self] in
      self?.stopUnlessConnected(after: setupSeconds)
    }
    // The session keeps its delegate until it is invalidated; this lets it go once the task ends.
    session.finishTasksAndInvalidate()
  }

  func cancel() {
    let task = lock.withLock { () -> URLSessionDataTask? in
      cancelled = true
      return self.task
    }
    task?.cancel()
  }

  private func stopUnlessConnected(after seconds: TimeInterval) {
    let task = lock.withLock { () -> URLSessionDataTask? in
      if connected || cancelled || ended || pinMismatch { return nil }
      stalledAfter = seconds
      return self.task
    }
    task?.cancel()
  }

  /// The body received since the last read; nil once it has all arrived.
  func read(_ done: @escaping Read) {
    lock.lock()
    if !buffer.isEmpty {
      let chunk = buffer
      buffer = Data()
      lock.unlock()
      done(.success(chunk))
      return
    }
    if ended {
      let failure = self.failure
      lock.unlock()
      done(failure.map { .failure($0) } ?? .success(nil))
      return
    }
    waiting = done
    lock.unlock()
  }

  func readAll(_ done: @escaping (Result<Data, Exception>) -> Void) {
    var body = Data()
    func next() {
      read { result in
        switch result {
        case .success(let chunk?):
          body.append(chunk)
          next()
        case .success(nil):
          done(.success(body))
        case .failure(let error):
          done(.failure(error))
        }
      }
    }
    next()
  }

  // MARK: - URLSession delegate

  func urlSession(
    _ session: URLSession,
    task: URLSessionTask,
    didReceive challenge: URLAuthenticationChallenge,
    completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void
  ) {
    answerByPin(challenge, pin: pin, onMismatch: { lock.withLock { pinMismatch = true } }) { disposition, credential in
      if disposition == .useCredential { lock.withLock { connected = true } }
      completionHandler(disposition, credential)
    }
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
    _ session: URLSession,
    dataTask: URLSessionDataTask,
    didReceive response: URLResponse,
    completionHandler: @escaping (URLSession.ResponseDisposition) -> Void
  ) {
    let callback = lock.withLock { () -> ((Result<HTTPURLResponse, Exception>) -> Void)? in
      defer { onResponse = nil }
      return onResponse
    }
    guard let http = response as? HTTPURLResponse else {
      callback?(.failure(transportError("network", "The PC answered with something other than HTTP.")))
      completionHandler(.cancel)
      return
    }
    callback?(.success(http))
    completionHandler(.allow)
  }

  func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
    lock.lock()
    if let waiting {
      self.waiting = nil
      lock.unlock()
      waiting(.success(data))
      return
    }
    buffer.append(data)
    lock.unlock()
  }

  func urlSession(
    _ session: URLSession,
    task: URLSessionTask,
    didSendBodyData bytesSent: Int64,
    totalBytesSent: Int64,
    totalBytesExpectedToSend: Int64
  ) {
    guard totalBytesExpectedToSend > 0 else { return }
    let now = ProcessInfo.processInfo.systemUptime
    let report = lock.withLock { () -> ((Int64, Int64) -> Void)? in
      guard let onProgress else { return nil }
      let finished = totalBytesSent >= totalBytesExpectedToSend
      guard finished || now - lastProgressAt >= progressSeconds else { return nil }
      lastProgressAt = now
      if finished { self.onProgress = nil }
      return onProgress
    }
    report?(totalBytesSent, totalBytesExpectedToSend)
  }

  func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
    lock.lock()
    let failure = error.map { describe($0) }
    ended = true
    onProgress = nil
    self.failure = failure
    let callback = onResponse
    onResponse = nil
    let waiting = self.waiting
    self.waiting = nil
    let temporary = self.temporary
    self.temporary = nil
    lock.unlock()
    if let temporary { removeTemporary(temporary) }
    callback?(.failure(failure ?? transportError("network", "The PC closed the connection without answering.")))
    waiting?(failure.map { .failure($0) } ?? .success(nil))
  }

  // MARK: - Private

  /// Called with the lock held.
  private func describe(_ error: Error) -> Exception {
    if pinMismatch {
      return transportError(
        "pin_mismatch",
        "The PC's certificate doesn't match the one this phone paired with. Pair the phone again from the PC."
      )
    }
    if let stalledAfter, !cancelled {
      return transportError(
        "network",
        "The PC didn't finish connecting within \(Int(stalledAfter)) s, so the request was stopped."
      )
    }
    if cancelled || (error as? URLError)?.code == .cancelled {
      return transportError("aborted", "The request was canceled.")
    }
    return transportError("network", "Couldn't reach the PC: \(error.localizedDescription)")
  }
}
