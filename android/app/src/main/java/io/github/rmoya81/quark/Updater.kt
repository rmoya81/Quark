package io.github.rmoya81.quark

import android.app.Activity
import android.app.AlertDialog
import android.content.ClipData
import android.content.ClipboardManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.UserManager
import android.security.advancedprotection.AdvancedProtectionManager
import android.provider.Settings
import android.util.Log
import android.widget.Toast
import java.io.File
import java.security.MessageDigest

/**
 * The app updates itself from GitHub Releases, like the desktop app.
 *
 * 1. Each time it comes to the front (at most every 6 hours, or when asked in its settings) it
 *    reads quark-android.json of the latest release (see [Update]).
 * 2. If that version is newer, a bar above the page offers it.
 * 3. "Update" downloads the APK and installs it only if:
 *    - its SHA-256 is the one the manifest gives,
 *    - it is this same app (package name) with a higher version code, and
 *    - **it is signed with the same certificate as the app installed now** (and the manifest's
 *      `cert`, when given). An APK signed with any other key is refused here, before Android
 *      would refuse it too.
 * 4. Android shows its own confirmation ("Do you want to update this app?").
 *
 * Where the phone doesn't let apps install apps (Android's Advanced Protection, or a device
 * administrator's rule), the app says so and what does work instead of sending you to a
 * setting that can't be turned on: see [blocked].
 */
object Updater {
    private const val TAG = "QuarkUpdate"
    private const val EVERY_MS = 6 * 3600 * 1000L
    private const val MAX_APK = 80L * 1024 * 1024
    private const val ACTION_DONE = "io.github.rmoya81.quark.UPDATE_DONE"
    private val main = Handler(Looper.getMainLooper())
    @Volatile private var busy = false

    private fun prefs(context: Context) = context.getSharedPreferences("update", Context.MODE_PRIVATE)

    /** The newer version found by the last check, if any (and not dismissed). */
    /**
     * Whether this build updates itself: the GitHub build does; the F-Droid build doesn't
     * (F-Droid does it), and neither does a test build ("Quark debug", another package with
     * another key), which could never install a release over itself.
     */
    fun selfUpdates(): Boolean = BuildConfig.SELF_UPDATE && (!BuildConfig.DEBUG || testing)

    /** For the device tests, which run on a debug build. */
    @androidx.annotation.VisibleForTesting
    var testing = false

    fun known(context: Context): Update? {
        if (!selfUpdates()) return null
        val raw = prefs(context).getString("found", null) ?: return null
        val update = Update.parse(raw, BuildConfig.UPDATE_PREFIX) ?: return null
        val snoozed = prefs(context).getInt("snoozed", 0)
        return update.takeIf { it.newerThan(BuildConfig.VERSION_CODE) && it.versionCode != snoozed && Build.VERSION.SDK_INT >= it.minSdk }
    }

    fun lastChecked(context: Context): Long = prefs(context).getLong("checked", 0)

    fun lastError(context: Context): String? = prefs(context).getString("error", null)

    /** "Later": the bar stays away until an even newer version comes out. */
    fun snooze(context: Context) {
        known(context)?.let { prefs(context).edit().putInt("snoozed", it.versionCode).apply() }
    }

    /** Looks for a newer version (now if `force`), then calls `done` on the main thread. */
    fun check(context: Context, force: Boolean = false, done: (Update?) -> Unit) {
        // The F-Droid build never looks (F-Droid updates it), nor does a test build.
        if (!selfUpdates()) return done(null)
        val app = context.applicationContext
        val due = System.currentTimeMillis() - lastChecked(app) > EVERY_MS
        if (!force && !due) return done(known(app))
        Thread {
            try {
                val answer = Http.request(BuildConfig.UPDATE_MANIFEST, timeoutMs = 10_000)
                val text = if (answer.code in 300..399) {
                    // GitHub's latest/download/... redirects to the release's own file.
                    String(Http.download(BuildConfig.UPDATE_MANIFEST, 64 * 1024), Charsets.UTF_8)
                } else {
                    if (!answer.ok) throw IllegalStateException("HTTP ${answer.code}")
                    answer.body
                }
                val update = Update.parse(text, BuildConfig.UPDATE_PREFIX) ?: throw IllegalStateException("Malformed update manifest")
                prefs(app).edit()
                    .putString("found", text).putLong("checked", System.currentTimeMillis()).remove("error").apply()
                Log.i(TAG, "Latest: ${update.version} (${update.versionCode}); installed ${BuildConfig.VERSION_CODE}")
            } catch (e: Exception) {
                // No release with an app yet, no network: try again next time.
                prefs(app).edit().putLong("checked", System.currentTimeMillis()).putString("error", e.message).apply()
                Log.i(TAG, "Update check failed: ${e.message}")
            }
            val found = known(app)
            main.post { done(found) }
        }.start()
    }

    enum class Block { NONE, ADVANCED_PROTECTION, ADMIN }

    /** For the device test: an emulator can't turn Advanced Protection on. */
    @androidx.annotation.VisibleForTesting
    var forceBlock: Block? = null

    /**
     * Whether this phone lets the app install its updates at all. Advanced Protection (Android
     * 16, Settings > Security & privacy) turns off installing apps from outside the Play Store
     * for every app, this one included, and its "Install unknown apps" switch stays greyed out.
     */
    fun blocked(context: Context): Block {
        forceBlock?.let { return it }
        if (Build.VERSION.SDK_INT >= 36) {
            val on = try {
                context.getSystemService(AdvancedProtectionManager::class.java)?.isAdvancedProtectionEnabled == true
            } catch (_: Exception) {
                false // SecurityException or a build without the feature
            }
            if (on) return Block.ADVANCED_PROTECTION
        }
        val users = context.getSystemService(UserManager::class.java)
        val restricted = users?.hasUserRestriction(UserManager.DISALLOW_INSTALL_UNKNOWN_SOURCES) == true ||
            (Build.VERSION.SDK_INT >= 29 && users?.hasUserRestriction(UserManager.DISALLOW_INSTALL_UNKNOWN_SOURCES_GLOBALLY) == true)
        return if (restricted) Block.ADMIN else Block.NONE
    }

    /** Why the update can't be installed here, and what works. Null when it can. */
    fun blockedText(context: Context): String? = when (blocked(context)) {
        Block.ADVANCED_PROTECTION -> context.getString(R.string.update_blocked_protection)
        Block.ADMIN -> context.getString(R.string.update_blocked_admin)
        Block.NONE -> null
    }

    /** The commands that install `update` from a computer with USB or wireless debugging. */
    fun adbCommand(update: Update): String = "curl -L -o quark-android.apk \"${update.apk}\" && adb install -r quark-android.apk"

    /** Copies [adbCommand] for the computer. */
    fun copyCommand(context: Context, update: Update) {
        context.getSystemService(ClipboardManager::class.java)
            ?.setPrimaryClip(ClipData.newPlainText("Quark", adbCommand(update)))
        Toast.makeText(context, R.string.update_command_copied, Toast.LENGTH_SHORT).show()
    }

    /** Downloads, checks and installs the version [known] has. */
    fun install(activity: Activity) {
        if (!selfUpdates()) return
        val update = known(activity) ?: return
        if (busy) return
        val app = activity.applicationContext
        blockedText(app)?.let { why ->
            AlertDialog.Builder(activity)
                .setTitle(activity.getString(R.string.update_available, update.version))
                .setMessage(why)
                .setPositiveButton(R.string.update_copy_command) { _, _ -> copyCommand(activity, update) }
                .setNegativeButton(android.R.string.ok, null)
                .show()
            return
        }
        if (!app.packageManager.canRequestPackageInstalls()) {
            // Android asks once: "Allow from this source". Said in a dialog, not a toast: a
            // toast is cut to two lines and covers the message box.
            AlertDialog.Builder(activity)
                .setTitle(activity.getString(R.string.update_available, update.version))
                .setMessage(R.string.update_allow_installs)
                .setPositiveButton(R.string.update_open_setting) { _, _ ->
                    activity.startActivity(
                        Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${app.packageName}")),
                    )
                }
                .setNegativeButton(android.R.string.cancel, null)
                .show()
            return
        }
        busy = true
        Toast.makeText(activity, activity.getString(R.string.update_downloading, update.version), Toast.LENGTH_SHORT).show()
        Thread {
            val problem = try {
                val bytes = Http.download(update.apk, MAX_APK)
                val file = File(app.cacheDir, "updates/quark-${update.versionCode}.apk")
                file.parentFile?.mkdirs()
                file.writeBytes(bytes)
                val refused = verify(app, file, update)
                if (refused != null) Log.w(TAG, "Refused ${update.version}: $refused") else Log.i(TAG, "Installing ${update.version}")
                if (refused == null) commit(app, file) else file.delete()
                refused
            } catch (e: Exception) {
                Log.w(TAG, "Update failed", e)
                app.getString(R.string.update_failed, e.message ?: e.javaClass.simpleName)
            }
            busy = false
            if (problem != null) main.post { Toast.makeText(app, problem, Toast.LENGTH_LONG).show() }
        }.start()
    }

    /** Null when `file` is a genuine newer build of this app; otherwise why it isn't. */
    fun verify(context: Context, file: File, update: Update): String? {
        val digest = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buffer = ByteArray(64 * 1024)
            while (true) {
                val n = input.read(buffer)
                if (n < 0) break
                digest.update(buffer, 0, n)
            }
        }
        if (Update.hex(digest.digest()) != update.sha256) return context.getString(R.string.update_bad_hash)
        val pm = context.packageManager
        val info = pm.getPackageArchiveInfo(file.path, PackageManager.GET_SIGNING_CERTIFICATES)
            ?: return context.getString(R.string.update_not_apk)
        if (info.packageName != context.packageName) return context.getString(R.string.update_other_app)
        val code = info.longVersionCode
        if (code <= BuildConfig.VERSION_CODE.toLong() || code != update.versionCode.toLong()) {
            return context.getString(R.string.update_not_newer)
        }
        val signing = info.signingInfo ?: return context.getString(R.string.update_bad_signature)
        val certs = if (signing.hasMultipleSigners()) signing.apkContentsSigners else signing.signingCertificateHistory
        if (certs.isNullOrEmpty()) return context.getString(R.string.update_bad_signature)
        // Every signer of the new APK must be one of this installed app's.
        val sameKey = certs.all { cert ->
            pm.hasSigningCertificate(context.packageName, cert.toByteArray(), PackageManager.CERT_INPUT_RAW_X509)
        }
        if (!sameKey) return context.getString(R.string.update_bad_signature)
        if (update.cert != null && certs.none { Update.sha256(it.toByteArray()) == update.cert }) {
            return context.getString(R.string.update_bad_signature)
        }
        return null
    }

    private fun commit(context: Context, file: File) {
        val installer = context.packageManager.packageInstaller
        val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL)
        params.setAppPackageName(context.packageName)
        if (Build.VERSION.SDK_INT >= 31) params.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED)
        val session = installer.openSession(installer.createSession(params))
        session.use { s ->
            s.openWrite("quark.apk", 0, file.length()).use { out ->
                file.inputStream().use { it.copyTo(out) }
                s.fsync(out)
            }
            val intent = Intent(context, UpdateReceiver::class.java).setAction(ACTION_DONE)
            val flags = PendingIntent.FLAG_UPDATE_CURRENT or (if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0)
            s.commit(PendingIntent.getBroadcast(context, 1, intent, flags).intentSender)
        }
        file.delete()
    }
}

/** What Android says about the install: ask the user to confirm it, or why it failed. */
class UpdateReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        when (intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)) {
            PackageInstaller.STATUS_PENDING_USER_ACTION -> {
                @Suppress("DEPRECATION")
                val confirm = if (Build.VERSION.SDK_INT >= 33) {
                    intent.getParcelableExtra(Intent.EXTRA_INTENT, Intent::class.java)
                } else {
                    intent.getParcelableExtra(Intent.EXTRA_INTENT)
                }
                confirm?.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)?.let { context.startActivity(it) }
            }
            PackageInstaller.STATUS_SUCCESS -> Unit // the app restarts as the new version
            else -> {
                val message = intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE) ?: ""
                Toast.makeText(context, context.getString(R.string.update_failed, message), Toast.LENGTH_LONG).show()
            }
        }
    }
}
