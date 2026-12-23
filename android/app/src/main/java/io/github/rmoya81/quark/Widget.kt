package io.github.rmoya81.quark

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.text.format.DateUtils
import android.widget.RemoteViews
import org.json.JSONObject

/**
 * The home screen widget: for each paired computer, how many permissions wait for you and how
 * many conversations are working (`GET /api/cores`). Tapping it opens the first computer with
 * something waiting. It refreshes when a notice arrives, after a Deny from a notice, when you
 * leave the app, with its own button, and every 30 minutes.
 */
class Widget : AppWidgetProvider() {
    override fun onUpdate(context: Context, manager: AppWidgetManager, ids: IntArray) {
        show(context) // what's known, right away
        refresh(context)
    }

    override fun onReceive(context: Context, intent: Intent) {
        super.onReceive(context, intent)
        if (intent.action == ACTION_REFRESH) refresh(context)
    }

    data class Row(val server: Server, val waiting: Int, val working: Int, val reachable: Boolean)

    companion object {
        const val ACTION_REFRESH = "io.github.rmoya81.quark.WIDGET_REFRESH"

        private fun prefs(context: Context) = context.getSharedPreferences("widget", Context.MODE_PRIVATE)

        /** Asks every paired computer what's going on, then redraws the widgets (if any). */
        fun refresh(context: Context) {
            val app = context.applicationContext
            val manager = AppWidgetManager.getInstance(app)
            if (manager.getAppWidgetIds(ComponentName(app, Widget::class.java)).isEmpty()) return
            Thread {
                collect(app)
                show(app)
            }.start()
        }

        /** Asks every paired computer and keeps the answers for [lines]. Blocking. */
        fun collect(context: Context) {
            val servers = Servers(context)
            val saved = JSONObject().put("at", System.currentTimeMillis())
            servers.all().map { server -> ask(servers, server) }.forEach { row ->
                saved.put(row.server.id, JSONObject().put("waiting", row.waiting).put("working", row.working).put("reachable", row.reachable))
            }
            prefs(context).edit().putString("rows", saved.toString()).commit()
        }

        fun ask(servers: Servers, server: Server): Row {
            val key = servers.key(server) ?: return Row(server, 0, 0, false)
            return try {
                val answer = Http.request("${server.origin}/api/cores", bearer = key, timeoutMs = 8000)
                if (!answer.ok) return Row(server, 0, 0, false)
                val cores = JSONObject(answer.body).optJSONArray("cores")
                var waiting = 0
                var working = 0
                for (i in 0 until (cores?.length() ?: 0)) {
                    val core = cores!!.getJSONObject(i)
                    val approvals = core.optInt("approvals")
                    waiting += approvals
                    if (approvals == 0 && core.optBoolean("busy")) working++
                }
                Row(server, waiting, working, true)
            } catch (_: Exception) {
                Row(server, 0, 0, false)
            }
        }

        /** The text of the widget, from the last answers. */
        fun lines(context: Context): Pair<String, String?> {
            val servers = Servers(context).all()
            if (servers.isEmpty()) return context.getString(R.string.widget_not_paired) to null
            val saved = try {
                JSONObject(prefs(context).getString("rows", null) ?: "{}")
            } catch (_: Exception) {
                JSONObject()
            }
            var first: String? = null
            val text = servers.joinToString("\n") { server ->
                val row = saved.optJSONObject(server.id)
                val state = when {
                    row == null -> context.getString(R.string.widget_unknown)
                    !row.optBoolean("reachable") -> context.getString(R.string.widget_unreachable)
                    else -> {
                        val waiting = row.optInt("waiting")
                        val working = row.optInt("working")
                        if (waiting > 0 && first == null) first = server.id
                        listOfNotNull(
                            waiting.takeIf { it > 0 }?.let { context.resources.getQuantityString(R.plurals.widget_waiting, it, it) },
                            working.takeIf { it > 0 }?.let { context.resources.getQuantityString(R.plurals.widget_working, it, it) },
                        ).joinToString(" · ").ifEmpty { context.getString(R.string.widget_idle) }
                    }
                }
                "${server.name}: $state"
            }
            return text to first
        }

        fun show(context: Context) {
            val manager = AppWidgetManager.getInstance(context)
            val ids = manager.getAppWidgetIds(ComponentName(context, Widget::class.java))
            if (ids.isEmpty()) return
            val (text, first) = lines(context)
            val at = prefs(context).getString("rows", null)?.let { runCatching { JSONObject(it).optLong("at") }.getOrNull() } ?: 0L
            val open = Intent(context, MainActivity::class.java)
                .setAction(Intent.ACTION_VIEW)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
            if (first != null) open.putExtra(MainActivity.EXTRA_SERVER, first)
            val refresh = Intent(context, Widget::class.java).setAction(ACTION_REFRESH)
            val views = RemoteViews(context.packageName, R.layout.widget).apply {
                setTextViewText(R.id.widget_body, text)
                setTextViewText(
                    R.id.widget_time,
                    if (at > 0) DateUtils.getRelativeTimeSpanString(at, System.currentTimeMillis(), DateUtils.MINUTE_IN_MILLIS) else "",
                )
                setOnClickPendingIntent(
                    R.id.widget_root,
                    PendingIntent.getActivity(context, 10, open, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE),
                )
                setOnClickPendingIntent(
                    R.id.widget_refresh,
                    PendingIntent.getBroadcast(context, 11, refresh, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE),
                )
            }
            manager.updateAppWidget(ids, views)
        }
    }
}
