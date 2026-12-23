package io.github.rmoya81.quark

import android.content.Context
import android.os.Build
import org.json.JSONObject

/** Pairs this phone with `quark web` from the link of its QR (docs/remote-api.md, "Pairing a device"). */
object Pairing {
    /** "ptmoyar.tail1234.ts.net" -> "ptmoyar"; an address such as 192.168.1.20 stays whole. */
    fun shortName(host: String): String =
        if (host.all { it.isDigit() || it == '.' } || host.contains(':')) host else host.substringBefore('.')

    class Failure(message: String) : Exception(message)

    /** Uses the one-time code for a device key of this phone's own, and remembers the computer. */
    fun pair(context: Context, link: Links.Pairing): Server {
        val name = context.getString(R.string.device_name, Build.MODEL ?: "Android")
        val body = JSONObject().put("code", link.code).put("name", name).put("key", true).toString()
        val answer = try {
            Http.request("${link.origin}/api/pair", "POST", body)
        } catch (e: Exception) {
            throw Failure(context.getString(R.string.pair_unreachable, link.host, e.message ?: e.javaClass.simpleName))
        }
        when (answer.code) {
            200 -> Unit
            403 -> throw Failure(context.getString(R.string.pair_code_used))
            else -> throw Failure(context.getString(R.string.pair_failed, answer.code, answer.body.take(200)))
        }
        val json = try {
            JSONObject(answer.body)
        } catch (_: Exception) {
            throw Failure(context.getString(R.string.pair_not_quark))
        }
        val key = json.optString("key").takeIf { it.startsWith("qd_") }
            ?: throw Failure(context.getString(R.string.pair_not_quark))
        val device = json.optJSONObject("device")?.optString("id") ?: ""
        val cookie = answer.header("Set-Cookie").firstNotNullOfOrNull { Links.cookieName(it) } ?: "quark_web_token"
        // The key works: ask who we are now.
        val me = Http.request("${link.origin}/api/me", bearer = key)
        if (!me.ok) throw Failure(context.getString(R.string.pair_failed, me.code, me.body.take(200)))
        return Servers(context).add(shortName(link.host), link.origin, cookie, device, key)
    }
}
