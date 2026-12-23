// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import ExpoModulesCore
import GameController

/// Whether a hardware keyboard is in use (a physical key was pressed), whether one is connected, and, only while JS captures,
/// the few navigation keys a list moves by. No key is kept or sent otherwise: a press only sets a flag.
public class GaiaHardwareKeyboardModule: Module {
  private var capturing = false
  private var observers: [NSObjectProtocol] = []
  private let pressedLock = NSLock()
  private var pressed = false

  public func definition() -> ModuleDefinition {
    Name("GaiaHardwareKeyboard")

    Events("onUse", "onChange", "onKey")

    Function("keyPressed") { () -> Bool in
      self.withPressed { $0 }
    }

    Function("forget") {
      self.withPressed { $0 = false }
    }

    Function("setCapturing") { (on: Bool) in
      DispatchQueue.main.async {
        self.capturing = on
      }
    }

    OnCreate {
      DispatchQueue.main.async {
        let center = NotificationCenter.default
        for name in [Notification.Name.GCKeyboardDidConnect, .GCKeyboardDidDisconnect] {
          self.observers.append(center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
            guard let self else { return }
            self.sendEvent("onChange", ["attached": GCKeyboard.coalesced != nil])
            // A newly connected keyboard is a new coalesced input, without the handler.
            self.listen()
          })
        }
        self.listen()
      }
    }

    OnDestroy {
      self.observers.forEach { NotificationCenter.default.removeObserver($0) }
      self.observers = []
      DispatchQueue.main.async { GCKeyboard.coalesced?.keyboardInput?.keyChangedHandler = nil }
    }
  }

  private func withPressed<T>(_ body: (inout Bool) -> T) -> T {
    pressedLock.lock()
    defer { pressedLock.unlock() }
    return body(&pressed)
  }

  // GCKeyboard reports physical keys only; the on-screen keyboard never reaches it.
  private func listen() {
    GCKeyboard.coalesced?.keyboardInput?.keyChangedHandler = { [weak self] keyboard, _, keyCode, down in
      guard down, let self else { return }
      let first = self.withPressed { pressed -> Bool in
        defer { pressed = true }
        return !pressed
      }
      if first { self.sendEvent("onUse", [:]) }
      guard self.capturing, let key = Self.navigationKey(keyCode, command: Self.commandHeld(keyboard)) else { return }
      self.sendEvent("onKey", ["key": key])
    }
  }

  private static func commandHeld(_ keyboard: GCKeyboardInput) -> Bool {
    keyboard.button(forKeyCode: .leftGUI)?.isPressed == true || keyboard.button(forKeyCode: .rightGUI)?.isPressed == true
  }

  // Apple keyboards have no Home or End key: Command-Up and Command-Down stand in, as in macOS lists.
  private static func navigationKey(_ code: GCKeyCode, command: Bool) -> String? {
    switch code {
    case .upArrow: return command ? "home" : "up"
    case .downArrow: return command ? "end" : "down"
    case .home: return "home"
    case .end: return "end"
    case .returnOrEnter, .keypadEnter: return command ? nil : "enter"
    case .spacebar: return command ? nil : "space"
    default: return nil
    }
  }
}
