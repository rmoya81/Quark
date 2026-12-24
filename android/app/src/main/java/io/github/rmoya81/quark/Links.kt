package io.github.rmoya81.quark

import java.net.URI
import java.net.URLDecoder

/**
 * What the app reads from text that comes from outside: the pairing link of a QR code, the
 * cookie `quark web` sets, the update manifest. Plain Kotlin (no Android classes), so the unit
 * tests run on the JVM.
 */
object Links {

    /**
     * A pairing link: the address of `quark web` and the one-time code. Through a relay
     * (docs/relay.md) [relay] says where, and [origin] is the relay's address until the
     * phone's tunnel gives the local one.
     */
    data class Pairing(val origin: String, val code: String, val relay: Relay? = null) {
        /** HTTPS, or the relay's tunnel: TLS 1.3 to the computer, checked by its pin. */
        val secure: Boolean get() = relay != null || origin.startsWith("https://")
        val host: String get() = URI(origin).host ?: origin
    }

    /**
     * A computer reached through a relay: the relay's address (ws:// or wss://), the room the
     * computer waits in, and the SHA-256 of the computer's public key, which the tunnel checks
     * before it sends anything (RelayTunnel.kt; quark/relay.py on the computer).
     */
    data class Relay(val url: String, val room: String, val pin: String) {
        val host: String get() = URI(url).host ?: url

        fun toJson(): org.json.JSONObject = org.json.JSONObject().put("url", url).put("room", room).put("pin", pin)

        companion object {
            fun fromJson(o: org.json.JSONObject?): Relay? {
                if (o == null) return null
                val url = o.optString("url")
                val room = o.optString("room")
                val pin = o.optString("pin")
                return if (relayUrl(url) != null && KEY.matches(room) && KEY.matches(pin)) Relay(url, room, pin) else null
            }
        }
    }

    const val RELAY_PREFIX = "quark://relay?"
    private val KEY = Regex("[A-Za-z0-9_-]{43}")

    /** `ws://` or `wss://` with a host and maybe a path; never a user, query or fragment. */
    fun relayUrl(text: String): String? {
        val uri = try {
            URI(text.trim())
        } catch (_: Exception) {
            return null
        }
        val scheme = uri.scheme?.lowercase() ?: return null
        if (scheme != "ws" && scheme != "wss") return null
        val host = uri.host ?: return null
        if (uri.rawUserInfo != null || uri.rawQuery != null || uri.rawFragment != null) return null
        val port = if (uri.port == -1) "" else ":${uri.port}"
        return "$scheme://${host.lowercase()}$port${(uri.rawPath ?: "").trimEnd('/')}"
    }

    /** The pin of a public key as the tunnel compares it: SHA-256 of its SubjectPublicKeyInfo, base64url. */
    fun spkiPin(spki: ByteArray): String = java.util.Base64.getUrlEncoder().withoutPadding()
        .encodeToString(java.security.MessageDigest.getInstance("SHA-256").digest(spki))

    /**
     * `https://pc.tailnet.ts.net:8444/?pair=CODE` (the QR of "Open on your phone", or
     * `quark web --pair`) to its origin and code. Also takes the link with spaces or line breaks
     * around it, as it comes when copied from a chat. Null when it isn't one.
     */
    fun parsePairing(text: String): Pairing? {
        val trimmed = text.trim()
        if (trimmed.startsWith(RELAY_PREFIX)) return parseRelay(trimmed)
        val uri = try {
            URI(trimmed)
        } catch (_: Exception) {
            return null
        }
        val scheme = uri.scheme?.lowercase() ?: return null
        if (scheme != "https" && scheme != "http") return null
        val host = uri.host ?: return null
        if (uri.rawUserInfo != null) return null // https://evil@host/: never what a QR of Quark says
        val code = query(uri.rawQuery)["pair"]?.takeIf { CODE.matches(it) } ?: return null
        val port = if (uri.port == -1) "" else ":${uri.port}"
        return Pairing("$scheme://${host.lowercase()}$port", code)
    }

    private val CODE = Regex("[A-Za-z0-9_-]{8,128}")

    /** `quark://relay?url=wss%3A…&room=…&pin=…&pair=…` (`quark web --pair` with a relay). */
    private fun parseRelay(text: String): Pairing? {
        val params = query(text.substring(RELAY_PREFIX.length))
        val url = relayUrl(params["url"] ?: return null) ?: return null
        val room = params["room"]?.takeIf { KEY.matches(it) } ?: return null
        val pin = params["pin"]?.takeIf { KEY.matches(it) } ?: return null
        val code = params["pair"]?.takeIf { CODE.matches(it) } ?: return null
        return Pairing(url, code, Relay(url, room, pin))
    }

    fun query(raw: String?): Map<String, String> {
        if (raw.isNullOrEmpty()) return emptyMap()
        return raw.split("&").mapNotNull { part ->
            val (k, v) = part.split("=", limit = 2).let { it[0] to it.getOrElse(1) { "" } }
            try {
                URLDecoder.decode(k, "UTF-8") to URLDecoder.decode(v, "UTF-8")
            } catch (_: Exception) {
                null
            }
        }.toMap()
    }

    /**
     * The name of the cookie in a `Set-Cookie` header of `quark web` (`quark_web_token_8765=...`):
     * it carries the port `quark web` saw, which the app can't guess behind `tailscale serve`.
     */
    fun cookieName(setCookie: String?): String? {
        val pair = setCookie?.substringBefore(';') ?: return null
        if (!pair.contains('=')) return null
        val name = pair.substringBefore('=').trim()
        return name.takeIf { it.startsWith("quark_web_token") && it.all { c -> c.isLetterOrDigit() || c == '_' } }
    }

    /**
     * Whether `origin` is reached through Tailscale: a MagicDNS name (….ts.net) or an address
     * of its range, 100.64.0.0/10. Then "turn on Tailscale" is the likely fix.
     */
    fun isTailscale(origin: String): Boolean {
        val host = runCatching { java.net.URI(origin).host }.getOrNull()?.lowercase() ?: return false
        if (host.endsWith(".ts.net")) return true
        val parts = host.split(".").mapNotNull { it.toIntOrNull() }
        return parts.size == 4 && host.count { it == '.' } == 3 && parts[0] == 100 && parts[1] in 64..127
    }

    /** Whether `url` is on `origin` (same scheme, host and port). */
    fun sameOrigin(url: String, origin: String): Boolean {
        return try {
            val a = URI(url)
            val b = URI(origin)
            fun port(u: URI) = if (u.port != -1) u.port else if (u.scheme.equals("https", true)) 443 else 80
            a.scheme.equals(b.scheme, true) && a.host.equals(b.host, true) && port(a) == port(b)
        } catch (_: Exception) {
            false
        }
    }

    /**
     * A link a notice carries (`/?n=...` or a full URL of the same server) to the URL to open
     * in the app; anything pointing elsewhere opens the server's start page instead.
     */
    fun noticeTarget(url: String?, origin: String): String {
        if (url.isNullOrBlank()) return "$origin/"
        if (url.startsWith("/") && !url.startsWith("//")) return origin + url
        return if (sameOrigin(url, origin)) url else "$origin/"
    }

    /** 0.11.2 -> 1102, the version code the app's build gives that version (app/build.gradle.kts). */
    fun versionCode(version: String): Int {
        val parts = version.split(".").map { part -> part.takeWhile { it.isDigit() }.ifEmpty { "0" }.toInt() }
        val (major, minor, patch) = (parts + listOf(0, 0, 0)).take(3)
        return major * 10000 + minor * 100 + patch
    }
}
