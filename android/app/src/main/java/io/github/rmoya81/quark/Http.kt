package io.github.rmoya81.quark

import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

/** A small blocking HTTP client (call it off the main thread). */
object Http {
    class Answer(val code: Int, val body: String, val headers: Map<String, List<String>>) {
        val ok: Boolean get() = code in 200..299
        fun header(name: String): List<String> =
            headers.entries.firstOrNull { it.key.equals(name, ignoreCase = true) }?.value ?: emptyList()
    }

    fun request(
        url: String,
        method: String = "GET",
        body: String? = null,
        bearer: String? = null,
        timeoutMs: Int = 15_000,
    ): Answer {
        val connection = URL(url).openConnection() as HttpURLConnection
        try {
            connection.requestMethod = method
            connection.connectTimeout = timeoutMs
            connection.readTimeout = timeoutMs
            connection.instanceFollowRedirects = false
            connection.setRequestProperty("User-Agent", "Quark-Android/${BuildConfig.VERSION_NAME}")
            connection.setRequestProperty("Accept", "application/json")
            if (bearer != null) connection.setRequestProperty("Authorization", "Bearer $bearer")
            if (body != null) {
                connection.doOutput = true
                connection.setRequestProperty("Content-Type", "application/json")
                connection.outputStream.use { it.write(body.toByteArray(Charsets.UTF_8)) }
            }
            val code = connection.responseCode
            val stream = if (code >= 400) connection.errorStream else connection.inputStream
            val text = stream?.use { it.readBytes().toString(Charsets.UTF_8) } ?: ""
            return Answer(code, text, connection.headerFields.filterKeys { it != null })
        } finally {
            connection.disconnect()
        }
    }

    /** Downloads `url` (following redirects only to https, as GitHub's go to its CDN). */
    fun download(url: String, limitBytes: Long, onProgress: (Long, Long) -> Unit = { _, _ -> }): ByteArray {
        var current = url
        repeat(5) {
            val connection = URL(current).openConnection() as HttpURLConnection
            try {
                connection.instanceFollowRedirects = false
                connection.connectTimeout = 15_000
                connection.readTimeout = 30_000
                connection.setRequestProperty("User-Agent", "Quark-Android/${BuildConfig.VERSION_NAME}")
                val code = connection.responseCode
                if (code in 300..399) {
                    val next = connection.getHeaderField("Location") ?: throw IOException("Redirect without Location")
                    current = URL(URL(current), next).toString()
                    if (!current.startsWith("https://") && !BuildConfig.DEBUG) throw IOException("Refused a redirect to plain HTTP")
                    return@repeat
                }
                if (code != 200) throw IOException("HTTP $code")
                val total = connection.contentLengthLong
                if (total > limitBytes) throw IOException("Too large")
                val out = java.io.ByteArrayOutputStream()
                val buffer = ByteArray(64 * 1024)
                connection.inputStream.use { input ->
                    while (true) {
                        val n = input.read(buffer)
                        if (n < 0) break
                        out.write(buffer, 0, n)
                        if (out.size() > limitBytes) throw IOException("Too large")
                        onProgress(out.size().toLong(), total)
                    }
                }
                return out.toByteArray()
            } finally {
                connection.disconnect()
            }
        }
        throw IOException("Too many redirects")
    }
}
