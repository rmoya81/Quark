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
 * Notices without Google: UnifiedPush, with a distributor app such as ntfy on the phone. Each
 * paired computer is one UnifiedPush "instance". The distributor gives an endpoint; the app hands
 * it to `quark web` as a Web Push subscription (`POST /api/push/subscribe`), and `quark web`
 * sends its notices there encrypted for this phone only (RFC 8291) and signed with the computer's
 * VAPID key, which the distributor checks. The connector library decrypts them here.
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
                UnifiedPush.tryUseCurrentOrDefaultDistributor(app) { found ->
                    if (!found) {
                        setState(app, server, State.NO_DISTRIBUTOR)
                        return@tryUseCurrentOrDefaultDistributor
                    }
                    setState(app, server, State.WAITING)
                    UnifiedPush.register(app, server.id, server.name, vapid)
                }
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
        val sub = JSONObject()
            .put("endpoint", endpoint.url)
            .put("keys", JSONObject().put("p256dh", keys.pubKey).put("auth", keys.auth))
        try {
            val answer = Http.request("${server.origin}/api/push/subscribe", "POST", JSONObject().put("subscription", sub).toString(), key)
            if (answer.ok) {
                prefs(context).edit().putString("endpoint.${server.id}", endpoint.url).apply()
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
    }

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
        val title = notice.optString("title").ifBlank { "Quark" }
        val body = notice.optString("body")
        val many = Servers(context).all().size > 1
        val builder = NotificationCompat.Builder(context, if (urgent) CHANNEL_ASK else CHANNEL_DONE)
            .setSmallIcon(R.drawable.ic_notice)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setSubText(if (many) server.name else null)
            .setContentIntent(tap)
            .setAutoCancel(true)
            .setCategory(if (urgent) NotificationCompat.CATEGORY_REMINDER else NotificationCompat.CATEGORY_STATUS)
            .setPriority(if (urgent) NotificationCompat.PRIORITY_HIGH else NotificationCompat.PRIORITY_DEFAULT)
        val core = notice.optString("core").takeIf { it.isNotBlank() }
        val approval = notice.optString("approval").takeIf { it.isNotBlank() }
        if (urgent && core != null && approval != null) {
            Answer.actions(context, builder, server, core, approval, tag, id)
        }
        try {
            NotificationManagerCompat.from(context).notify(tag, id, builder.build())
        } catch (_: SecurityException) {
            // Notices are off for the app in Android's settings.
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
