package io.github.rmoya81.quark

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import org.json.JSONObject
import org.unifiedpush.android.connector.FailedReason
import org.unifiedpush.android.connector.PushService
import org.unifiedpush.android.connector.UnifiedPush
import org.unifiedpush.android.connector.data.PushEndpoint
import org.unifiedpush.android.connector.data.PushMessage

/**
 * Notices, with nothing else to install. Each paired computer is one UnifiedPush "instance".
 * The distributor is, by default, the one built into the app: it registers with the phone's
 * Google Play services the way a browser does for Web Push (the computer's VAPID key as the
 * sender; no Firebase project or key of ours), so the endpoint is fcm.googleapis.com. On a phone
 * without Google services, or if you choose it in the settings, a distributor app such as ntfy
 * does it instead. Either way the app hands the endpoint to `quark web` as a Web Push
 * subscription (`POST /api/push/subscribe`), and `quark web` sends its notices there encrypted
 * for this phone only (RFC 8291: Google or ntfy see only an opaque blob) and signed with the
 * computer's VAPID key. The connector library decrypts them here.
 */
object Push {
    private const val TAG = "QuarkPush"

    enum class State { OFF, NO_DISTRIBUTOR, SERVER_CANT, WAITING, ON, FAILED }

    fun state(context: Context, server: Server): State =
        prefs(context).getString("state.${server.id}", null)?.let { runCatching { State.valueOf(it) }.getOrNull() } ?: State.OFF

    fun detail(context: Context, server: Server): String? = prefs(context).getString("detail.${server.id}", null)

    private fun setState(context: Context, server: Server, state: State, detail: String? = null) {
        prefs(context).edit().putString("state.${server.id}", state.name).putString("detail.${server.id}", detail).apply()
    }

    private fun prefs(context: Context) = context.getSharedPreferences("push", Context.MODE_PRIVATE)

    /** Whether the distributor built into the app can work here (it needs Google Play services). */
    fun builtInAvailable(context: Context): Boolean = context.packageName in UnifiedPush.getDistributors(context)

    /** Whether notices go through the built-in distributor (Google's push service). */
    fun usingBuiltIn(context: Context): Boolean = UnifiedPush.getSavedDistributor(context) == context.packageName

    /** Distributor apps installed on the phone (ntfy and the like), not the built-in one. */
    fun otherDistributors(context: Context): List<String> = UnifiedPush.getDistributors(context).filter { it != context.packageName }

    /**
     * Picks the distributor without asking: the one already in use while it's still there
     * (the built-in one unless you chose another app in the settings), else the built-in one,
     * else a distributor app if there is one. False when there is none at all.
     */
    fun pickDistributor(context: Context): Boolean {
        val available = UnifiedPush.getDistributors(context)
        val saved = UnifiedPush.getSavedDistributor(context)
        if (saved != null && saved in available) return true
        val chosen = when {
            context.packageName in available -> context.packageName
            available.size == 1 -> available[0]
            available.isNotEmpty() -> available.firstOrNull { it == NTFY } ?: available[0]
            else -> return false
        }
        UnifiedPush.saveDistributor(context, chosen)
        return true
    }

    /** Switches every paired computer's notices to `distributor` (from the settings). */
    fun useDistributor(context: Context, distributor: String) {
        val app = context.applicationContext
        val servers = Servers(app).all()
        // Unregistered from the old distributor first; the computers get the new endpoints.
        servers.forEach { server -> runCatching { UnifiedPush.unregister(app, server.id) } }
        UnifiedPush.saveDistributor(app, distributor)
        servers.forEach { server -> ensure(app, server, force = true) }
    }

    const val NTFY = "io.heckel.ntfy"

    /** Turns notices on for `server` if they aren't yet (called each time the app opens it). */
    fun ensure(context: Context, server: Server, force: Boolean = false) {
        val app = context.applicationContext
        val state = state(app, server)
        if (!force && (state == State.ON || state == State.WAITING)) return
        Thread {
            try {
                val key = Servers(app).key(server) ?: return@Thread
                val answer = Http.request("${server.origin}/api/push", bearer = key)
                val info = JSONObject(answer.body.ifBlank { "{}" })
                val vapid = info.optString("key").takeIf { answer.ok && info.optBoolean("available") && it.isNotBlank() }
                if (vapid == null) {
                    setState(app, server, State.SERVER_CANT, info.optString("hint").ifBlank { null })
                    return@Thread
                }
                if (!pickDistributor(app)) {
                    setState(app, server, State.NO_DISTRIBUTOR)
                    return@Thread
                }
                setState(app, server, State.WAITING)
                UnifiedPush.register(app, server.id, server.name, vapid)
            } catch (e: Exception) {
                Log.w(TAG, "Couldn't turn notices on for ${server.origin}", e)
                setState(app, server, State.FAILED, e.message)
            }
        }.start()
    }

    /** Stops notices from `server` (when the phone forgets it). */
    fun forget(context: Context, server: Server, endpoint: String? = prefs(context).getString("endpoint.${server.id}", null)) {
        val app = context.applicationContext
        val key = Servers(app).key(server)
        Thread {
            if (endpoint != null && key != null) {
                runCatching {
                    Http.request("${server.origin}/api/push/unsubscribe", "POST", JSONObject().put("endpoint", endpoint).toString(), key)
                }
            }
            runCatching { UnifiedPush.unregister(app, server.id) }
        }.start()
        prefs(app).edit().remove("state.${server.id}").remove("detail.${server.id}").remove("endpoint.${server.id}").apply()
    }

    internal fun subscribe(context: Context, instance: String, endpoint: PushEndpoint) {
        val server = Servers(context).get(instance) ?: return
        val keys = endpoint.pubKeySet
        if (keys == null) {
            setState(context, server, State.FAILED, "The distributor gave no Web Push keys.")
            return
        }
        val key = Servers(context).key(server) ?: return
        // A new endpoint (another distributor, or one renewed): the computer forgets the old one.
        val old = prefs(context).getString("endpoint.${server.id}", null)
        if (old != null && old != endpoint.url) {
            runCatching {
                Http.request("${server.origin}/api/push/unsubscribe", "POST", JSONObject().put("endpoint", old).toString(), key)
            }
        }
        val sub = JSONObject()
            .put("endpoint", endpoint.url)
            .put("keys", JSONObject().put("p256dh", keys.pubKey).put("auth", keys.auth))
        try {
            val answer = Http.request("${server.origin}/api/push/subscribe", "POST", JSONObject().put("subscription", sub).toString(), key)
            if (answer.ok) {
                prefs(context).edit().putString("endpoint.${server.id}", endpoint.url).apply()
                prefs(context).edit().remove("tries.${server.id}").apply()
                setState(context, server, State.ON)
            } else {
                setState(context, server, State.FAILED, "HTTP ${answer.code}: ${answer.body.take(200)}")
            }
        } catch (e: Exception) {
            // The computer is off or out of reach: tried again next time the app opens it.
            setState(context, server, State.FAILED, e.message)
        }
    }

    internal fun failed(context: Context, instance: String, reason: String) {
        val server = Servers(context).get(instance) ?: return
        setState(context, server, State.FAILED, reason)
        // Google Play services can refuse for a while (just after the phone starts or a Play
        // services update): tried again a few times, later each time. Also on each open.
        val tries = prefs(context).getInt("tries.${server.id}", 0)
        if (reason != "UNREGISTERED" && tries < RETRIES) {
            prefs(context).edit().putInt("tries.${server.id}", tries + 1).apply()
            val app = context.applicationContext
            Thread {
                Thread.sleep(RETRY_MS shl tries)
                if (state(app, server) == State.FAILED) ensure(app, server, force = true)
            }.start()
        }
    }

    private const val RETRIES = 5
    private const val RETRY_MS = 15_000L

    // -- notices

    private const val CHANNEL_ASK = "approvals"
    private const val CHANNEL_DONE = "tasks"

    fun channels(context: Context) {
        val manager = context.getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL_ASK, context.getString(R.string.channel_approvals), NotificationManager.IMPORTANCE_HIGH),
        )
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL_DONE, context.getString(R.string.channel_tasks), NotificationManager.IMPORTANCE_DEFAULT),
        )
    }

    /** A notice of `quark web`: {title, body, url, tag, urgent}. Tapping it opens that conversation. */
    internal fun show(context: Context, instance: String, payload: ByteArray) {
        val server = Servers(context).get(instance) ?: return
        val notice = try {
            JSONObject(String(payload, Charsets.UTF_8))
        } catch (_: Exception) {
            return
        }
        val urgent = notice.optBoolean("urgent")
        val tag = notice.optString("tag").ifBlank { "quark" }
        val open = Intent(context, MainActivity::class.java)
            .setAction(Intent.ACTION_VIEW)
            .putExtra(MainActivity.EXTRA_SERVER, server.id)
            .putExtra(MainActivity.EXTRA_URL, Links.noticeTarget(notice.optString("url"), server.origin))
            .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        val id = (server.id + tag).hashCode()
        val tap = PendingIntent.getActivity(context, id, open, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        // The kind of notice, written in the phone's language; title and body are the computer's
        // English, for kinds this app doesn't know.
        val words = when (notice.optString("kind")) {
            "approval" -> R.string.notice_approval_title to R.string.notice_approval_text
            "done" -> R.string.notice_done_title to R.string.notice_done_text
            "error" -> R.string.notice_error_title to R.string.notice_error_text
            else -> null
        }
        val where = toolsForPeople(context, notice.optString("where"))
        val title = words?.let { context.getString(it.first) } ?: notice.optString("title").ifBlank { "Quark" }
        val body = words?.let { context.getString(it.second) + if (where.isNotBlank()) " ($where)" else "" }
            ?: toolsForPeople(context, notice.optString("body"))
        val many = Servers(context).all().size > 1
        val builder = NotificationCompat.Builder(context, if (urgent) CHANNEL_ASK else CHANNEL_DONE)
            .setSmallIcon(R.drawable.ic_notice)
            .setColor(context.getColor(R.color.brand))
            .setContentTitle(title)
            .setContentText(body)
            .setSubText(if (many) server.name else null)
            .setContentIntent(tap)
            .setAutoCancel(true)
            .setCategory(if (urgent) NotificationCompat.CATEGORY_REMINDER else NotificationCompat.CATEGORY_STATUS)
            .setPriority(if (urgent) NotificationCompat.PRIORITY_HIGH else NotificationCompat.PRIORITY_DEFAULT)
        val core = notice.optString("core").takeIf { it.isNotBlank() }
        val approval = notice.optString("approval").takeIf { it.isNotBlank() }
        // Opened, an approval notice says why it has Deny but no Allow.
        builder.setStyle(NotificationCompat.BigTextStyle().bigText(body))
        if (urgent && core != null && approval != null) {
            builder.setStyle(NotificationCompat.BigTextStyle().bigText(body + "\n" + context.getString(R.string.notice_allow_hint)))
            Answer.actions(context, builder, server, core, approval, tag, id)
        }
        try {
            NotificationManagerCompat.from(context).notify(tag, id, builder.build())
        } catch (_: SecurityException) {
            // Notices are off for the app in Android's settings.
        }
    }

    /** "run_shell: git status" -> "Run a command: git status", in the phone's language. */
    internal fun toolsForPeople(context: Context, text: String): String {
        val names = mapOf(
            "run_shell" to R.string.tool_run_shell,
            "edit_file" to R.string.tool_edit_file,
            "write_file" to R.string.tool_write_file,
            "delete_file" to R.string.tool_delete_file,
            "delete_directory" to R.string.tool_delete_directory,
            "web_fetch" to R.string.tool_web_fetch,
            "run_mcp_code" to R.string.tool_run_mcp_code,
        )
        return Regex("\\b(" + names.keys.joinToString("|") + ")\\b").replace(text) { m ->
            context.getString(names.getValue(m.value))
        }
    }
}

/** Receives UnifiedPush events from the distributor (declared in the manifest). */
class QuarkPushService : PushService() {
    override fun onNewEndpoint(endpoint: PushEndpoint, instance: String) {
        Thread { Push.subscribe(applicationContext, instance, endpoint) }.start()
    }

    override fun onMessage(message: PushMessage, instance: String) {
        // Not decrypted means it didn't come encrypted for this phone: not from `quark web`.
        if (message.decrypted) {
            Push.show(applicationContext, instance, message.content)
            Widget.refresh(applicationContext)
        }
    }

    override fun onRegistrationFailed(reason: FailedReason, instance: String) {
        Push.failed(applicationContext, instance, reason.name)
    }

    override fun onUnregistered(instance: String) {
        Push.failed(applicationContext, instance, "UNREGISTERED")
    }
    }
}
