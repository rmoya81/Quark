package io.github.rmoya81.quark

import android.app.Instrumentation
import android.content.ContentUris
import android.content.Intent
import android.graphics.Bitmap
import android.os.SystemClock
import android.provider.MediaStore
import android.view.InputDevice
import android.view.MotionEvent
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.json.JSONArray
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.io.FileOutputStream
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * The Download and Open buttons under an answer, in the app: Quark writes a file on the computer
 * (the scripted model of desktop/scripts/mock_provider.py), a real tap on Download, and the file
 * must end up in the phone's Downloads with the same bytes; a real tap on Open, and the app must
 * hand the same bytes to the phone's app for that kind of file. Needs `-e pairLink5` (android/scripts/e2e.sh).
 * Screenshots in the app's files/e2e/descargar-*.
 */
@RunWith(AndroidJUnit4::class)
class DownloadTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context = instrumentation.targetContext
    private val shots = File(context.getExternalFilesDir(null), "e2e").apply { mkdirs() }
    private val name = "informe-descarga.md"
    private val expected = "# Informe\n\nDescargado desde Quark en el móvil.\n"

    private fun shot(what: String) {
        instrumentation.waitForIdleSync()
        val bitmap = instrumentation.uiAutomation.takeScreenshot() ?: return
        FileOutputStream(File(shots, "descargar-$what.png")).use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
    }

    private fun js(scenario: ActivityScenario<MainActivity>, code: String): String {
        var result = "null"
        val done = CountDownLatch(1)
        scenario.onActivity { activity ->
            activity.web.evaluateJavascript(code) { value ->
                result = value ?: "null"
                done.countDown()
            }
        }
        done.await(20, TimeUnit.SECONDS)
        return result
    }

    private fun holds(scenario: ActivityScenario<MainActivity>, condition: String) =
        js(scenario, "(() => { try { return !!($condition) } catch (e) { return false } })()") == "true"

    private fun waitFor(scenario: ActivityScenario<MainActivity>, what: String, seconds: Int, condition: String) {
        val until = System.currentTimeMillis() + seconds * 1000L
        while (System.currentTimeMillis() < until) {
            if (holds(scenario, condition)) return
            Thread.sleep(1000)
        }
        shot("fallo-$what")
        throw AssertionError("Timed out waiting for $what. Page: ${js(scenario, "document.body ? document.body.innerText.slice(0, 1200) : ''")}")
    }

    /** A real tap (injected into the screen) on what [selector] finds. */
    private fun tap(scenario: ActivityScenario<MainActivity>, selector: String) {
        val rect = JSONArray(js(scenario, """(() => { const e = $selector; if (!e) return [];
            e.scrollIntoView({ block: 'center' }); const r = e.getBoundingClientRect();
            return [r.left + r.width / 2, r.top + r.height / 2, devicePixelRatio] })()"""))
        assertTrue("Nothing on screen for $selector", rect.length() == 3)
        Thread.sleep(800)
        val again = JSONArray(js(scenario, """(() => { const r = ($selector).getBoundingClientRect();
            return [r.left + r.width / 2, r.top + r.height / 2, devicePixelRatio] })()"""))
        val at = IntArray(2)
        scenario.onActivity { it.web.getLocationOnScreen(at) }
        val ratio = again.getDouble(2)
        val x = (at[0] + again.getDouble(0) * ratio).toFloat()
        val y = (at[1] + again.getDouble(1) * ratio).toFloat()
        val down = SystemClock.uptimeMillis()
        fun event(action: Int, time: Long) = MotionEvent.obtain(down, time, action, x, y, 0).apply { source = InputDevice.SOURCE_TOUCHSCREEN }
        instrumentation.uiAutomation.injectInputEvent(event(MotionEvent.ACTION_DOWN, down), true)
        Thread.sleep(60)
        instrumentation.uiAutomation.injectInputEvent(event(MotionEvent.ACTION_UP, SystemClock.uptimeMillis()), true)
    }

    /** Ids of the files called [name] in Downloads that this app can see (the ones it saved). */
    private fun saved(): List<Long> {
        val ids = mutableListOf<Long>()
        context.contentResolver.query(
            MediaStore.Downloads.EXTERNAL_CONTENT_URI,
            arrayOf(MediaStore.Downloads._ID),
            "${MediaStore.Downloads.DISPLAY_NAME} LIKE ?",
            arrayOf("informe-descarga%"),
            null,
        )?.use { while (it.moveToNext()) ids += it.getLong(0) }
        return ids
    }

    private fun launcher() = context.packageManager.getLaunchIntentForPackage(context.packageName)!!
        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED)

    @Test
    fun downloadPutsTheFileInDownloads() {
        val link = InstrumentationRegistry.getArguments().getString("pairLink5")
        assumeTrue("Needs -e pairLink5 (android/scripts/e2e.sh)", link != null)
        // Nothing left from an earlier run.
        saved().forEach { context.contentResolver.delete(ContentUris.withAppendedId(MediaStore.Downloads.EXTERNAL_CONTENT_URI, it), null, null) }
        // Run last (android/scripts/e2e.sh), its pairing code may be over 5 minutes old by then:
        // the computer the paste test paired at 127.0.0.1 is the same quark web, so use it.
        val servers = Servers(context)
        val earlier = servers.all().firstOrNull { it.origin.startsWith("http://127.0.0.1:8765") }
        if (earlier != null) servers.currentId = earlier.id else Pairing.pair(context, Links.parsePairing(link!!)!!)

        val scenario = ActivityScenario.launch<MainActivity>(launcher())
        waitFor(scenario, "page", 180, "document.querySelector('textarea') && !document.body.innerText.includes('Starting Quark')")
        // A phone opens on its first screen (Home.svelte): go to the conversation, as a person taps.
        js(scenario, "(() => { const c = document.querySelector('.home .open-here'); if (c) c.click(); return true })()")
        Thread.sleep(800)
        Thread.sleep(2000)
        // A conversation of its own, so earlier tests' answers don't get in the way.
        js(scenario, """(() => { const b = [...document.querySelectorAll('button')].find((b) => /New conversation|Conversación nueva/.test(b.textContent)); b && b.click(); return true })()""")
        Thread.sleep(2000)
        js(scenario, """(() => { const t = document.querySelector('textarea'); t.value = 'Write a file to download';
            t.dispatchEvent(new Event('input', { bubbles: true })); return true })()""")
        waitFor(scenario, "send button", 20, "!document.querySelector('button.send').disabled")
        js(scenario, "document.querySelector('button.send').click(); true")
        // Writing a file may ask first (edit mode "ask"): allow it.
        val until = System.currentTimeMillis() + 120_000
        while (System.currentTimeMillis() < until && !holds(scenario, "document.querySelector('.files button.get')")) {
            if (holds(scenario, "document.querySelector('button.allow')")) {
                shot("1-permiso")
                tap(scenario, "document.querySelector('button.allow')")
            }
            Thread.sleep(1000)
        }
        waitFor(scenario, "Download button", 30, "document.querySelector('.files button.get')")
        shot("2-boton")
        tap(scenario, "[...document.querySelectorAll('.files button.get')].at(-1)")

        // The file in Downloads, with the same bytes as on the computer.
        var found: List<Long> = emptyList()
        val deadline = System.currentTimeMillis() + 30_000
        while (System.currentTimeMillis() < deadline) {
            found = saved()
            if (found.isNotEmpty()) break
            Thread.sleep(1000)
        }
        Thread.sleep(1500)
        shot("3-descargado")
        assertTrue("Nothing called $name in Downloads. Page: ${js(scenario, "document.body.innerText.slice(-600)")}", found.isNotEmpty())
        val uri = ContentUris.withAppendedId(MediaStore.Downloads.EXTERNAL_CONTENT_URI, found.first())
        var shownName = ""
        context.contentResolver.query(uri, arrayOf(MediaStore.Downloads.DISPLAY_NAME, MediaStore.Downloads.IS_PENDING), null, null, null)?.use {
            if (it.moveToFirst()) {
                shownName = it.getString(0)
                assertEquals("still pending", 0, it.getInt(1))
            }
        }
        val bytes = context.contentResolver.openInputStream(uri)!!.use { it.readBytes() }
        val text = bytes.toString(Charsets.UTF_8)
        File(shots, "descargar-notas.txt").writeText("name: $shownName\nbytes: ${bytes.size}\ncontent:\n$text")
        assertEquals(name, shownName)
        assertEquals(expected, text)

        // Open: the app fetches it and asks Android for an app that shows it (caught here).
        var viewed: Intent? = null
        val monitor = object : Instrumentation.ActivityMonitor() {
            override fun onStartActivity(intent: Intent): Instrumentation.ActivityResult? {
                if (intent.action == Intent.ACTION_VIEW && intent.data?.scheme == "content") {
                    viewed = intent
                    return Instrumentation.ActivityResult(0, null)
                }
                return null
            }
        }
        instrumentation.addMonitor(monitor)
        try {
            waitFor(scenario, "Open button", 10, "document.querySelector('.files button.open')")
            tap(scenario, "[...document.querySelectorAll('.files button.open')].at(-1)")
            val openBy = System.currentTimeMillis() + 30_000
            while (viewed == null && System.currentTimeMillis() < openBy) Thread.sleep(500)
        } finally {
            instrumentation.removeMonitor(monitor)
        }
        shot("4-abrir")
        val intent = viewed ?: throw AssertionError("Open started no app. Page: ${js(scenario, "document.body.innerText.slice(-400)")}")
        val opened = context.contentResolver.openInputStream(intent.data!!)!!.use { it.readBytes() }.toString(Charsets.UTF_8)
        File(shots, "descargar-notas.txt").appendText("\nopen: ${intent.type} ${intent.data}\ngrant read: ${intent.flags and Intent.FLAG_GRANT_READ_URI_PERMISSION != 0}\n")
        assertEquals(expected, opened)
        assertTrue("type ${intent.type}", intent.type?.startsWith("text/") == true)
        assertTrue(intent.flags and Intent.FLAG_GRANT_READ_URI_PERMISSION != 0)
        scenario.close()
    }
}
