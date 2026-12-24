package io.github.rmoya81.quark

import android.app.Activity
import android.graphics.Bitmap
import android.view.accessibility.AccessibilityNodeInfo
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.json.JSONObject
import org.junit.After
import org.junit.Before
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.io.FileOutputStream

/**
 * A newer version on a phone that can't install it (Advanced Protection on): the settings and
 * the update bar's button explain why and offer the computer's command, instead of sending you
 * to the "Install unknown apps" switch that Android keeps greyed out. The emulator can't turn
 * Advanced Protection on, so the test sets [Updater.forceBlock].
 */
@RunWith(AndroidJUnit4::class)
class UpdateBlockedTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context = instrumentation.targetContext
    private val shots = File(context.getExternalFilesDir(null), "e2e").apply { mkdirs() }
    private val prefs = context.getSharedPreferences("update", 0)

    private fun shot(name: String) {
        instrumentation.waitForIdleSync()
        Thread.sleep(800)
        val bitmap = instrumentation.uiAutomation.takeScreenshot() ?: return
        FileOutputStream(File(shots, "$name.png")).use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
    }

    /** The emulator launcher's "isn't responding" dialog takes the screen now and then: Wait. */
    private fun dismissSystemAnr() {
        val root = instrumentation.uiAutomation.rootInActiveWindow ?: return
        if (root.findAccessibilityNodeInfosByText("isn't responding").isNullOrEmpty()) return
        var wait: AccessibilityNodeInfo? = root.findAccessibilityNodeInfosByText("Wait").firstOrNull()
        while (wait != null && !wait.isClickable) wait = wait.parent
        wait?.performAction(AccessibilityNodeInfo.ACTION_CLICK)
        Thread.sleep(1000)
    }

    private fun find(text: String, seconds: Int = 15): AccessibilityNodeInfo? {
        val until = System.currentTimeMillis() + seconds * 1000L
        while (System.currentTimeMillis() < until) {
            dismissSystemAnr()
            instrumentation.uiAutomation.rootInActiveWindow?.findAccessibilityNodeInfosByText(text)?.firstOrNull()?.let { return it }
            Thread.sleep(500)
        }
        shot("fallo-buscar")
        return null
    }

    /** Past the intro screens, whether or not a computer is paired (the update shows either way). */
    @Before
    fun pastIntro() {
        context.getSharedPreferences("settings_screen", 0).edit().putBoolean("intro_seen", true).commit()
    }

    @After
    fun clean() {
        Updater.forceBlock = null
        Updater.testing = false
        prefs.edit().clear().commit()
    }

    private fun newerRelease() {
        val manifest = JSONObject().put("version", "99.0.0").put("versionCode", 990000)
            .put("apk", BuildConfig.UPDATE_PREFIX + "v99.0.0/quark-android.apk")
            .put("sha256", "0".repeat(64)).put("notes", "")
        prefs.edit().putString("found", manifest.toString()).putLong("checked", System.currentTimeMillis())
            .remove("snoozed").commit()
    }

    /** A test build ("Quark debug") never offers a release: it couldn't install it over itself. */
    @Test
    fun testBuildOffersNothing() {
        newerRelease()
        assertTrue(Updater.known(context) == null)
    }

    /**
     * Without Advanced Protection, the first time: a dialog says what Android needs and opens
     * the setting (it was a toast, cut to two lines over the message box).
     */
    @Test
    fun allowInstallsExplainedInADialog() {
        Updater.testing = true
        Updater.forceBlock = Updater.Block.NONE
        newerRelease()
        assertTrue(!context.packageManager.canRequestPackageInstalls())
        ActivityScenario.launch(SettingsActivity::class.java).use {
            it.onActivity { a -> Updater.install(a) }
            assertTrue("No dialog about allowing installs", find(context.getString(R.string.update_open_setting)) != null)
            shot("actualizar-permitir-instalar")
        }
    }

    @Test
    fun advancedProtectionExplained() {
        Updater.testing = true
        Updater.forceBlock = Updater.Block.ADVANCED_PROTECTION
        val manifest = JSONObject().put("version", "99.0.0").put("versionCode", 990000)
            .put("apk", BuildConfig.UPDATE_PREFIX + "v99.0.0/quark-android.apk")
            .put("sha256", "0".repeat(64)).put("notes", "")
        prefs.edit().putString("found", manifest.toString()).putLong("checked", System.currentTimeMillis())
            .remove("snoozed").commit()

        // The settings: the reason and the command, no Update button.
        ActivityScenario.launch(SettingsActivity::class.java).use {
            val why = find("Advanced Protection is on")
            assertTrue("The settings don't explain Advanced Protection", why != null)
            why!!.performAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_SHOW_ON_SCREEN.id)
            assertTrue("No Copy the command button", find(context.getString(R.string.update_copy_command)) != null)
            shot("actualizar-con-proteccion-avanzada")
            assertTrue(Updater.adbCommand(Updater.known(context)!!).contains("adb install -r"))

            // The update bar's button (Updater.install): a dialog with the same, nothing downloaded.
            var activity: Activity? = null
            it.onActivity { a -> activity = a; Updater.install(a) }
            assertTrue("No explanation when tapping Update", find("Advanced Protection is on") != null)
            assertTrue(activity != null)
            shot("actualizar-dialogo-proteccion-avanzada")
        }
    }
}
