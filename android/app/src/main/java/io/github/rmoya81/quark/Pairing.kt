package io.github.rmoya81.quark

import android.content.Context
import android.os.Build
import org.json.JSONObject

/** Pairs this phone with `quark web` from the link of its QR (docs/remote-api.md, "Pairing a device"). */
object Pairing {
    /** "ptmoyar.tail1234.ts.net" -> "ptmoyar"; an address such as 192.168.1.20 stays whole. */
    fun shortName(host: String): String =
        if (host.all { it.isDigit() || it == '.' } || host.contains(':')) host else host.substringBefore('.')

    /**
     * What the list calls a computer: its own name (from `quark web`) rather than an address
     * like 100.101.2.3. A name another computer already has gets the address beside it.
     */
    fun nameFor(context: Context, host: String, computer: String): String {
        val short = shortName(host)
        val looksLikeAddress = host == "localhost" || (short == host && (host.all { it.isDigit() || it == '.' } || host.contains(':')))
        val name = computer.trim().takeIf { it.isNotEmpty() && looksLikeAddress } ?: return short
        val taken = Servers(context).all().any { it.name == name }
        return if (taken) "$name ($host)" else name
    }

    /**
     * What the list calls a computer reached through a relay: its own name (from `quark web`),
     * so "PTMOYAR (relay)" rather than the relay's server. An older `quark web` that doesn't say
     * its name keeps the relay's.
     */
    fun relayLabel(context: Context, relay: Links.Relay, computer: String): String =
        context.getString(R.string.relay_name, computer.trim().ifEmpty { shortName(relay.host) })

    /** The label versions before 0.16 gave every relay computer: the relay's name, in any language. */
    fun oldRelayLabel(name: String, relay: Links.Relay): Boolean {
        val short = shortName(relay.host)
        return name == "$short (relay)" || name == "$short (relé)"
    }

    /**
     * A computer paired through a relay before 0.16 is called after the relay. Once it says its
     * own name it takes it, unless the user renamed it (any other name is left as it is).
     */
    fun refreshName(context: Context, server: Server) {
        val relay = server.relay ?: return
        if (!oldRelayLabel(server.name, relay)) return
        val app = context.applicationContext
        Thread {
            try {
                val key = Servers(app).key(server) ?: return@Thread
                val me = Http.request("${server.origin}/api/me", bearer = key, timeoutMs = 10_000)
                if (!me.ok) return@Thread
                val name = JSONObject(me.body).optString("name").trim()
                if (name.isEmpty()) return@Thread
                // Still the old label? (The user may have renamed it meanwhile.)
                val now = Servers(app).get(server.id) ?: return@Thread
                if (oldRelayLabel(now.name, relay)) Servers(app).rename(server.id, relayLabel(app, relay, name))
            } catch (_: Exception) {
                // Not reachable now: tried again next time the app opens it.
            }
        }.start()
    }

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
        val computer = runCatching { JSONObject(me.body).optString("name") }.getOrDefault("")
        val label = link.relay?.let { relayLabel(context, it, computer) } ?: nameFor(context, link.host, computer)
        return Servers(context).add(label, origin, cookie, device, key, link.relay)
    }
}
