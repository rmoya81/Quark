package io.github.rmoya81.quark

import android.accessibilityservice.AccessibilityService
import android.content.Intent
import android.graphics.Bitmap
import android.view.accessibility.AccessibilityNodeInfo
import androidx.lifecycle.Lifecycle
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.io.FileOutputStream
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * A conversation started on the phone can be opened again after leaving the app and coming back,
 * in the ways a person leaves it: Home and back from the launcher, Android destroying the screen
 * while it's in the background (it comes back from what it saved), and Back out of the app.
 * Each time the conversation on screen must still be the new one, and the list must open it.
 * Needs `-e pairLink3` (android/scripts/e2e.sh). Screenshots in the app's files/e2e/reabrir-*.
 */
@RunWith(AndroidJUnit4::class)
class ReopenConversationTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context = instrumentation.targetContext
    private val shots = File(context.getExternalFilesDir(null), "e2e").apply { mkdirs() }

    private fun shot(name: String) {
        instrumentation.waitForIdleSync()
        val bitmap = instrumentation.uiAutomation.takeScreenshot() ?: return
        FileOutputStream(File(shots, "reabrir-$name.png")).use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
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

    /** The emulator's launcher sometimes stops answering and its dialog covers the app: Wait. */
    private fun dismissSystemAnr() {
        val root = instrumentation.uiAutomation.rootInActiveWindow ?: return
        if (root.findAccessibilityNodeInfosByText("isn't responding").isNullOrEmpty()) return
        var wait: AccessibilityNodeInfo? = root.findAccessibilityNodeInfosByText("Wait").firstOrNull()
        while (wait != null && !wait.isClickable) wait = wait.parent
        wait?.performAction(AccessibilityNodeInfo.ACTION_CLICK)
        Thread.sleep(1000)
    }

    private fun waitFor(scenario: ActivityScenario<MainActivity>, what: String, seconds: Int, condition: String) {
        val until = System.currentTimeMillis() + seconds * 1000L
        while (System.currentTimeMillis() < until) {
            dismissSystemAnr()
            if (holds(scenario, condition)) return
            Thread.sleep(1000)
        }
        shot("fallo-$what")
        throw AssertionError("Timed out waiting for $what. ${describe(scenario)}")
    }

    /** What's on screen, for a failure's message. */
    private fun describe(scenario: ActivityScenario<MainActivity>): String {
        val text = js(scenario, "document.body ? document.body.innerText.slice(0, 1200) : ''")
        val requests = js(scenario, "JSON.stringify(performance.getEntriesByType('resource').filter((e) => e.name.includes('/api/')).slice(-25).map((e) => [e.name.replace(location.origin, ''), Math.round(e.startTime), Math.round(e.duration), e.responseStatus]))")
        val toasts = js(scenario, "JSON.stringify([...document.querySelectorAll('.toast')].map((t) => t.textContent))")
        // The computer's side: each core, whether its process runs, which conversation it has
        // and how many pages follow it (seen once: a page left on "Starting Quark…" for 2 min).
        val cores = js(scenario, "(() => { try { const x = new XMLHttpRequest(); x.open('GET', '/api/cores', false); x.send(); return x.status + ' ' + x.responseText.slice(0, 1500) } catch (e) { return String(e) } })()")
        return "URL: ${js(scenario, "location.href")}\nToasts: $toasts\nPage: $text\nAPI requests: $requests\nCores: $cores"
    }

    private fun title(scenario: ActivityScenario<MainActivity>) =
        js(scenario, "(document.querySelector('h1.session') || {}).textContent || ''").trim('"').trim()

    private fun send(scenario: ActivityScenario<MainActivity>, text: String) {
        js(scenario, """(() => { const t = document.querySelector('textarea'); t.value = '$text';
            t.dispatchEvent(new Event('input', { bubbles: true })); return true })()""")
        waitFor(scenario, "send button", 20, "!document.querySelector('button.send').disabled")
        js(scenario, "document.querySelector('button.send').click(); true")
        waitFor(scenario, "answer to $text", 180, "document.body.innerText.includes('Want me to go deeper') && !document.querySelector('button.send.stop')")
    }

    /** Opens the left column (a drawer on a phone) and taps the conversation called [name]. */
    private fun openFromList(scenario: ActivityScenario<MainActivity>, name: String): Boolean {
        js(scenario, "performance.clearResourceTimings(); true")
        val code = """(() => { const row = [...document.querySelectorAll('button.open')].find((b) => b.textContent.includes('$name'));
            if (row && !row.disabled) { row.click(); return true }
            const tab = document.querySelector('.home .tabs button:nth-child(2)'); if (tab) { tab.click(); return false } const back = document.querySelector('.chat .bar .open-drawer'); if (back) back.click(); return false })()"""
        val until = System.currentTimeMillis() + 30_000L
        while (System.currentTimeMillis() < until) {
            if (js(scenario, code) == "true") break
            Thread.sleep(1000)
        }
        val by = System.currentTimeMillis() + 30_000L
        while (System.currentTimeMillis() < by) {
            if (title(scenario) == name && holds(scenario, "document.body.innerText.includes('$name')")) return true
            Thread.sleep(1000)
        }
        return false
    }

    private fun launcher() = context.packageManager.getLaunchIntentForPackage(context.packageName)!!
        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED)

    @Test
    fun newConversationOpensAfterLeavingTheApp() {
        val link = InstrumentationRegistry.getArguments().getString("pairLink3")
        assumeTrue("Needs -e pairLink3 (android/scripts/e2e.sh)", link != null)
        val servers = Servers(context)
        servers.all().forEach { servers.remove(it.id) }
        Pairing.pair(context, Links.parsePairing(link!!)!!)

        var scenario = ActivityScenario.launch<MainActivity>(launcher())
        waitFor(scenario, "page", 180, "document.querySelector('textarea') && !document.body.innerText.includes('Starting Quark')")
        // A phone opens on its first screen (Home.svelte): go to the conversation, as a person taps.
        js(scenario, "(() => { const c = document.querySelector('.home .open-here'); if (c) c.click(); return true })()")
        Thread.sleep(800)
        send(scenario, "first conversation")
        val first = title(scenario)
        // A new conversation, as the person did, with a message in it.
        js(scenario, """(() => { const b = document.querySelector('button.new-chat'); if (b) { b.click(); return true }
            const tab = document.querySelector('.home .tabs button:nth-child(2)'); if (tab) { tab.click(); return false }
            document.querySelector('.chat .bar .open-drawer').click(); return false })()""")
        Thread.sleep(1000)
        js(scenario, "(() => { const tab = document.querySelector('.home .tabs button:nth-child(2)'); if (tab) tab.click(); return true })()")
        Thread.sleep(1000)
        js(scenario, "(() => { const b = document.querySelector('button.new-chat'); if (b) b.click(); return true })()")
        waitFor(scenario, "new conversation", 60, "!document.body.innerText.includes('Want me to go deeper') && document.querySelector('textarea')")
        send(scenario, "second conversation")
        val second = title(scenario)
        assertTrue("Two conversations: '$first' and '$second'", first.isNotEmpty() && second.isNotEmpty() && first != second)
        shot("0-segunda")

        val problems = mutableListOf<String>()
        fun check(way: String) {
            waitFor(scenario, "page after $way", 120, "document.querySelector('textarea') && !document.body.innerText.includes('Starting Quark')")
            Thread.sleep(3000)
            val shown = title(scenario)
            shot("$way-1-al-volver")
            if (shown != second) problems += "$way: back in the app, '$shown' is on screen instead of '$second'"
            // Through the list too: the other one and then the new one again.
            if (!openFromList(scenario, first)) problems += "$way: '$first' doesn't open from the list (${describe(scenario)})"
            val opened = openFromList(scenario, second)
            shot("$way-2-abrir-la-nueva")
            if (!opened) problems += "$way: '$second' doesn't open from the list (on screen: '${title(scenario)}'; ${describe(scenario)})"
        }

        // 1. Home, a while elsewhere, back from the launcher.
        instrumentation.uiAutomation.performGlobalAction(AccessibilityService.GLOBAL_ACTION_HOME)
        Thread.sleep(8000)
        context.startActivity(launcher())
        Thread.sleep(3000)
        check("inicio")

        // 2. Android destroys the screen in the background and makes it again from what it saved.
        scenario.moveToState(Lifecycle.State.CREATED)
        scenario.recreate()
        scenario.moveToState(Lifecycle.State.RESUMED)
        check("recreada")

        // 3. Back out of the app (the screen finishes), then the launcher icon again.
        //    Back first goes back inside the page while it has somewhere to go back to: note it.
        var presses = 0
        while (scenario.state != Lifecycle.State.DESTROYED && presses < 6) {
            scenario.onActivity { it.onBackPressedDispatcher.onBackPressed() }
            presses++
            Thread.sleep(3000)
            if (scenario.state != Lifecycle.State.DESTROYED) {
                shot("atras-0-pulsacion-$presses")
                problems += "atras: Back no. $presses stayed in the app, showing '${title(scenario)}' at ${js(scenario, "location.href")}"
            }
        }
        scenario.close()
        scenario = ActivityScenario.launch(launcher())
        check("atras")

        scenario.close()
        assertTrue(problems.joinToString("\n\n"), problems.isEmpty())
    }
}
