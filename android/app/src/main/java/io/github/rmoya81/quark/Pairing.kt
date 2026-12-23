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
        // Through a relay, everything goes to this phone's tunnel for that computer.
        val tunnel = link.relay?.let { relay ->
            val known = Servers(context).all().firstOrNull { it.relay?.room == relay.room }?.origin
            try {
                Relays.forPairing(relay, known?.let { java.net.URI(it).port })
            } catch (e: Exception) {
                throw Failure(context.getString(R.string.pair_unreachable_relay, link.host, e.message ?: e.javaClass.simpleName))
            }
        }
        val origin = tunnel?.let { "http://127.0.0.1:${it.port}" } ?: link.origin
        val answer = try {
            Http.request("$origin/api/pair", "POST", body)
        } catch (e: Exception) {
            val why = tunnel?.lastError ?: e.message ?: e.javaClass.simpleName
            throw Failure(
                if (tunnel != null) context.getString(R.string.pair_unreachable_relay, link.host, why)
                else context.getString(R.string.pair_unreachable, link.host, why),
            )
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
        val me = Http.request("$origin/api/me", bearer = key)
        if (!me.ok) throw Failure(context.getString(R.string.pair_failed, me.code, me.body.take(200)))
        val label = if (link.relay != null) context.getString(R.string.relay_name, shortName(link.host)) else shortName(link.host)
        return Servers(context).add(label, origin, cookie, device, key, link.relay)
    }
}
