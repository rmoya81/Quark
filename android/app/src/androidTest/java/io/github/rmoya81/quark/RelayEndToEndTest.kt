package io.github.rmoya81.quark

import android.graphics.Bitmap
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.io.FileOutputStream
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * The app reaching `quark web` through a relay (docs/relay.md) instead of a direct address:
 * pairing with the `quark://relay` link, the page through the phone's tunnel, a message answered
 * live and a command allowed. android/scripts/e2e.sh passes the link as `-e relayLink`; the relay
 * runs on the computer and the emulator reaches it through adb reverse.
 */
@RunWith(AndroidJUnit4::class)
class RelayEndToEndTest {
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
        shot("rele-fallo-$what")
        throw AssertionError("Timed out waiting for $what. Page: ${js(scenario, "document.body ? document.body.innerText.slice(0, 1500) : ''")}\nURL: ${js(scenario, "location.href")}")
    }

    @Test
    fun pairAndChatThroughTheRelay() {
        val text = InstrumentationRegistry.getArguments().getString("relayLink")
        assumeTrue("Needs -e relayLink (android/scripts/e2e.sh)", text != null)
        val link = Links.parsePairing(text!!)
        assertNotNull("Not a relay link: $text", link?.relay)

        // 1. Pairing through the relay: the phone's tunnel checks the computer's pin.
        val servers = Servers(context)
        servers.all().forEach { servers.remove(it.id) }
        val server = Pairing.pair(context, link!!)
        assertEquals(link.relay, server.relay)
        assertTrue(server.origin, server.origin.startsWith("http://127.0.0.1:"))
        assertEquals("quark_web_token_relay", server.cookie)
        // Called by the computer's own name, not by the relay's server (127.0.0.1 here).
        val relayHost = Pairing.shortName(link.relay!!.host)
        assertTrue(server.name, server.name.endsWith(" (relay)") && !server.name.startsWith(relayHost))
        val own = server.name

        // 1b. Paired before 0.16 (called after the relay): it takes its own name when opened...
        servers.rename(server.id, "$relayHost (relay)")
        Pairing.refreshName(context, servers.get(server.id)!!)
        val renamed = System.currentTimeMillis() + 15_000
        while (servers.get(server.id)!!.name != own && System.currentTimeMillis() < renamed) Thread.sleep(200)
        assertEquals(own, servers.get(server.id)!!.name)
        // ...but a name the user gave it stays.
        servers.rename(server.id, "Work laptop")
        Pairing.refreshName(context, servers.get(server.id)!!)
        Thread.sleep(2000)
        assertEquals("Work laptop", servers.get(server.id)!!.name)
        servers.rename(server.id, own)

        // 2. A tunnel with a wrong pin (a relay showing another certificate) gets nothing.
        val wrong = Links.Relay(link.relay!!.url, link.relay!!.room, "A".repeat(43))
        val free = java.net.ServerSocket(0).use { it.localPort }
        val bad = RelayTunnel(wrong, free).apply { start() }
        val refused = runCatching { Http.request("http://127.0.0.1:${bad.port}/api/me", timeoutMs = 8000) }
        bad.stop()
        assertTrue("A wrong pin must not get an answer: $refused", refused.isFailure)
        assertTrue("Why: ${bad.lastError}", bad.lastError?.contains("isn't the one paired") == true)

        // 3. The page through the tunnel, a message answered live, a command allowed.
        val scenario = ActivityScenario.launch(MainActivity::class.java)
        waitFor(scenario, "page", 180, "document.querySelector('textarea') && !document.body.innerText.includes('Starting Quark')")
        // A phone opens on its first screen (Home.svelte): go to the conversation, as a person taps.
        js(scenario, "(() => { const c = document.querySelector('.home .open-here'); if (c) c.click(); return true })()")
        Thread.sleep(800)
        waitFor(scenario, "app bridge", 30, "window.quarkAndroid")
        shot("rele-1-pagina")
        js(scenario, """(() => { const t = document.querySelector('textarea'); t.value = 'please run the shell through the relay';
            t.dispatchEvent(new Event('input', { bubbles: true })); return true })()""")
        waitFor(scenario, "send button", 20, "!document.querySelector('button.send').disabled")
        js(scenario, "document.querySelector('button.send').click(); true")
        waitFor(scenario, "approval card", 180, "document.querySelector('.approval.pending')")
        Thread.sleep(1500) // taps in the first 600 ms of a card are ignored by design
        shot("rele-2-aprobacion")
        js(scenario, """(() => { const b = [...document.querySelectorAll('.approval.pending button.primary')]
            .find((b) => b.textContent.trim().startsWith('Allow')); b.click(); return true })()""")
        waitFor(scenario, "answer", 180, "!document.querySelector('.approval.pending') && document.body.innerText.includes('Want me to go deeper')")
        shot("rele-3-respuesta")
        scenario.close()
    }
}
