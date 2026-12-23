package io.github.rmoya81.quark

import android.content.Context
import android.content.Intent
import androidx.core.content.pm.ShortcutInfoCompat
import androidx.core.content.pm.ShortcutManagerCompat
import androidx.core.graphics.drawable.IconCompat

/**
 * Long-press on the app's icon: one shortcut per paired computer (PTMOYAR, home…), to open
 * Quark straight on that one. Kept in step with the list of computers.
 */
object Shortcuts {
    fun update(context: Context, servers: List<Server>) {
        val max = ShortcutManagerCompat.getMaxShortcutCountPerActivity(context).coerceAtLeast(1)
        val shortcuts = servers.sortedByDescending { it.added }.take(minOf(max, 4)).map { server ->
            ShortcutInfoCompat.Builder(context, "server-${server.id}")
                .setShortLabel(server.name.take(24))
                .setLongLabel(server.origin.removePrefix("https://").removePrefix("http://").take(40))
                .setIcon(IconCompat.createWithResource(context, R.mipmap.ic_launcher))
                .setIntent(
                    Intent(context, MainActivity::class.java)
                        .setAction(Intent.ACTION_VIEW)
                        .putExtra(MainActivity.EXTRA_SERVER, server.id),
                )
                .build()
        }
        try {
            ShortcutManagerCompat.setDynamicShortcuts(context, shortcuts)
        } catch (_: Exception) {
            // A launcher without shortcuts: nothing to keep in step.
        }
    }
}
