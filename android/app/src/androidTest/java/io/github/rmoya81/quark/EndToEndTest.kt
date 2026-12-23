package io.github.rmoya81.quark

import android.accessibilityservice.AccessibilityService
import android.content.Intent
import android.graphics.Bitmap
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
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
 * The app against a real `quark web` (with a scripted model), on an emulator: pairing, the
 * computer's page inside the app, a message answered live, a command allowed from the phone,
 * the page reporting itself hidden when the app goes to the background (push notices depend on
 * it) and Share → Quark. Run by .github/workflows/android.yml through android/scripts/e2e.sh,
 * which passes the pairing link as `-e pairLink`. Screenshots go to the app's files/e2e.
 */
@RunWith(AndroidJUnit4::class)
class EndToEndTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context = instrumentation.targetContext
    private val shots = File(context.getExternalFilesDir(null), "e2e").apply { mkdirs() }

    private fun shot(name: String) {
        instrumentation.waitForIdleSync()
        val bitmap = instrumentation.uiAutomation.takeScreenshot() ?: return
        FileOutputStream(File(shots, "$name.png")).use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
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

    private fun waitFor(scenario: ActivityScenario<MainActivity>, what: String, seconds: Int, condition: String) {
        val until = System.currentTimeMillis() + seconds * 1000L
        while (System.currentTimeMillis() < until) {
            if (js(scenario, "(() => { try { return !!($condition) } catch (e) { return false } })()") == "true") return
            Thread.sleep(1000)
        }
        shot("fallo-$what")
        val text = js(scenario, "document.body ? document.body.innerText.slice(0, 1500) : ''")
        val requests = js(scenario, "JSON.stringify(performance.getEntriesByType('resource').filter((e) => e.name.includes('/api/')).map((e) => [e.name.replace(location.origin, ''), Math.round(e.startTime), Math.round(e.duration), e.responseStatus]))")
        throw AssertionError("Timed out waiting for $what. Page: $text\nAPI requests: $requests\nURL: ${js(scenario, "location.href")}")
    }

    @Test
    fun pairChatApproveBackgroundShare() {
        val link = InstrumentationRegistry.getArguments().getString("pairLink")
        assumeTrue("Needs -e pairLink (android/scripts/e2e.sh)", link != null)

        // 1. Pairing, as the QR does.
        val servers = Servers(context)
        servers.all().forEach { servers.remove(it.id) }
        val server = Pairing.pair(context, Links.parsePairing(link!!)!!)
        assertTrue(server.cookie.startsWith("quark_web_token"))
        assertEquals(link.substringBefore("/?"), server.origin)

        // 2. The computer's page inside the app, signed in with the phone's key.
        val scenario = ActivityScenario.launch(MainActivity::class.java)
        waitFor(scenario, "page", 180, "document.querySelector('textarea') && !document.body.innerText.includes('Starting Quark')")
        waitFor(scenario, "app bridge", 30, "window.quarkAndroid")
        shot("1-pagina-del-pc")

        // 3. A message, answered live; the scripted model asks to run a command.
        js(scenario, """(() => { const t = document.querySelector('textarea'); t.value = 'please run the shell';
            t.dispatchEvent(new Event('input', { bubbles: true })); return true })()""")
        waitFor(scenario, "send button", 20, "!document.querySelector('button.send').disabled")
        js(scenario, "document.querySelector('button.send').click(); true")
        waitFor(scenario, "approval card", 180, "document.querySelector('.approval.pending')")
        Thread.sleep(1500) // taps in the first 600 ms of a card are ignored by design
        shot("2-aprobacion")

        // 4. Allowed from the phone (through the app's fingerprint bridge, off here).
        js(scenario, """(() => { const b = [...document.querySelectorAll('.approval.pending button.primary')]
            .find((b) => b.textContent.trim().startsWith('Allow')); b.click(); return true })()""")
        waitFor(scenario, "answer", 180, "!document.querySelector('.approval.pending') && document.body.innerText.includes('Want me to go deeper')")
        shot("3-respuesta")

        // 5. The app goes to the background: the page must say it's hidden, or the computer
        //    would never send a notice (it only sends them when no screen shows the conversation).
        js(scenario, "window.__vis = []; document.addEventListener('visibilitychange', () => window.__vis.push(document.visibilityState)); true")
        instrumentation.uiAutomation.performGlobalAction(AccessibilityService.GLOBAL_ACTION_HOME)
        Thread.sleep(6000)
        val whileAway = js(scenario, "JSON.stringify(window.__vis)")
        assertTrue("The page didn't report itself hidden in the background: $whileAway", whileAway.contains("hidden"))

        // 6. Share → Quark: text from another app lands in the composer of the page as it is
        //    (not reloaded: what was on screen stays).
        js(scenario, "window.__same = 'yes'; true")
        val share = Intent(Intent.ACTION_SEND).setClass(context, MainActivity::class.java)
            .setType("text/plain").putExtra(Intent.EXTRA_TEXT, "Compartido desde otra app")
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        context.startActivity(share)
        waitFor(scenario, "shared text", 120, "document.querySelector('textarea') && document.querySelector('textarea').value.includes('Compartido desde otra app')")
        assertEquals("\"yes\"", js(scenario, "window.__same || 'reloaded'"))
        Thread.sleep(1000)
        shot("4-compartido")
        // The share came as a new intent to the same activity: ActivityScenario has lost track
        // of its state, so the activity is finished directly instead of scenario.close().
        scenario.onActivity { it.finish() }
    }
}
