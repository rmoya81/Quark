package io.github.rmoya81.quark

import android.content.Context
import android.os.Build
import android.util.Log
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString
import java.io.IOException
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.URI
import java.nio.ByteBuffer
import java.security.MessageDigest
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLEngine
import javax.net.ssl.SSLEngineResult
import javax.net.ssl.SSLException
import javax.net.ssl.X509TrustManager

/**
 * The phone's end of a relay (docs/relay.md; the computer's end is quark/relay.py). It listens
 * on 127.0.0.1:[port], the origin the WebView and the app's own requests use for that computer,
 * and carries each connection over a WebSocket of its own to the relay and, inside it, TLS 1.3
 * to the computer. The computer's certificate is its own, signed by nobody: what vouches for it
 * is the pin from the pairing QR (SHA-256 of its public key), checked during the handshake, so
 * a relay that puts its own certificate in the middle gets the connection cut before any byte
 * of a request. The relay only ever sees TLS records.
 *
 * TLS is the platform's (Conscrypt/BoringSSL) through SSLEngine; TLS 1.3 needs Android 10.
 */
class RelayTunnel(val relay: Links.Relay, val port: Int) {
    private var listener: ServerSocket? = null

    @Volatile var lastError: String? = null
        private set

    /** Starts listening (throws if the port is taken). */
    fun start() {
        val socket = ServerSocket(port, 50, InetAddress.getByName("127.0.0.1"))
        listener = socket
        Thread({
            while (!socket.isClosed) {
                val local = try {
                    socket.accept()
                } catch (_: IOException) {
                    break
                }
                Thread({ carry(local) }, "quark-relay-conn").apply { isDaemon = true }.start()
            }
        }, "quark-relay-$port").apply { isDaemon = true }.start()
    }

    fun stop() {
        try {
            listener?.close()
        } catch (_: IOException) {
        }
    }

    val running: Boolean get() = listener?.isClosed == false

    /** One connection of the WebView (or of Http.request), from start to end. */
    private fun carry(local: Socket) {
        local.tcpNoDelay = true
        val pipe = WsPipe.open(endpoint("connect", relay.room))
        try {
            val engine = context().createSSLEngine().apply {
                useClientMode = true
                enabledProtocols = arrayOf("TLSv1.3")
            }
            val session = TlsOverPipe(engine, pipe)
            session.handshake(HANDSHAKE_MS)
            // From here on, only what this computer can read goes out.
            val toRelay = Thread({
                val buffer = ByteArray(CHUNK)
                try {
                    val input = local.getInputStream()
                    while (true) {
                        val n = input.read(buffer)
                        if (n < 0) break
                        session.write(buffer, 0, n)
                    }
                } catch (_: IOException) {
                } finally {
                    session.close()
                    pipe.close()
                }
            }, "quark-relay-up").apply { isDaemon = true }
            toRelay.start()
            val output = local.getOutputStream()
            while (true) {
                val data = session.read() ?: break
                output.write(data)
                output.flush()
            }
        } catch (e: Exception) {
            lastError = e.message ?: e.javaClass.simpleName
            if (e is PinMismatch) Log.w(TAG, "Refused: ${e.message}")
        } finally {
            pipe.close()
            try {
                local.close()
            } catch (_: IOException) {
            }
        }
    }

    private fun endpoint(vararg parts: String) = (listOf(relay.url.trimEnd('/'), "v1") + parts).joinToString("/")

    private fun context(): SSLContext {
        if (Build.VERSION.SDK_INT < 29) throw IOException("The relay needs Android 10 or newer (TLS 1.3)")
        return SSLContext.getInstance("TLSv1.3").apply { init(null, arrayOf(PinnedTrust(relay.pin)), null) }
    }

    class PinMismatch(message: String) : CertificateException(message)

    /** Trusts exactly one public key: the computer's, from the QR. */
    private class PinnedTrust(private val pin: String) : X509TrustManager {
        override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) {
            val key = chain?.firstOrNull()?.publicKey?.encoded ?: throw PinMismatch("no certificate")
            val given = Links.spkiPin(key).toByteArray()
            if (!MessageDigest.isEqual(given, pin.toByteArray())) {
                throw PinMismatch("the computer at the other end isn't the one paired: the relay may be hostile")
            }
        }

        override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) =
            throw CertificateException("not a server")

        override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
    }

    companion object {
        private const val TAG = "QuarkRelay"
        const val CHUNK = 64 * 1024
        const val HANDSHAKE_MS = 15_000L
    }
}

/**
 * A WebSocket to the relay as a queue of binary messages: what arrives is taken with [take]
 * (null once it's closed), what goes is [send]. OkHttp does the WebSocket.
 */
class WsPipe private constructor() : WebSocketListener() {
    private val incoming = LinkedBlockingQueue<ByteArray>()
    private lateinit var socket: WebSocket

    @Volatile private var closed = false

    @Volatile var failure: String? = null
        private set

    override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
        incoming.put(bytes.toByteArray())
    }

    override fun onMessage(webSocket: WebSocket, text: String) = end()

    override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
        if (code != 1000) failure = "$code $reason"
        webSocket.close(1000, null)
        end()
    }

    override fun onClosed(webSocket: WebSocket, code: Int, reason: String) = end()

    override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
        failure = t.message ?: t.javaClass.simpleName
        end()
    }

    private fun end() {
        if (!closed) {
            closed = true
            incoming.put(EOF)
        }
    }

    /** The next message, waiting at most [timeoutMs] (0: as long as it takes); null when closed. */
    fun take(timeoutMs: Long = 0): ByteArray? {
        val message = if (timeoutMs > 0) {
            incoming.poll(timeoutMs, TimeUnit.MILLISECONDS) ?: throw IOException("The relay didn't answer in time")
        } else {
            incoming.take()
        }
        if (message === EOF) {
            incoming.put(EOF) // whoever asks again also sees the end
            return null
        }
        return message
    }

    fun send(data: ByteArray, offset: Int, length: Int) {
        if (closed || !socket.send(data.toByteString(offset, length))) throw IOException(failure ?: "The relay closed the connection")
    }

    fun close() {
        if (::socket.isInitialized) socket.close(1000, null)
        end()
    }

    companion object {
        private val EOF = ByteArray(0)

        private val client: OkHttpClient by lazy {
            OkHttpClient.Builder()
                .pingInterval(20, TimeUnit.SECONDS)
                .connectTimeout(15, TimeUnit.SECONDS)
                .readTimeout(0, TimeUnit.SECONDS)
                .build()
        }

        fun open(url: String): WsPipe {
            val pipe = WsPipe()
            val request = Request.Builder().url(url).header("User-Agent", "quark-android").build()
            pipe.socket = client.newWebSocket(request, pipe)
            return pipe
        }
    }
}

/**
 * TLS over a [WsPipe] with an SSLEngine, in blocking style: one thread reads ([read]), another
 * writes ([write]); SSLEngine allows wrap and unwrap at the same time.
 */
class TlsOverPipe(private val engine: SSLEngine, private val pipe: WsPipe) {
    private val session = engine.session
    private var netIn: ByteBuffer = ByteBuffer.allocate(session.packetBufferSize).apply { flip() }
    private var appIn: ByteBuffer = ByteBuffer.allocate(session.applicationBufferSize)
    private val netOut: ByteBuffer = ByteBuffer.allocate(session.packetBufferSize)
    private val wrapLock = Any()

    @Volatile private var handshakeDone = false

    fun handshake(timeoutMs: Long) {
        val until = System.currentTimeMillis() + timeoutMs
        engine.beginHandshake()
        while (true) {
            when (engine.handshakeStatus) {
                SSLEngineResult.HandshakeStatus.NEED_WRAP -> wrap(ByteBuffer.allocate(0))
                SSLEngineResult.HandshakeStatus.NEED_UNWRAP, SSLEngineResult.HandshakeStatus.NEED_UNWRAP_AGAIN -> {
                    val left = until - System.currentTimeMillis()
                    if (left <= 0) throw IOException("TLS handshake through the relay took too long")
                    if (!unwrapSome(left)) throw IOException(pipe.failure ?: "The relay closed the connection during the handshake")
                }
                SSLEngineResult.HandshakeStatus.NEED_TASK -> runTasks()
                else -> {
                    handshakeDone = true
                    return
                }
            }
        }
    }

    /** Plain bytes from the computer, or null at the end. */
    fun read(): ByteArray? {
        while (true) {
            if (appIn.position() > 0) {
                appIn.flip()
                val out = ByteArray(appIn.remaining())
                appIn.get(out)
                appIn.clear()
                return out
            }
            if (engine.isInboundDone) return null
            if (!unwrapSome(0)) return null
        }
    }

    fun write(data: ByteArray, offset: Int, length: Int) {
        wrap(ByteBuffer.wrap(data, offset, length))
    }

    fun close() {
        try {
            engine.closeOutbound()
            wrap(ByteBuffer.allocate(0))
        } catch (_: Exception) {
        }
    }

    private fun wrap(source: ByteBuffer) {
        synchronized(wrapLock) {
            do {
                netOut.clear()
                val result = engine.wrap(source, netOut)
                if (result.status == SSLEngineResult.Status.BUFFER_OVERFLOW) throw SSLException("TLS record larger than expected")
                if (result.handshakeStatus == SSLEngineResult.HandshakeStatus.NEED_TASK) runTasks()
                netOut.flip()
                if (netOut.hasRemaining()) {
                    val bytes = ByteArray(netOut.remaining())
                    netOut.get(bytes)
                    pipe.send(bytes, 0, bytes.size)
                }
                if (result.status == SSLEngineResult.Status.CLOSED) return
            } while (source.hasRemaining())
        }
    }

    /** Unwraps what has come in, waiting for a message from the relay when there's nothing to unwrap. False at the end. */
    private fun unwrapSome(timeoutMs: Long): Boolean {
        while (true) {
            if (netIn.hasRemaining()) {
                val result = engine.unwrap(netIn, appIn)
                when (result.status) {
                    SSLEngineResult.Status.OK -> {
                        if (result.handshakeStatus == SSLEngineResult.HandshakeStatus.NEED_TASK) runTasks()
                        // After the handshake (a key update) the engine may need to answer; during
                        // it, handshake() does the wrapping.
                        if (handshakeDone && engine.handshakeStatus == SSLEngineResult.HandshakeStatus.NEED_WRAP) wrap(ByteBuffer.allocate(0))
                        return true
                    }
                    SSLEngineResult.Status.BUFFER_OVERFLOW -> {
                        appIn = grow(appIn, session.applicationBufferSize)
                        continue
                    }
                    SSLEngineResult.Status.CLOSED -> return false
                    SSLEngineResult.Status.BUFFER_UNDERFLOW -> Unit // a partial record: read more
                    null -> return false
                }
            }
            val message = pipe.take(timeoutMs) ?: return false
            // Keep the unread part of the last message and add the new one after it.
            val merged = ByteBuffer.allocate(netIn.remaining() + message.size)
            merged.put(netIn).put(message).flip()
            netIn = merged
        }
    }

    private fun grow(buffer: ByteBuffer, extra: Int): ByteBuffer {
        val bigger = ByteBuffer.allocate(buffer.capacity() + extra)
        buffer.flip()
        bigger.put(buffer)
        return bigger
    }

    private fun runTasks() {
        while (true) {
            val task = engine.delegatedTask ?: return
            task.run()
        }
    }
}

/**
 * The tunnels of the paired computers that go through a relay, one per computer, each on the
 * port of its origin (http://127.0.0.1:PORT), kept for as long as the app's process lives:
 * notices, the widget and the Deny button of a notice use them too, with no screen open.
 */
object Relays {
    private val tunnels = mutableMapOf<String, RelayTunnel>() // by room

    /** Starts the tunnel of every paired computer that needs one (QuarkApp, at start). */
    @Synchronized
    fun ensure(context: Context) {
        for (server in Servers(context).all()) {
            val relay = server.relay ?: continue
            val port = try {
                URI(server.origin).port
            } catch (_: Exception) {
                continue
            }
            try {
                running(relay, port)
            } catch (e: IOException) {
                Log.w("QuarkRelay", "Can't open the tunnel for ${server.name} on port $port: ${e.message}")
            }
        }
    }

    /** The tunnel for [relay], started on [port] if it isn't running yet. */
    @Synchronized
    fun running(relay: Links.Relay, port: Int): RelayTunnel {
        tunnels[relay.room]?.takeIf { it.running && it.port == port && it.relay == relay }?.let { return it }
        tunnels.remove(relay.room)?.stop()
        val tunnel = RelayTunnel(relay, port)
        tunnel.start()
        tunnels[relay.room] = tunnel
        return tunnel
    }

    /**
     * A tunnel for pairing: the one already running for this room (pairing again), or a new one
     * on a port that stays the same for this computer (the page's cookies and storage hang on it).
     */
    @Synchronized
    fun forPairing(relay: Links.Relay, known: Int?): RelayTunnel {
        tunnels[relay.room]?.takeIf { it.running && it.relay == relay }?.let { return it }
        val start = known ?: (20000 + Math.floorMod(relay.room.hashCode(), 20000))
        var last: IOException? = null
        for (i in 0 until 50) {
            try {
                return running(relay, if (known != null && i == 0) known else 20000 + Math.floorMod(start - 20000 + i, 20000))
            } catch (e: IOException) {
                last = e
            }
        }
        throw last ?: IOException("No free local port")
    }

    @Synchronized
    fun stop(relay: Links.Relay) {
        tunnels.remove(relay.room)?.stop()
    }
}
