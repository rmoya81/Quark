package io.github.rmoya81.quark

import android.accessibilityservice.AccessibilityService
import android.app.Notification
import android.app.NotificationManager
import android.content.Intent
import android.graphics.Bitmap
import android.os.Build
import android.view.accessibility.AccessibilityNodeInfo
import androidx.core.content.pm.ShortcutManagerCompat
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * The app against a real `quark web` (with a scripted model), on an emulator: pairing, the
 * computer's page inside the app, a message answered live, a command allowed from the phone,
 * the page reporting itself hidden when the app goes to the background (push notices depend on
 * it), Deny from a notice's button, the home screen widget's text, a second computer and the quick
 * switch between them, the launcher shortcuts and Share → Quark. Run by .github/workflows/android.yml through android/scripts/e2e.sh,
 * which passes two pairing links as `-e pairLink` and `-e pairLink2`. Screenshots go to the app's files/e2e.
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

    /** Clicks a button of the page's left column, opening it first on a phone (it's a drawer there). */
    private fun clickInSidebar(scenario: ActivityScenario<MainActivity>, selector: String) {
        val code = """(() => { const b = document.querySelector('$selector'); if (b && !b.disabled) { b.click(); return true }
            const tab = document.querySelector('.home .tabs button:nth-child(2)'); if (tab) { tab.click(); return false } const back = document.querySelector('.chat .bar .open-drawer'); if (back) back.click(); return false })()"""
        val until = System.currentTimeMillis() + 30_000L
        while (System.currentTimeMillis() < until) {
            if (js(scenario, code) == "true") return
            Thread.sleep(1000)
        }
        shot("fallo-columna")
        throw AssertionError("No button $selector in the page's left column")
    }

    /** Closes the notification shade (the accessibility action alone doesn't, on some images). */
    private fun collapseShade() {
        if (Build.VERSION.SDK_INT >= 31) {
            instrumentation.uiAutomation.performGlobalAction(AccessibilityService.GLOBAL_ACTION_DISMISS_NOTIFICATION_SHADE)
        }
        instrumentation.uiAutomation.executeShellCommand("cmd statusbar collapse").close()
        Thread.sleep(1500)
    }

    /** Taps what shows [text] on screen (a dialog's item), through accessibility. */
    /**
     * The emulator's launcher sometimes stops answering ("Pixel Launcher isn't responding") and
     * its dialog covers the app: say Wait, as a person would. Not the app's fault.
     */
    private fun dismissSystemAnr() {
        val root = instrumentation.uiAutomation.rootInActiveWindow ?: return
        if (root.findAccessibilityNodeInfosByText("isn't responding").isNullOrEmpty()) return
        var wait: AccessibilityNodeInfo? = root.findAccessibilityNodeInfosByText("Wait").firstOrNull()
        while (wait != null && !wait.isClickable) wait = wait.parent
        wait?.performAction(AccessibilityNodeInfo.ACTION_CLICK)
        Thread.sleep(1000)
    }

    private fun tapText(text: String, seconds: Int = 20) {
        val until = System.currentTimeMillis() + seconds * 1000L
        while (System.currentTimeMillis() < until) {
            dismissSystemAnr()
            var node: AccessibilityNodeInfo? = instrumentation.uiAutomation.rootInActiveWindow
                ?.findAccessibilityNodeInfosByText(text)?.firstOrNull()
            while (node != null && !node.isClickable) node = node.parent
            if (node != null && node.performAction(AccessibilityNodeInfo.ACTION_CLICK)) return
            Thread.sleep(500)
        }
        shot("fallo-tocar")
        throw AssertionError("Nothing to tap that says $text")
    }

    private fun notices(): List<android.service.notification.StatusBarNotification> =
        context.getSystemService(NotificationManager::class.java).activeNotifications.toList()

    @Test
    fun pairChatApproveBackgroundShare() {
        val link = InstrumentationRegistry.getArguments().getString("pairLink")
        assumeTrue("Needs -e pairLink (android/scripts/e2e.sh)", link != null)

        // 1. Pairing, as the QR does.
        val servers = Servers(context)
        servers.all().forEach { servers.remove(it.id) }
        context.getSharedPreferences("settings_screen", android.content.Context.MODE_PRIVATE).edit().clear().commit()
        ActivityScenario.launch(SettingsActivity::class.java).use {
            Thread.sleep(2500)
            shot("0a-intro-1")
            tapText(context.getString(R.string.intro_next))
            Thread.sleep(800)
            shot("0b-intro-2")
            tapText(context.getString(R.string.intro_skip))
            Thread.sleep(800)
            shot("0c-bienvenida")
        }
        val server = Pairing.pair(context, Links.parsePairing(link!!)!!)
        assertTrue(server.cookie.startsWith("quark_web_token"))
        assertEquals(link.substringBefore("/?"), server.origin)

        // 2. The computer's page inside the app, signed in with the phone's key.
        val scenario = ActivityScenario.launch(MainActivity::class.java)
        waitFor(scenario, "page", 180, "document.querySelector('textarea') && !document.body.innerText.includes('Starting Quark')")
        // A phone opens on its first screen (Home.svelte): go to the conversation, as a person taps.
        js(scenario, "(() => { const c = document.querySelector('.home .open-here'); if (c) c.click(); return true })()")
        Thread.sleep(800)
        waitFor(scenario, "app bridge", 30, "window.quarkAndroid")
        shot("1-pagina-del-pc")

        // Notices turn on by themselves, with nothing else installed: the built-in distributor
        // registers with Google Play services and the computer gets an fcm.googleapis.com endpoint.
        // Play services may refuse at first and the app tries again (15 s, 30 s, 1 min…).
        val pushBy = System.currentTimeMillis() + 300_000
        while (System.currentTimeMillis() < pushBy && Push.state(context, server) != Push.State.ON) {
            Thread.sleep(1000)
        }
        val endpoint = context.getSharedPreferences("push", 0).getString("endpoint.${server.id}", "")!!
        assertEquals("Notices: ${Push.state(context, server)} ${Push.detail(context, server)}", Push.State.ON, Push.state(context, server))
        assertTrue("Endpoint: $endpoint", endpoint.startsWith("https://fcm.googleapis.com/"))
        assertTrue(Push.usingBuiltIn(context))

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

        // 5. A second request, in a new conversation, denied from the phone's notice without
        //    opening it. The notice is the one Web Push brings (no push server on the emulator,
        //    so it's handed to the app as UnifiedPush would), with the ids the computer gives.
        assertEquals(listOf("server-${server.id}"), ShortcutManagerCompat.getDynamicShortcuts(context).map { it.id })
        clickInSidebar(scenario, "button.new-chat")
        waitFor(scenario, "new conversation", 60, "!document.body.innerText.includes('Want me to go deeper') && document.querySelector('textarea')")
        js(scenario, """(() => { const t = document.querySelector('textarea'); t.value = 'please run the shell';
            t.dispatchEvent(new Event('input', { bubbles: true })); return true })()""")
        waitFor(scenario, "send button 2", 20, "!document.querySelector('button.send').disabled")
        js(scenario, "document.querySelector('button.send').click(); true")
        waitFor(scenario, "approval card 2", 180, "document.querySelector('.approval.pending')")
        val key = Servers(context).key(server)!!
        val cores = JSONObject(Http.request("${server.origin}/api/cores", bearer = key).body).getJSONArray("cores")
        val waiting = (0 until cores.length()).map { cores.getJSONObject(it) }.first { !it.isNull("waiting") }

        //    The widget's text says it too.
        Widget.collect(context)
        val (widgetText, widgetOpens) = Widget.lines(context)
        val oneWaits = context.resources.getQuantityString(R.plurals.widget_waiting, 1, 1)
        assertTrue("Widget: $widgetText", widgetText.contains(oneWaits))
        assertEquals(server.id, widgetOpens)

        val notice = JSONObject().put("title", "Quark needs your OK").put("body", "run_shell: git status --short")
            .put("url", "/").put("tag", "e2e-approval").put("urgent", true)
            .put("core", waiting.getString("core")).put("approval", waiting.getString("waiting"))
        Push.show(context, server.id, notice.toString().toByteArray())
        instrumentation.uiAutomation.performGlobalAction(AccessibilityService.GLOBAL_ACTION_NOTIFICATIONS)
        Thread.sleep(2500)
        shot("5-aviso-con-denegar")
        val deny = notices().firstNotNullOf { n -> n.notification.actions?.firstOrNull { it.title == context.getString(R.string.notice_deny) } }
        deny.actionIntent.send()
        val denied = context.getString(R.string.notice_denied)
        val until = System.currentTimeMillis() + 30_000
        while (System.currentTimeMillis() < until &&
            notices().none { it.notification.extras.getCharSequence(Notification.EXTRA_TEXT)?.toString() == denied }) {
            Thread.sleep(500)
        }
        Thread.sleep(1500)
        shot("6-aviso-denegado")
        assertTrue("The notice didn't say $denied", notices().any { it.notification.extras.getCharSequence(Notification.EXTRA_TEXT)?.toString() == denied })
        collapseShade()
        waitFor(scenario, "card denied", 60, "!document.querySelector('.approval.pending') && document.body.innerText.includes('rejected by user')")
        shot("7-denegado-en-la-pagina")

        // 6. A second computer (the same `quark web` reached by another address), and the quick
        //    switch: the phone button of the page lists both; picking the other one opens it.
        val link2 = InstrumentationRegistry.getArguments().getString("pairLink2")!!
        val second = Pairing.pair(context, Links.parsePairing(link2)!!)
        assertTrue(second.origin != server.origin)
        assertEquals(2, ShortcutManagerCompat.getDynamicShortcuts(context).size)
        collapseShade()
        clickInSidebar(scenario, "button[aria-label=\"Phone app settings\"]")
        Thread.sleep(1500)
        shot("8-elegir-ordenador")
        tapText(second.name)
        waitFor(scenario, "second computer", 180, "location.origin === '${second.origin}' && document.querySelector('textarea') && !document.body.innerText.includes('Starting Quark')")
        // A phone opens on its first screen (Home.svelte): go to the conversation, as a person taps.
        js(scenario, "(() => { const c = document.querySelector('.home .open-here'); if (c) c.click(); return true })()")
        Thread.sleep(800)
        waitFor(scenario, "app bridge 2", 30, "window.quarkAndroid")
        assertEquals(second.id, Servers(context).currentId)
        shot("9-segundo-ordenador")

        // 7. The app goes to the background: the page must say it's hidden, or the computer
        //    would never send a notice (it only sends them when no screen shows the conversation).
        js(scenario, "window.__vis = []; document.addEventListener('visibilitychange', () => window.__vis.push(document.visibilityState)); true")
        instrumentation.uiAutomation.performGlobalAction(AccessibilityService.GLOBAL_ACTION_HOME)
        Thread.sleep(6000)
        val whileAway = js(scenario, "JSON.stringify(window.__vis)")
        assertTrue("The page didn't report itself hidden in the background: $whileAway", whileAway.contains("hidden"))

        // 8. A real notice, through Google's push service: with the page hidden, a message sent
        //    to the same conversation from elsewhere (as Telegram or the terminal would) ends,
        //    and the computer pushes "finished" to this phone.
        val running = JSONObject(Http.request("${server.origin}/api/cores", bearer = key).body).getJSONArray("cores")
        val core = (0 until running.length()).map { running.getJSONObject(it) }.first { it.optBoolean("running") }.getString("core")
        assertTrue(Http.request("${server.origin}/api/attach?client=e2e", "POST", JSONObject().put("core", core).toString(), key).ok)
        val send = JSONObject().put("id", 1).put("method", "send").put("params", JSONObject().put("text", "hello again"))
        assertTrue(Http.request("${server.origin}/api/send?client=e2e", "POST", send.toString(), key).ok)
        val notices = context.getSystemService(NotificationManager::class.java)
        val noticeBy = System.currentTimeMillis() + 120_000
        fun finished() = notices.activeNotifications.any {
            it.notification.extras.getCharSequence(android.app.Notification.EXTRA_TITLE)?.toString() == "Quark finished"
        }
        while (System.currentTimeMillis() < noticeBy && !finished()) Thread.sleep(1000)
        instrumentation.uiAutomation.performGlobalAction(AccessibilityService.GLOBAL_ACTION_NOTIFICATIONS)
        Thread.sleep(2500)
        shot("10-aviso-por-google")
        collapseShade()
        assertTrue("No notice arrived through Google's push service", finished())
        Http.request("${server.origin}/api/stop?client=e2e", "POST", "", key)

        // 9. Share → Quark: text from another app lands in the composer of the page as it is
        //    (not reloaded: what was on screen stays).
        js(scenario, "window.__same = 'yes'; true")
        val share = Intent(Intent.ACTION_SEND).setClass(context, MainActivity::class.java)
            .setType("text/plain").putExtra(Intent.EXTRA_TEXT, "Compartido desde otra app")
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        context.startActivity(share)
        waitFor(scenario, "shared text", 120, "document.querySelector('textarea') && document.querySelector('textarea').value.includes('Compartido desde otra app')")
        assertEquals("\"yes\"", js(scenario, "window.__same || 'reloaded'"))
        Thread.sleep(1000)
        shot("11-compartido")
        // The share came as a new intent to the same activity: ActivityScenario has lost track
        // of its state, so the activity is finished directly instead of scenario.close().
        scenario.onActivity { it.finish() }

        // 10. The app's own screen with two computers: the list by name, then this phone's
        //     settings. Last, because a second scenario takes the page's activity away.
        ActivityScenario.launch(SettingsActivity::class.java).use {
            Thread.sleep(2500)
            shot("12-ordenadores-y-ajustes")
        }
    }
}
