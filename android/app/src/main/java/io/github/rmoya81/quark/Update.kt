package io.github.rmoya81.quark

import org.json.JSONObject
import java.security.MessageDigest

/**
 * The update manifest the release publishes next to the APK (quark-android.json):
 *
 * ```json
 * {"version": "0.11.0", "versionCode": 1100,
 *  "apk": "https://github.com/rmoya81/Quark/releases/download/v0.11.0/quark-android.apk",
 *  "sha256": "<hex of the APK>", "cert": "<hex SHA-256 of the signing certificate>",
 *  "notes": "What's new", "minSdk": 28}
 * ```
 *
 * The manifest only says *that* there's a newer version and where. Whether to trust the file is
 * decided by its signature: the downloaded APK must be signed with the same certificate as the
 * app that's installed (checked here before installing, and again by Android itself).
 */
data class Update(
    val version: String,
    val versionCode: Int,
    val apk: String,
    val sha256: String,
    val cert: String?,
    val notes: String,
    val minSdk: Int,
) {
    companion object {
        private val HEX64 = Regex("[0-9a-f]{64}")

        /** Null when the manifest is malformed or points outside `prefix` (the releases page). */
        fun parse(text: String, prefix: String): Update? {
            return try {
                val o = JSONObject(text)
                val update = Update(
                    version = o.getString("version"),
                    versionCode = o.getInt("versionCode"),
                    apk = o.getString("apk"),
                    sha256 = o.getString("sha256").lowercase(),
                    cert = o.optString("cert", "").lowercase().ifEmpty { null },
                    notes = o.optString("notes", ""),
                    minSdk = o.optInt("minSdk", 0),
                )
                val ok = update.versionCode > 0 &&
                    update.apk.startsWith(prefix) &&
                    !update.apk.contains("..") &&
                    HEX64.matches(update.sha256) &&
                    (update.cert == null || HEX64.matches(update.cert))
                if (ok) update else null
            } catch (_: Exception) {
                null
            }
        }

        fun hex(bytes: ByteArray): String = bytes.joinToString("") { "%02x".format(it) }

        fun sha256(bytes: ByteArray): String = hex(MessageDigest.getInstance("SHA-256").digest(bytes))
    }

    fun newerThan(installedCode: Int): Boolean = versionCode > installedCode
}
