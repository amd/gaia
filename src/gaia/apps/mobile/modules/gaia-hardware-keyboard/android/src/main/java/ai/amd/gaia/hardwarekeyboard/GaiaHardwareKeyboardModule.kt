// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package ai.amd.gaia.hardwarekeyboard

import android.annotation.TargetApi
import android.app.Activity
import android.content.ComponentCallbacks
import android.content.Context
import android.content.res.Configuration
import android.os.Handler
import android.os.Looper
import android.view.InputDevice
import android.view.KeyEvent
import android.view.KeyboardShortcutGroup
import android.view.Menu
import android.view.Window
import android.widget.EditText
import expo.modules.kotlin.exception.Exceptions
import expo.modules.kotlin.modules.Module
import expo.modules.kotlin.modules.ModuleDefinition
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Whether a hardware keyboard is in use (a physical key was pressed), whether one is attached, and, only while JS captures, the few
 * navigation keys a list moves by. No key is kept or sent otherwise: a press only sets a flag.
 */
class GaiaHardwareKeyboardModule : Module() {
  private val context: Context
    get() = appContext.reactContext ?: throw Exceptions.ReactContextLost()

  private val main = Handler(Looper.getMainLooper())
  @Volatile private var capturing = false
  private val pressed = AtomicBoolean(false)
  private var wrapped: Pair<Window, KeyWindowCallback>? = null
  private var configWatch: ComponentCallbacks? = null
  private var lastAttached: Boolean? = null

  override fun definition() = ModuleDefinition {
    Name("GaiaHardwareKeyboard")

    Events("onUse", "onChange", "onKey")

    Function("keyPressed") { pressed.get() }

    Function("forget") { pressed.set(false) }

    Function("setCapturing") { on: Boolean ->
      main.post { capturing = on }
      Unit
    }

    OnCreate {
      main.post { appContext.currentActivity?.let { wrap(it) } }
    }

    OnStartObserving("onChange") {
      lastAttached = attached(context.resources.configuration)
      val watch = object : ComponentCallbacks {
        override fun onConfigurationChanged(newConfig: Configuration) = report(attached(newConfig))
        override fun onLowMemory() {}
      }
      context.applicationContext.registerComponentCallbacks(watch)
      configWatch = watch
    }

    OnStopObserving("onChange") {
      configWatch?.let { context.applicationContext.unregisterComponentCallbacks(it) }
      configWatch = null
    }

    OnActivityEntersForeground {
      appContext.currentActivity?.let { activity ->
        if (configWatch != null) report(attached(activity.resources.configuration))
        wrap(activity)
      }
    }

    OnActivityEntersBackground { unwrap() }

    OnActivityDestroys { unwrap() }

    OnDestroy {
      unwrap()
      configWatch?.let { appContext.reactContext?.applicationContext?.unregisterComponentCallbacks(it) }
      configWatch = null
    }
  }

  private fun attached(config: Configuration): Boolean =
    config.keyboard == Configuration.KEYBOARD_QWERTY && config.hardKeyboardHidden == Configuration.HARDKEYBOARDHIDDEN_NO

  private fun report(now: Boolean) {
    if (now == lastAttached) return
    lastAttached = now
    sendEvent("onChange", mapOf("attached" to now))
  }

  private fun wrap(activity: Activity) {
    val window = activity.window ?: return
    if (wrapped?.first === window && window.callback === wrapped?.second) return
    unwrap()
    val original = window.callback ?: return
    val callback = KeyWindowCallback(original, activity, { capturing }, ::sawKey) { key -> sendEvent("onKey", mapOf("key" to key)) }
    window.callback = callback
    wrapped = window to callback
  }

  // The first physical key press since launch or the last forget; nothing about the key leaves here.
  private fun sawKey(event: KeyEvent) {
    if (event.action != KeyEvent.ACTION_DOWN || pressed.get() || !fromHardwareKeyboard(event)) return
    if (pressed.compareAndSet(false, true)) sendEvent("onUse", emptyMap<String, Any>())
  }

  // Puts the original back; if something wrapped over ours since, ours stays in its chain but passes everything through.
  private fun unwrap() {
    val (window, callback) = wrapped ?: return
    wrapped = null
    callback.active = false
    if (window.callback === callback) window.callback = callback.original
  }
}

private val NAV_KEYS = mapOf(
  KeyEvent.KEYCODE_DPAD_UP to "up",
  KeyEvent.KEYCODE_DPAD_DOWN to "down",
  KeyEvent.KEYCODE_MOVE_HOME to "home",
  KeyEvent.KEYCODE_MOVE_END to "end",
  KeyEvent.KEYCODE_ENTER to "enter",
  KeyEvent.KEYCODE_NUMPAD_ENTER to "enter",
  KeyEvent.KEYCODE_SPACE to "space",
)

// The soft keyboard, the navigation bar and adb input come from virtual devices; volume and power keys aren't alphabetic.
private fun fromHardwareKeyboard(event: KeyEvent): Boolean {
  val device = event.device ?: return false
  return !device.isVirtual && event.isFromSource(InputDevice.SOURCE_KEYBOARD) && device.keyboardType == InputDevice.KEYBOARD_TYPE_ALPHABETIC
}

/**
 * Notes that a key was pressed, and while capturing takes the named keys before the view tree sees them, unless a text field has focus;
 * every event it doesn't take goes to the original callback.
 */
private class KeyWindowCallback(
  val original: Window.Callback,
  private val activity: Activity,
  private val capturing: () -> Boolean,
  private val sawKey: (KeyEvent) -> Unit,
  private val onKey: (String) -> Unit,
) : Window.Callback by original {
  @Volatile var active = true

  override fun dispatchKeyEvent(event: KeyEvent): Boolean {
    if (active) sawKey(event)
    val key = NAV_KEYS[event.keyCode]
    if (!active || !capturing() || key == null || !event.hasNoModifiers() || activity.currentFocus is EditText) {
      return original.dispatchKeyEvent(event)
    }
    if (event.action == KeyEvent.ACTION_DOWN) onKey(key)
    return true
  }

  @TargetApi(24)
  override fun onProvideKeyboardShortcuts(data: MutableList<KeyboardShortcutGroup>?, menu: Menu?, deviceId: Int) =
    original.onProvideKeyboardShortcuts(data, menu, deviceId)

  @TargetApi(26)
  override fun onPointerCaptureChanged(hasCapture: Boolean) = original.onPointerCaptureChanged(hasCapture)
}
