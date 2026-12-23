package io.github.rmoya81.quark

import android.app.Activity
import android.content.ClipData
import android.content.Intent
import androidx.core.content.FileProvider
import java.io.File

/**
 * Sharing out of Quark: the page asks for it (`/share`, or "Share" on a conversation) and gives
 * the file's text; Android's share sheet sends it to whatever app the person picks. The file
 * lives in the app's cache only until the next share, and only the picked app may read it.
 */
object SharedOut {
    /** Text types the page may hand over; anything else is refused. */
    private val TYPES = setOf("text/html", "text/markdown", "application/json", "text/plain")
    const val MAX_CHARS = 20_000_000

    /** A file name safe to write in the cache folder, keeping the extension. */
    fun safeName(name: String): String {
        val clean = name.substringAfterLast('/').substringAfterLast('\\')
            .replace(Regex("[^A-Za-z0-9._ -]"), "_").trim().trimStart('.')
        return clean.take(100).ifEmpty { "quark-conversation.html" }
    }

    fun allowedType(type: String): Boolean = type in TYPES

    fun share(activity: Activity, name: String, type: String, text: String) {
        if (!allowedType(type) || text.length > MAX_CHARS) return
        val folder = File(activity.cacheDir, "shared-out")
        folder.deleteRecursively()
        folder.mkdirs()
        val file = File(folder, safeName(name))
        file.writeText(text)
        val uri = FileProvider.getUriForFile(activity, "${activity.packageName}.files", file)
        val send = Intent(Intent.ACTION_SEND)
            .setType(type)
            .putExtra(Intent.EXTRA_STREAM, uri)
            .putExtra(Intent.EXTRA_TITLE, file.name)
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        send.clipData = ClipData.newRawUri(file.name, uri)
        activity.startActivity(Intent.createChooser(send, activity.getString(R.string.share_conversation)))
    }
}
