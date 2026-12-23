// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package ai.amd.gaia.transport

import java.io.File
import java.security.MessageDigest
import java.security.cert.X509Certificate
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import javax.crypto.KeyGenerator
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.tls.HandshakeCertificates
import okhttp3.tls.HeldCertificate
import okio.ByteString
import okio.ByteString.Companion.toByteString
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class PinnedSocketTest {
  @get:Rule
  val folder = TemporaryFolder()

  private val leaf = HeldCertificate.Builder().commonName("GAIA PC").addSubjectAlternativeName("localhost").build()
  private val otherLeaf = HeldCertificate.Builder().commonName("Another PC").addSubjectAlternativeName("localhost").build()
  private val token = "gaiad_device-token"
  private lateinit var server: MockWebServer
  private lateinit var vault: DeviceVault

  @Before
  fun start() {
    server = MockWebServer()
    server.useHttps(HandshakeCertificates.Builder().heldCertificate(leaf).build().sslSocketFactory(), false)
    server.start()
    val key = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()
    vault = DeviceVault(File(folder.root, "vault"), AesGcmCipher { key })
    val origin = server.url("/").toString().trimEnd('/')
    vault.save("pc-1", DeviceSecret(listOf(RouteOrigin("home", origin)), hex(sha256(leaf.certificate)), token))
  }

  @After
  fun stop() {
    server.shutdown()
  }

  private fun voiceUrl(path: String = "/api/voice/session") =
    "wss://${server.hostName}:${server.port}$path"

  @Test
  fun theUpgradeCarriesTheBearerAndNothingElseOfTheDevice() {
    val pc = PcSide { socket ->
      socket.send("{\"type\":\"ready\"}")
      socket.send(byteArrayOf(1, 2, 3, 4).toByteString())
    }
    server.enqueue(MockResponse().withWebSocketUpgrade(pc))
    val phone = Recorder(expectMessages = 2)
    val socket = openPinnedSocket(vault, "pc-1", voiceUrl(), phone)
    assertTrue("nothing arrived from the PC", phone.messages.await(10, TimeUnit.SECONDS))
    assertTrue(phone.opened)
    assertEquals(listOf("{\"type\":\"ready\"}"), phone.texts)
    assertArrayEquals(byteArrayOf(1, 2, 3, 4), phone.binaries.single())

    assertTrue(socket.sendText("{\"type\":\"start\"}"))
    assertTrue(socket.sendBinary(ByteArray(3200)))
    assertTrue("the PC heard nothing", pc.received.await(10, TimeUnit.SECONDS))
    assertEquals("{\"type\":\"start\"}", pc.texts.single())
    assertEquals(3200, pc.binaries.single().size)

    val upgrade = server.takeRequest(5, TimeUnit.SECONDS)!!
    assertEquals("Bearer $token", upgrade.getHeader("Authorization"))
    assertEquals("/api/voice/session", upgrade.path)
    assertNull(upgrade.requestUrl!!.query)
    assertNull(upgrade.getHeader("Origin"))
    assertNull(upgrade.getHeader("Cookie"))
    assertNull("compression was offered", upgrade.getHeader("Sec-WebSocket-Extensions"))

    socket.close()
    val end = phone.awaitEnd()
    assertEquals(1000, end.code)
    assertNull(end.error)
    assertFalse("sent after close", socket.sendText("{}"))
  }

  @Test
  fun anotherCertificateIsRefusedBeforeTheUpgrade() {
    server.enqueue(MockResponse().withWebSocketUpgrade(PcSide {}))
    val phone = Recorder()
    PinnedSocket(sha256(otherLeaf.certificate), phone).open(server.url("/api/voice/session"), okhttp3.Headers.Builder().build())
    val end = phone.awaitEnd()
    assertEquals("pin_mismatch", end.error?.code)
    assertFalse(phone.opened)
    assertEquals(0, server.requestCount)
  }

  @Test
  fun aRefusedHandshakeEndsAsRefusedWithItsStatus() {
    server.enqueue(MockResponse().setResponseCode(403))
    val phone = Recorder()
    openPinnedSocket(vault, "pc-1", voiceUrl(), phone)
    val end = phone.awaitEnd()
    assertEquals("refused", end.error?.code)
    assertEquals(403, end.status)
    assertFalse(phone.opened)
  }

  @Test
  fun thePcsCloseCodeAndReasonReachTheCaller() {
    server.enqueue(MockResponse().withWebSocketUpgrade(PcSide { it.close(1008, "device revoked") }))
    val phone = Recorder()
    openPinnedSocket(vault, "pc-1", voiceUrl(), phone)
    val end = phone.awaitEnd()
    assertEquals(1008, end.code)
    assertEquals("device revoked", end.reason)
    assertNull(end.error)
  }

  @Test
  fun moreThanTheSendBufferEndsTheSocketLoudly() {
    server.enqueue(MockResponse().withWebSocketUpgrade(PcSide {}))
    val phone = Recorder()
    val socket = openPinnedSocket(vault, "pc-1", voiceUrl(), phone)
    assertTrue("never opened", phone.open.await(10, TimeUnit.SECONDS))
    assertFalse(socket.sendBinary(ByteArray((SOCKET_MAX_QUEUED_BYTES + 2).toInt())))
    val end = phone.awaitEnd()
    assertEquals("session_lost", end.error?.code)
    assertFalse(socket.sendText("{}"))
  }

  @Test
  fun aPcThatNegotiatesCompressionAnywayIsRefused() {
    server.enqueue(MockResponse().withWebSocketUpgrade(PcSide {}).setHeader("Sec-WebSocket-Extensions", "permessage-deflate"))
    val phone = Recorder()
    openPinnedSocket(vault, "pc-1", voiceUrl(), phone)
    assertEquals("network", phone.awaitEnd().error?.code)
    assertFalse(phone.opened)
  }

  @Test
  fun aMessageOverTheCapEndsTheSocketAs1009() {
    server.enqueue(MockResponse().withWebSocketUpgrade(PcSide { it.send(ByteArray((SOCKET_MAX_MESSAGE_BYTES + 1).toInt()).toByteString()) }))
    val phone = Recorder()
    openPinnedSocket(vault, "pc-1", voiceUrl(), phone)
    val end = phone.awaitEnd()
    assertEquals(1009, end.code)
    assertEquals("network", end.error?.code)
    assertTrue("the oversized message was delivered", phone.binaries.isEmpty())
  }

  @Test
  fun nothingIsDeliveredAfterTheEndWhenCanceledMidBurst() {
    server.enqueue(MockResponse().withWebSocketUpgrade(PcSide { socket -> repeat(2000) { socket.send("{\"type\":\"level\",\"n\":$it}") } }))
    val phone = Recorder(expectMessages = 1, slow = true)
    val socket = openPinnedSocket(vault, "pc-1", voiceUrl(), phone)
    assertTrue("the burst never started", phone.messages.await(10, TimeUnit.SECONDS))
    socket.cancel()
    assertEquals("aborted", phone.awaitEnd().error?.code)
    Thread.sleep(300)
    assertEquals("end", phone.order.last())
    assertEquals(1, phone.order.count { it == "end" })
    assertTrue("the whole burst arrived before the cancel", phone.texts.size < 2000)
  }

  @Test
  fun onlyThePairedPcsWssAddressWithoutAQueryIsOpened() {
    val base = "${server.hostName}:${server.port}"
    for (url in listOf(
      "ws://$base/api/voice/session",
      "https://$base/api/voice/session",
      "wss://$base/api/voice/session?token=x",
      "wss://user@$base/api/voice/session",
      "wss://${server.hostName}:${server.port + 1}/api/voice/session",
    )) {
      try {
        openPinnedSocket(vault, "pc-1", url, Recorder())
        fail("opened $url")
      } catch (e: TransportException) {
        assertEquals(url, "origin_mismatch", e.code)
      }
    }
    try {
      openPinnedSocket(vault, "pc-2", voiceUrl(), Recorder())
      fail("opened a socket to a PC this phone never paired")
    } catch (e: TransportException) {
      assertEquals("not_paired", e.code)
    }
    assertEquals(0, server.requestCount)
  }

  private class PcSide(private val onOpen: (WebSocket) -> Unit) : WebSocketListener() {
    val received = CountDownLatch(2)
    val texts = CopyOnWriteArrayList<String>()
    val binaries = CopyOnWriteArrayList<ByteArray>()

    override fun onOpen(webSocket: WebSocket, response: Response) = onOpen(webSocket)

    override fun onMessage(webSocket: WebSocket, text: String) {
      texts.add(text)
      received.countDown()
    }

    override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
      binaries.add(bytes.toByteArray())
      received.countDown()
    }

    override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
      webSocket.close(code, null)
    }
  }

  private class Recorder(expectMessages: Int = 0, private val slow: Boolean = false) : PinnedSocketListener {
    val open = CountDownLatch(1)
    val messages = CountDownLatch(expectMessages)
    private val ended = CountDownLatch(1)
    private val ends = CopyOnWriteArrayList<SocketEnd>()
    val texts = CopyOnWriteArrayList<String>()
    val binaries = CopyOnWriteArrayList<ByteArray>()
    val order = CopyOnWriteArrayList<String>()
    val opened get() = open.count == 0L

    override fun onOpen() {
      order.add("open")
      open.countDown()
    }

    override fun onText(text: String) {
      order.add("text")
      texts.add(text)
      messages.countDown()
      if (slow) Thread.sleep(1)
    }

    override fun onBinary(bytes: ByteArray) {
      order.add("binary")
      binaries.add(bytes)
      messages.countDown()
    }

    override fun onEnd(end: SocketEnd) {
      order.add("end")
      ends.add(end)
      ended.countDown()
    }

    fun awaitEnd(): SocketEnd {
      assertTrue("the socket never ended", ended.await(10, TimeUnit.SECONDS))
      // onEnd comes once; give a late second call a moment to show up.
      Thread.sleep(200)
      assertEquals(1, ends.size)
      return ends[0]
    }
  }

  private fun sha256(certificate: X509Certificate): ByteArray =
    MessageDigest.getInstance("SHA-256").digest(certificate.encoded)

  private fun hex(bytes: ByteArray) = bytes.joinToString("") { "%02x".format(it) }
}
