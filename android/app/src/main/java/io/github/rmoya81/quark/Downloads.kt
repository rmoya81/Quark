package io.github.rmoya81.quark

import android.app.Activity
import android.content.ContentValues
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import android.webkit.MimeTypeMap
import android.widget.Toast
import androidx.core.content.FileProvider
import java.io.File
import java.io.IOException
import java.io.OutputStream
import java.net.HttpURLConnection
import java.net.URL

/**
 * The page's Download button on a file Quark wrote (desktop/src/components/Downloads.svelte):
 * the WebView saves nothing by itself, so the app fetches the file from the paired computer
 * (GET /api/file, with this phone's key) and puts it in the phone's Downloads folder. Only
 * that address of the paired computer is ever fetched.
 */
object Downloads {
    /** As much as `quark web` gives (quark/webui.py MAX_DOWNLOAD). */
    const val MAX_BYTES = 512L * 1024 * 1024

    /** Whether `url` is the paired computer's download address (and nothing else of it). */
    fun allowed(url: String, origin: String): Boolean {
        val uri = runCatching { java.net.URI(url) }.getOrNull() ?: return false
        val query = uri.rawQuery.orEmpty().split('&')
        return Links.sameOrigin(url, origin) && uri.rawPath == "/api/file" && query.none { it.startsWith("check=") }
    }

    /** The name to save it as: no folders, nothing Android's file names refuse. */
    fun safeName(name: String): String {
        val clean = name.substringAfterLast('/').substringAfterLast('\\')
            .replace(Regex("[\\u0000-\\u001f\"*:<>?|]"), "_").trim().trimStart('.')
        return clean.take(120).ifEmpty { "quark-file" }
    }

    fun mimeOf(name: String): String {
        val ext = name.substringAfterLast('.', "").lowercase()
        return MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext)
            ?: if (ext in TEXT) "text/plain" else "application/octet-stream"
    }

    /** Text files Android has no type for (Markdown, code): open as text. */
    private val TEXT = setOf("md", "markdown", "log", "csv", "tsv", "yml", "yaml", "toml", "ini", "cfg", "conf", "py", "kt", "kts", "rs", "go", "ts", "tsx", "jsx", "sh", "sql", "rst", "adoc")

    /** Starts the download; false when [url] isn't the paired computer's download address. */
    fun start(activity: Activity, server: Server, key: String, url: String, name: String): Boolean {
        if (!allowed(url, server.origin)) return false
        val file = safeName(name)
        Toast.makeText(activity, activity.getString(R.string.download_started, file), Toast.LENGTH_SHORT).show()
        Thread({
            val result = runCatching { save(activity, key, url, file) }
            activity.runOnUiThread {
                result.onSuccess { saved ->
                    if (saved != null) {
                        Toast.makeText(activity, activity.getString(R.string.download_done, file), Toast.LENGTH_LONG).show()
                    }
                }.onFailure { error ->
                    Toast.makeText(activity, activity.getString(R.string.download_failed, file, error.message ?: ""), Toast.LENGTH_LONG).show()
                }
            }
        }, "quark-download").apply { isDaemon = true }.start()
        return true
    }

    /**
     * The Open button: fetches the file into this app's cache and hands it to the phone's app for
     * that kind of file (a PDF viewer, Docs, the gallery…), which may only read it; with no such
     * app, the share sheet. False when [url] isn't the paired computer's download address.
     */
    fun open(activity: Activity, server: Server, key: String, url: String, name: String): Boolean {
        if (!allowed(url, server.origin)) return false
        val file = safeName(name)
        Thread({
            val result = runCatching {
                val folder = File(activity.cacheDir, "shared-out")
                folder.deleteRecursively()
                folder.mkdirs()
                val local = File(folder, file)
                local.outputStream().use { fetch(key, url, it) }
                FileProvider.getUriForFile(activity, "${activity.packageName}.files", local)
            }
            activity.runOnUiThread {
                result.onSuccess { uri ->
                    val type = mimeOf(file)
                    val view = Intent(Intent.ACTION_VIEW).setDataAndType(uri, type)
                        .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                    try {
                        activity.startActivity(view)
                    } catch (_: android.content.ActivityNotFoundException) {
                        Toast.makeText(activity, activity.getString(R.string.open_no_app, file), Toast.LENGTH_LONG).show()
                        val send = Intent(Intent.ACTION_SEND).setType(type).putExtra(Intent.EXTRA_STREAM, uri)
                            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                        activity.startActivity(Intent.createChooser(send, file))
                    }
                }.onFailure { error ->
                    Toast.makeText(activity, activity.getString(R.string.download_failed, file, error.message ?: ""), Toast.LENGTH_LONG).show()
                }
            }
        }, "quark-open").apply { isDaemon = true }.start()
        return true
    }

    /** Saves it and answers where (Android 10+: Downloads), or null when it went to the share
     * sheet instead (Android 9, which has no Downloads folder an app may write to). */
    private fun save(activity: Activity, key: String, url: String, name: String): Uri? {
        val type = mimeOf(name)
        if (Build.VERSION.SDK_INT >= 29) {
            val resolver = activity.contentResolver
            val values = ContentValues().apply {
                put(MediaStore.Downloads.DISPLAY_NAME, name)
                put(MediaStore.Downloads.MIME_TYPE, type)
                put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS)
                put(MediaStore.Downloads.IS_PENDING, 1)
            }
            val item = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                ?: throw IOException("Downloads refused the file")
            try {
                resolver.openOutputStream(item)?.use { fetch(key, url, it) } ?: throw IOException("Can't write to Downloads")
                resolver.update(item, ContentValues().apply { put(MediaStore.Downloads.IS_PENDING, 0) }, null, null)
                return item
            } catch (e: Exception) {
                resolver.delete(item, null, null)
                throw e
            }
        }
        val folder = File(activity.cacheDir, "shared-out")
        folder.deleteRecursively()
        folder.mkdirs()
        val file = File(folder, name)
        file.outputStream().use { fetch(key, url, it) }
        val uri = FileProvider.getUriForFile(activity, "${activity.packageName}.files", file)
        activity.runOnUiThread {
            val send = Intent(Intent.ACTION_SEND).setType(type).putExtra(Intent.EXTRA_STREAM, uri)
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            activity.startActivity(Intent.createChooser(send, name))
        }
        return null
    }

    private fun fetch(key: String, url: String, out: OutputStream) {
        val connection = URL(url).openConnection() as HttpURLConnection
        try {
            connection.instanceFollowRedirects = false
            connection.connectTimeout = 15_000
            connection.readTimeout = 60_000
            connection.setRequestProperty("User-Agent", "Quark-Android/${BuildConfig.VERSION_NAME}")
            connection.setRequestProperty("Authorization", "Bearer $key")
            val code = connection.responseCode
            if (code != 200) {
                val why = connection.errorStream?.use { it.readBytes().toString(Charsets.UTF_8) }?.take(200)
                throw IOException(why?.takeIf { it.isNotBlank() } ?: "HTTP $code")
            }
            if (connection.contentLengthLong > MAX_BYTES) throw IOException("Too large")
            var total = 0L
            val buffer = ByteArray(64 * 1024)
            connection.inputStream.use { input ->
                while (true) {
                    val n = input.read(buffer)
                    if (n < 0) break
                    total += n
                    if (total > MAX_BYTES) throw IOException("Too large")
                    out.write(buffer, 0, n)
                }
            }
        } finally {
            connection.disconnect()
        }
    }
}
