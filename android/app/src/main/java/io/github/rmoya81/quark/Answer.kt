package io.github.rmoya81.quark

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.app.RemoteInput
import org.json.JSONObject

/**
 * The buttons of a "Quark needs your OK" notice: **Deny**, and **Tell it what to do** (a reply
 * typed in the notice, which the model gets with the refusal). Both refuse without opening the
 * app (`POST /api/answer`). There is no Allow button on purpose: allowing needs the
 * conversation on screen, and the fingerprint when that setting is on.
 */
object Answer {
    private const val TAG = "QuarkAnswer"
    const val ACTION = "io.github.rmoya81.quark.DENY"
    const val EXTRA_NOTE = "note"

    fun actions(context: Context, builder: NotificationCompat.Builder, server: Server, core: String, approval: String, tag: String, id: Int) {
        fun intent(withNote: Boolean) = Intent(context, AnswerReceiver::class.java)
            .setAction(ACTION)
            .putExtra("server", server.id).putExtra("core", core).putExtra("approval", approval)
            .putExtra("tag", tag).putExtra("id", id).putExtra("withNote", withNote)
        val deny = PendingIntent.getBroadcast(
            context, id * 2, intent(false), PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        // A RemoteInput needs a mutable PendingIntent (Android fills the reply in).
        val tell = PendingIntent.getBroadcast(
            context, id * 2 + 1, intent(true), PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_MUTABLE,
        )
        val input = RemoteInput.Builder(EXTRA_NOTE).setLabel(context.getString(R.string.notice_tell_hint)).build()
        builder.addAction(R.drawable.ic_notice, context.getString(R.string.notice_deny), deny)
        builder.addAction(
            NotificationCompat.Action.Builder(R.drawable.ic_notice, context.getString(R.string.notice_tell), tell)
                .addRemoteInput(input)
                .setAllowGeneratedReplies(false)
                .build(),
        )
    }

    /** Refuses; returns what to show in the notice afterwards. Blocking: off the main thread. */
    fun deny(context: Context, serverId: String, core: String, approval: String, note: String?): String {
        val servers = Servers(context)
        val server = servers.get(serverId) ?: return context.getString(R.string.notice_deny_failed, "?")
        val key = servers.key(server) ?: return context.getString(R.string.key_lost_title)
        val body = JSONObject().put("core", core).put("approval", approval).put("approved", false)
        if (!note.isNullOrBlank()) body.put("note", note.trim())
        return try {
            val answer = Http.request("${server.origin}/api/answer", "POST", body.toString(), key)
            when (answer.code) {
                200 -> context.getString(if (note.isNullOrBlank()) R.string.notice_denied else R.string.notice_denied_told)
                409 -> context.getString(R.string.notice_already_answered)
                410 -> context.getString(R.string.notice_gone)
                else -> context.getString(R.string.notice_deny_failed, "HTTP ${answer.code}")
            }
        } catch (e: Exception) {
            Log.w(TAG, "Deny failed", e)
            context.getString(R.string.notice_deny_failed, e.message ?: e.javaClass.simpleName)
        }
    }
}

class AnswerReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Answer.ACTION) return
        val app = context.applicationContext
        val note = if (intent.getBooleanExtra("withNote", false)) {
            RemoteInput.getResultsFromIntent(intent)?.getCharSequence(Answer.EXTRA_NOTE)?.toString()
        } else {
            null
        }
        if (intent.getBooleanExtra("withNote", false) && note.isNullOrBlank()) return
        val tag = intent.getStringExtra("tag")
        val id = intent.getIntExtra("id", 0)
        val pending = goAsync()
        Thread {
            try {
                val outcome = Answer.deny(
                    app,
                    intent.getStringExtra("server") ?: "",
                    intent.getStringExtra("core") ?: "",
                    intent.getStringExtra("approval") ?: "",
                    note,
                )
                Log.i("QuarkAnswer", outcome)
                // The notice stays a moment with the outcome, without its buttons.
                val done = NotificationCompat.Builder(app, "approvals")
                    .setSmallIcon(R.drawable.ic_notice)
                    .setContentTitle("Quark")
                    .setContentText(outcome)
                    .setTimeoutAfter(8000)
                    .setOnlyAlertOnce(true)
                    .setSilent(true)
                    .build()
                try {
                    NotificationManagerCompat.from(app).notify(tag, id, done)
                } catch (_: SecurityException) {
                }
                Widget.refresh(app)
            } finally {
                pending.finish()
            }
        }.start()
    }
}
