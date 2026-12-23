package io.github.rmoya81.quark

import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.OpenableColumns
import android.util.Base64
import android.webkit.WebView
import org.json.JSONArray
import org.json.JSONObject

/**
 * What another app shared into Quark (text, a link, photos, files). It goes into the composer of
 * the conversation on screen, for the user to finish and send: nothing is sent by itself.
 */
class Shared(private val text: String, private val uris: List<Uri>) {

    fun deliver(web: WebView) {
        val context = web.context
        Thread {
            val files = JSONArray()
            var total = 0L
            for (uri in uris.take(MAX_FILES)) {
                try {
                    val resolver = context.contentResolver
                    val type = resolver.getType(uri) ?: "application/octet-stream"
                    var name = "shared"
                    resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                        if (c.moveToFirst()) name = c.getString(0) ?: name
                    }
                    val bytes = resolver.openInputStream(uri)?.use { it.readBytes() } ?: continue
                    total += bytes.size
                    if (total > MAX_BYTES) break
                    files.put(JSONObject().put("name", name).put("type", type).put("data", Base64.encodeToString(bytes, Base64.NO_WRAP)))
                } catch (_: Exception) {
                    // A file the other app no longer lets us read: the rest still goes.
                }
            }
            val detail = JSONObject().put("text", text).put("files", files).toString()
            web.post {
                web.evaluateJavascript("window.dispatchEvent(new CustomEvent('quark-share',{detail:$detail}))", null)
            }
        }.start()
    }

    companion object {
        private const val MAX_FILES = 10
        private const val MAX_BYTES = 40L * 1024 * 1024

        fun from(intent: Intent): Shared? {
            if (intent.action != Intent.ACTION_SEND && intent.action != Intent.ACTION_SEND_MULTIPLE) return null
            val parts = listOfNotNull(
                intent.getStringExtra(Intent.EXTRA_SUBJECT)?.takeIf { it.isNotBlank() },
                intent.getCharSequenceExtra(Intent.EXTRA_TEXT)?.toString()?.takeIf { it.isNotBlank() },
            ).distinct()
            val uris = if (intent.action == Intent.ACTION_SEND_MULTIPLE) {
                streams(intent)
            } else {
                listOfNotNull(stream(intent))
            }
            if (parts.isEmpty() && uris.isEmpty()) return null
            return Shared(parts.joinToString("\n"), uris)
        }

        @Suppress("DEPRECATION")
        private fun stream(intent: Intent): Uri? =
            if (Build.VERSION.SDK_INT >= 33) intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java)
            else intent.getParcelableExtra(Intent.EXTRA_STREAM)

        @Suppress("DEPRECATION")
        private fun streams(intent: Intent): List<Uri> =
            (if (Build.VERSION.SDK_INT >= 33) intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM, Uri::class.java)
            else intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM)) ?: emptyList()
    }
}
