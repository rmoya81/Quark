package io.github.rmoya81.quark

import android.graphics.Bitmap
import android.view.accessibility.AccessibilityNodeInfo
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
 * While Quark thinks and answers, the conversation keeps the latest line in view by itself: with
 * nobody touching it, after a tap on the text, and after scrolling up and back down with the
 * finger (a real swipe with its fling, through `input swipe`). The "Thinking" box, which scrolls
 * on its own, keeps its own latest line in view too. Text at 130 % as on Rubén's phone.
 * The scripted model thinks and answers slowly for messages with "long" in them.
 * Needs `-e pairLink6` (android/scripts/e2e.sh). Samples and screenshots in files/e2e/desplazar-*.
 */
@RunWith(AndroidJUnit4::class)
class ScrollFollowTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context = instrumentation.targetContext
    private val shots = File(context.getExternalFilesDir(null), "e2e").apply { mkdirs() }
    private val log = StringBuilder()

    private fun shell(command: String) {
        instrumentation.uiAutomation.executeShellCommand(command).close()
    }

    /** The emulator's launcher sometimes stops answering and its dialog covers the app: Wait. */
    private fun dismissSystemAnr() {
        val root = instrumentation.uiAutomation.rootInActiveWindow ?: return
        if (root.findAccessibilityNodeInfosByText("isn't responding").isNullOrEmpty()) return
        var wait: AccessibilityNodeInfo? = root.findAccessibilityNodeInfosByText("Wait").firstOrNull()
        while (wait != null && !wait.isClickable) wait = wait.parent
        wait?.performAction(AccessibilityNodeInfo.ACTION_CLICK)
        Thread.sleep(1000)
    }

    private fun shot(name: String) {
        val bitmap = instrumentation.uiAutomation.takeScreenshot() ?: return
        FileOutputStream(File(shots, "desplazar-$name.png")).use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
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
            Thread.sleep(500)
        }
        shot("fallo-$what")
        throw AssertionError("Timed out waiting for $what.\n${describe(scenario)}\n$log")
    }

    /** What's on screen and what the computer's cores are doing, for a failure's message. */
    private fun describe(scenario: ActivityScenario<MainActivity>): String {
        val text = js(scenario, "document.body ? document.body.innerText.slice(0, 800) : ''")
        val requests = js(scenario, "JSON.stringify(performance.getEntriesByType('resource').filter((e) => e.name.includes('/api/')).slice(-25).map((e) => [e.name.replace(location.origin, ''), Math.round(e.startTime), Math.round(e.duration), e.responseStatus]))")
        val toasts = js(scenario, "JSON.stringify([...document.querySelectorAll('.toast')].map((t) => t.textContent))")
        val cores = js(scenario, "(() => { try { const x = new XMLHttpRequest(); x.open('GET', '/api/cores', false); x.send(); return x.status + ' ' + x.responseText.slice(0, 2000) } catch (e) { return String(e) } })()")
        return "URL: ${js(scenario, "location.href")}\nToasts: $toasts\nPage: $text\nAPI requests: $requests\nCores: $cores"
    }

    /** One look at the screen: how far the conversation is from its end, the same for the last
     * "Thinking" box, whether the jump-to-latest button shows, and whether Quark is busy. */
    private class Sample(val gap: Int, val thinkGap: Int, val thinkScrolls: Boolean, val jump: Boolean, val busy: Boolean, val phase: String)

    private fun sample(scenario: ActivityScenario<MainActivity>): Sample? {
        val raw = js(scenario, """(() => { const s = document.querySelector('.chat .scroller');
            if (!s) return '';
            const boxes = document.querySelectorAll('.reasoning-text'); const r = boxes[boxes.length - 1];
            const visible = r && r.offsetParent !== null;
            return [Math.round(s.scrollHeight - s.scrollTop - s.clientHeight),
              visible ? Math.round(r.scrollHeight - r.scrollTop - r.clientHeight) : -1,
              visible && r.scrollHeight > r.clientHeight + 4 ? 1 : 0,
              document.querySelector('button.jump') ? 1 : 0,
              document.querySelector('button.send.stop') ? 1 : 0,
              document.querySelector('.md') && [...document.querySelectorAll('.md')].pop().textContent.length > 20 ? 'answer' : 'thinking'].join(',') })()""")
            .trim('"')
        val parts = raw.split(",")
        if (parts.size < 6) return null
        return Sample(parts[0].toInt(), parts[1].toInt(), parts[2] == "1", parts[3] == "1", parts[4] == "1", parts[5])
    }

    /** Looks every half second for [seconds] (or until the answer ends), running [during] once at [atSecond]. */
    private fun watch(scenario: ActivityScenario<MainActivity>, name: String, seconds: Int, atSecond: Int = -1, during: (() -> Unit)? = null): List<Sample> {
        val samples = mutableListOf<Sample>()
        val start = System.currentTimeMillis()
        var done = false
        while (System.currentTimeMillis() - start < seconds * 1000L) {
            if (!done && during != null && System.currentTimeMillis() - start >= atSecond * 1000L) {
                log.append("  [$name] ${(System.currentTimeMillis() - start) / 1000}s: action\n")
                dismissSystemAnr()
                during()
                done = true
            }
            val s = sample(scenario) ?: continue
            samples += s
            log.append("  [$name] ${(System.currentTimeMillis() - start) / 100 / 10.0}s ${s.phase} gap=${s.gap} think=${s.thinkGap}${if (s.thinkScrolls) "(scrolls)" else ""} jump=${s.jump} busy=${s.busy}\n")
            if (!s.busy && samples.size > 4) break
            Thread.sleep(500)
        }
        return samples
    }

    private fun send(scenario: ActivityScenario<MainActivity>, text: String) {
        js(scenario, """(() => { const t = document.querySelector('textarea'); t.value = '$text';
            t.dispatchEvent(new Event('input', { bubbles: true })); return true })()""")
        waitFor(scenario, "send button", 20, "!document.querySelector('button.send').disabled")
        js(scenario, "document.querySelector('button.send').click(); true")
        waitFor(scenario, "the answer to start", 60, "document.querySelector('button.send.stop')")
    }

    private fun waitIdle(scenario: ActivityScenario<MainActivity>) =
        waitFor(scenario, "the answer to end", 180, "!document.querySelector('button.send.stop')")

    @Test
    fun followsTheLatestWhileAnswering() {
        val link = InstrumentationRegistry.getArguments().getString("pairLink6")
        assumeTrue("Needs -e pairLink6 (android/scripts/e2e.sh)", link != null)
        val servers = Servers(context)
        servers.all().forEach { servers.remove(it.id) }
        Pairing.pair(context, Links.parsePairing(link!!)!!)
        shell("settings put system font_scale 1.3")
        val problems = mutableListOf<String>()
        try {
            val scenario = ActivityScenario.launch(MainActivity::class.java)
            waitFor(scenario, "page", 180, "document.querySelector('textarea') && !document.body.innerText.includes('Starting Quark')")
            // A phone opens on its first screen (Home.svelte): go to the conversation, as a person taps.
            js(scenario, "(() => { const c = document.querySelector('.home .open-here'); if (c) c.click(); return true })()")
            Thread.sleep(800)

            // 1. Nobody touches anything: thinking, then the answer.
            send(scenario, "long one")
            log.append("1. untouched\n")
            val one = watch(scenario, "1", 90)
            shot("1-fin")
            val thinking = one.filter { it.phase == "thinking" && it.thinkScrolls }
            if (thinking.size >= 3 && thinking.count { it.thinkGap <= 40 } < thinking.size * 0.8)
                problems += "1: the Thinking box didn't keep its latest line in view"
            val answering = one.filter { it.busy }.drop(2)
            if (answering.count { it.gap <= 120 } < answering.size * 0.8) problems += "1: the conversation didn't follow while untouched"
            waitIdle(scenario)

            // 2. A tap on the text while it answers (a finger resting on it).
            send(scenario, "long two")
            log.append("2. tap during the answer\n")
            val two = watch(scenario, "2", 90, atSecond = 16) { shell("input tap 540 1300") }
            shot("2-fin")
            val afterTap = two.filter { it.busy }.takeLast(10)
            if (afterTap.count { it.gap <= 120 } < afterTap.size * 0.8) problems += "2: after a tap the conversation stopped following"
            waitIdle(scenario)

            // 3. Swipe up to read, then back down to the end with a fling: it follows again.
            send(scenario, "long three")
            // The keyboard down first (sending leaves it up), so the swipes land on the conversation.
            js(scenario, "document.activeElement && document.activeElement.blur(); true")
            Thread.sleep(1500)
            shot("3-sin-teclado")
            log.append("3. swipe up, then back down\n")
            val three = mutableListOf<Sample>()
            three += watch(scenario, "3a", 16, atSecond = 14) { shell("input swipe 540 700 540 1500 400") }
            val up = sample(scenario)
            if (up == null || up.gap < 200 || !up.jump) problems += "3: a swipe up didn't leave the latest (gap ${up?.gap}, jump ${up?.jump})"
            Thread.sleep(2000)
            val still = sample(scenario)
            if (still != null && still.gap < 200) problems += "3: after a swipe up it went back down by itself (gap ${still.gap})"
            shot("3-arriba")
            // A slow emulator sometimes drops part of a fling: swipe again until the end is really
            // reached (a person keeps swiping too), at most six times.
            three += watch(scenario, "3b", 60, atSecond = 1) {
                for (swipe in 1..6) {
                    shell("input swipe 540 1600 540 400 120")
                    Thread.sleep(600)
                    val now = sample(scenario)
                    log.append("  [3b] swipe $swipe: gap ${now?.gap}\n")
                    if (now != null && now.gap <= 120) break
                }
            }
            shot("3-fin")
            val back = three.filter { it.busy }.takeLast(8)
            if (back.count { it.gap <= 120 } < back.size * 0.8) problems += "3: back at the end by swiping, it didn't follow again"
            waitIdle(scenario)
            scenario.close()
        } finally {
            shell("settings put system font_scale 1.0")
            File(shots, "desplazar-muestras.txt").writeText(log.toString())
        }
        assertTrue(problems.joinToString("\n") + "\n\n" + log, problems.isEmpty())
    }
}
