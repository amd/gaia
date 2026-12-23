// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// PinnedSocket against socket_server.py over real TLS (run.sh builds and runs it).
import Foundation

let port = CommandLine.arguments[1]
let pin = pinBytes(CommandLine.arguments[2])!
let token = "gaiad_test-token"
var failed = 0
func check(_ ok: Bool, _ what: String) {
  print((ok ? "ok   " : "FAIL ") + what)
  if !ok { failed += 1 }
}

final class Recorder: @unchecked Sendable {
  private let lock = NSLock()
  private let opened = DispatchSemaphore(value: 0)
  private let message = DispatchSemaphore(value: 0)
  private let ended = DispatchSemaphore(value: 0)
  private(set) var texts: [String] = []
  private(set) var binaries: [Data] = []
  private(set) var ends: [SocketEnd] = []
  private(set) var didOpen = false

  var events: PinnedSocketEvents {
    PinnedSocketEvents(
      onOpen: { self.lock.withLock { self.didOpen = true }; self.opened.signal() },
      onText: { text in self.lock.withLock { self.texts.append(text) }; self.message.signal() },
      onBinary: { data in self.lock.withLock { self.binaries.append(data) }; self.message.signal() },
      onEnd: { end in self.lock.withLock { self.ends.append(end) }; self.ended.signal() })
  }

  func waitOpen() -> Bool { opened.wait(timeout: .now() + 10) == .success }
  func waitMessages(_ count: Int) -> Bool {
    (0..<count).allSatisfy { _ in message.wait(timeout: .now() + 10) == .success }
  }
  func waitEnd() -> SocketEnd? {
    guard ended.wait(timeout: .now() + 10) == .success else { return nil }
    // onEnd comes once; give a late second call a moment to show up.
    Thread.sleep(forTimeInterval: 0.2)
    return lock.withLock { ends.count == 1 ? ends[0] : nil }
  }
}

func connect(_ path: String, pin: Data = pin, pingSeconds: TimeInterval = socketPingSeconds) -> (PinnedSocket, Recorder) {
  let recorder = Recorder()
  var request = URLRequest(url: URL(string: "wss://127.0.0.1:\(port)\(path)")!)
  request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
  let socket = PinnedSocket(pin: pin, events: recorder.events, pingSeconds: pingSeconds)
  socket.open(request)
  return (socket, recorder)
}

do {
  let (socket, phone) = connect("/echo")
  check(phone.waitOpen(), "the pinned PC opens")
  check(phone.waitMessages(2), "the PC's first text and binary arrive")
  let seen = (try? JSONSerialization.jsonObject(with: Data((phone.texts.first ?? "").utf8))) as? [String: Any] ?? [:]
  check(seen["authorization"] as? String == "Bearer \(token)", "the upgrade carries the bearer")
  check(seen["origin"] is NSNull && seen["cookie"] is NSNull, "the upgrade has no Origin and no cookie")
  check(seen["path"] as? String == "/echo", "no query on the upgrade")
  check(phone.binaries.first == Data([1, 2, 3, 4]), "binary frames arrive as sent")
  check(socket.send(text: "{\"type\":\"start\"}"), "a text frame is queued")
  check(socket.send(data: Data(count: 3200)), "a mic-sized binary frame is queued")
  check(phone.waitMessages(2), "the PC echoes both")
  check(phone.texts.last == "{\"type\":\"start\"}" && phone.binaries.last?.count == 3200, "the echo matches")
  socket.close()
  let end = phone.waitEnd()
  check(end?.code == 1000 && end?.failure == nil, "a normal close ends once, without a failure")
  check(!socket.send(text: "{}"), "nothing is sent after close")
}

do {
  let (_, phone) = connect("/echo", pin: pinBytes(String(repeating: "0", count: 64))!)
  let end = phone.waitEnd()
  check(end?.failure?.code == "pin_mismatch" && !phone.didOpen, "another certificate is refused as pin_mismatch")
}

do {
  let (_, phone) = connect("/refuse")
  let end = phone.waitEnd()
  check(end?.failure?.code == "refused" && end?.status == 403, "a 403 handshake ends as refused with its status")
}

do {
  let (_, phone) = connect("/revoke")
  let end = phone.waitEnd()
  check(end?.code == 1008 && end?.reason == "device revoked", "the PC's 1008 and reason reach the caller")
}

do {
  let (socket, phone) = connect("/hold")
  check(phone.waitOpen(), "a quiet socket opens")
  check(!socket.send(data: Data(count: socketMaxQueuedBytes + 2)), "past the send buffer, the send is refused")
  check(phone.waitEnd()?.failure?.code == "session_lost", "and the socket ends as session_lost")
}

do {
  let (_, phone) = connect("/big")
  let end = phone.waitEnd()
  check(end?.code == 1009 && end?.failure?.code == "network" && phone.binaries.isEmpty, "a message over 1 MiB ends the socket as 1009")
}

do {
  let (socket, phone) = connect("/hold", pingSeconds: 1)
  check(phone.waitOpen(), "a pinging socket opens")
  Thread.sleep(forTimeInterval: 3.5)
  check(phone.ends.isEmpty, "answered pings keep it open")
  socket.close()
  check(phone.waitEnd()?.failure == nil, "and it closes cleanly")
}

print(failed == 0 ? "all passed" : "\(failed) failed")
exit(failed == 0 ? 0 : 1)
