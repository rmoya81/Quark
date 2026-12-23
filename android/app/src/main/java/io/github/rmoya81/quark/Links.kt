package io.github.rmoya81.quark

import java.net.URI
import java.net.URLDecoder

/**
 * What the app reads from text that comes from outside: the pairing link of a QR code, the
 * cookie `quark web` sets, the update manifest. Plain Kotlin (no Android classes), so the unit
 * tests run on the JVM.
 */
object Links {

    /** A pairing link: the address of `quark web` and the one-time code. */
    data class Pairing(val origin: String, val code: String) {
        val secure: Boolean get() = origin.startsWith("https://")
        val host: String get() = URI(origin).host ?: origin
    }

    /**
     * `https://pc.tailnet.ts.net:8444/?pair=CODE` (the QR of "Open on your phone", or
     * `quark web --pair`) to its origin and code. Also takes the link with spaces or line breaks
     * around it, as it comes when copied from a chat. Null when it isn't one.
     */
    fun parsePairing(text: String): Pairing? {
        val trimmed = text.trim()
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
