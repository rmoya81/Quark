package io.github.rmoya81.quark

import android.accessibilityservice.AccessibilityServiceInfo
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.graphics.Bitmap
import android.os.SystemClock
import android.view.InputDevice
import android.view.MotionEvent
import android.view.accessibility.AccessibilityNodeInfo
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.json.JSONArray
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.io.FileOutputStream
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * Pasting into the box where you write, the way a person does it: a long press on the box, then
 * Paste in the menu Android shows. With text copied in another app, with a message copied with
 * Quark's own Copy, and after the left column was opened and closed. Real touches (injected into
 * the screen), not page clicks. Needs `-e pairLink4` (android/scripts/e2e.sh). Screenshots in the
 * app's files/e2e/pegar-*.
 */
@RunWith(AndroidJUnit4::class)
class PasteTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context = instrumentation.targetContext
    private val shots = File(context.getExternalFilesDir(null), "e2e").apply { mkdirs() }
    private val clipboard get() = context.getSystemService(ClipboardManager::class.java)!!

    private fun shot(name: String) {
        instrumentation.waitForIdleSync()
        val bitmap = instrumentation.uiAutomation.takeScreenshot() ?: return
        FileOutputStream(File(shots, "pegar-$name.png")).use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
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

    /** The centre of what [selector] finds, in screen pixels. */
    private fun centre(scenario: ActivityScenario<MainActivity>, selector: String): Pair<Float, Float> {
        val rect = JSONArray(js(scenario, """(() => { const e = $selector; if (!e) return [];
            const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + Math.min(r.height / 2, 24), devicePixelRatio] })()"""))
        assertTrue("Nothing on screen for $selector", rect.length() == 3)
        val at = IntArray(2)
        scenario.onActivity { it.web.getLocationOnScreen(at) }
        val ratio = rect.getDouble(2)
        return Pair((at[0] + rect.getDouble(0) * ratio).toFloat(), (at[1] + rect.getDouble(1) * ratio).toFloat())
    }

    private fun touch(x: Float, y: Float, holdMs: Long) {
        val down = SystemClock.uptimeMillis()
        fun event(action: Int, time: Long) = MotionEvent.obtain(down, time, action, x, y, 0).apply { source = InputDevice.SOURCE_TOUCHSCREEN }
        instrumentation.uiAutomation.injectInputEvent(event(MotionEvent.ACTION_DOWN, down), true)
        Thread.sleep(holdMs)
        instrumentation.uiAutomation.injectInputEvent(event(MotionEvent.ACTION_UP, SystemClock.uptimeMillis()), true)
    }

    /** A tap at a fraction of the page's width and height. */
    private fun tapAt(scenario: ActivityScenario<MainActivity>, fx: Double, fy: Double) {
        val at = IntArray(2)
        var w = 0; var h = 0
        scenario.onActivity { it.web.getLocationOnScreen(at); w = it.web.width; h = it.web.height }
        touch((at[0] + w * fx).toFloat(), (at[1] + h * fy).toFloat(), 60)
        Thread.sleep(800)
    }

    /** The emulator's launcher sometimes stops answering and its dialog takes the focus: Wait. */
    private fun dismissSystemAnr() {
        repeat(3) {
            val root = instrumentation.uiAutomation.rootInActiveWindow ?: return
            if (root.findAccessibilityNodeInfosByText("isn't responding").isNullOrEmpty()) return
            var wait: AccessibilityNodeInfo? = root.findAccessibilityNodeInfosByText("Wait").firstOrNull()
            while (wait != null && !wait.isClickable) wait = wait.parent
            wait?.performAction(AccessibilityNodeInfo.ACTION_CLICK)
            Thread.sleep(1500)
        }
    }

    private fun longPress(scenario: ActivityScenario<MainActivity>, selector: String) {
        dismissSystemAnr()
        val (x, y) = centre(scenario, selector)
        touch(x, y, 1200)
        Thread.sleep(1500)
    }

    private fun tap(scenario: ActivityScenario<MainActivity>, selector: String) {
        dismissSystemAnr()
        val (x, y) = centre(scenario, selector)
        touch(x, y, 60)
        Thread.sleep(800)
    }

    /** Every text in every window on screen: the menu over the box is a window of its own. */
    private fun textsOnScreen(): List<AccessibilityNodeInfo> {
        val found = mutableListOf<AccessibilityNodeInfo>()
        fun walk(node: AccessibilityNodeInfo?) {
            if (node == null) return
            if (!node.text.isNullOrBlank() || !node.contentDescription.isNullOrBlank()) found += node
            for (i in 0 until node.childCount) walk(node.getChild(i))
        }
        instrumentation.uiAutomation.windows.forEach { walk(it.root) }
        return found
    }

    private fun label(node: AccessibilityNodeInfo) = (node.text ?: node.contentDescription).toString()

    /** The menu's items: the words next to the box's long press (Paste, Autofill, Select all…). */
    private fun menu(): List<String> {
        val wanted = setOf("Paste", "Autofill", "Select all", "Copy", "Cut", "Paste as plain text", "Share")
        return textsOnScreen().map(::label).filter { it in wanted }.distinct()
    }

    private fun clearComposer(scenario: ActivityScenario<MainActivity>) {
        js(scenario, """(() => { const t = document.querySelector('textarea'); t.value = '';
            t.dispatchEvent(new Event('input', { bubbles: true })); t.blur(); return true })()""")
        // Close a menu left from before: a tap on the empty top of the conversation.
        tapAt(scenario, 0.5, 0.2)
    }

    /** Android's clipboard preview: a system window (the copied text, Share, an X) that shows
     * for a few seconds after anything is copied, over the bottom left of the screen, which is
     * where the message box and its Paste menu are. A long press then found Paste under it, or
     * the preview took the tap: the test failed at random (seen in cases 1 and 4). */
    private fun clipboardPreview(): AccessibilityNodeInfo? {
        for (window in instrumentation.uiAutomation.windows) {
            val root = window.root ?: continue
            if (root.packageName?.toString() != "com.android.systemui") continue
            val ui = root.findAccessibilityNodeInfosByViewId("com.android.systemui:id/clipboard_ui")
            if (!ui.isNullOrEmpty()) return root
        }
        return null
    }

    /** Closes the clipboard preview (its X), or waits until it goes away by itself. */
    private fun closeClipboardPreview() {
        val until = System.currentTimeMillis() + 15_000
        while (System.currentTimeMillis() < until) {
            val root = clipboardPreview() ?: return
            root.findAccessibilityNodeInfosByViewId("com.android.systemui:id/dismiss_button")
                ?.firstOrNull()?.performAction(AccessibilityNodeInfo.ACTION_CLICK)
            Thread.sleep(700)
        }
        throw AssertionError("Android's clipboard preview is still on screen after 15 s")
    }

    /** Text copied by another app, as a person would have it: on the clipboard, with Android's
     * preview of it gone. */
    private fun copyElsewhere(label: String, text: String) {
        dismissSystemAnr()
        instrumentation.runOnMainSync { clipboard.setPrimaryClip(ClipData.newPlainText(label, text)) }
        Thread.sleep(500)
        closeClipboardPreview()
    }

    /** A long press on the box, then Paste: true when the box then holds [expected]. */
    private fun pasteInto(scenario: ActivityScenario<MainActivity>, name: String, expected: String, notes: MutableList<String>): Boolean {
        closeClipboardPreview() // Quark's own Copy shows it too
        longPress(scenario, "document.querySelector('textarea')")
        val items = menu()
        shot("$name-menu")
        val desc = clipboard.primaryClipDescription
        notes += "$name: menu $items; clipboard has a clip: ${clipboard.hasPrimaryClip()}, types: ${(0 until (desc?.mimeTypeCount ?: 0)).map { desc!!.getMimeType(it) }}"
        val paste = textsOnScreen().firstOrNull { label(it) == "Paste" } ?: return false
        var target: AccessibilityNodeInfo? = paste
        while (target != null && !target.isClickable) target = target.parent
        (target ?: paste).performAction(AccessibilityNodeInfo.ACTION_CLICK)
        Thread.sleep(1500)
        shot("$name-pegado")
        val value = js(scenario, "document.querySelector('textarea').value").trim('"')
        notes += "$name: box after Paste: '$value'"
        return value.contains(expected)
    }

    private fun launcher() = context.packageManager.getLaunchIntentForPackage(context.packageName)!!
        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED)

    @Test
    fun longPressOnTheBoxOffersPaste() {
        val link = InstrumentationRegistry.getArguments().getString("pairLink4")
        assumeTrue("Needs -e pairLink4 (android/scripts/e2e.sh)", link != null)
        val servers = Servers(context)
        servers.all().forEach { servers.remove(it.id) }
        Pairing.pair(context, Links.parsePairing(link!!)!!)
        instrumentation.uiAutomation.serviceInfo = instrumentation.uiAutomation.serviceInfo.apply {
            flags = flags or AccessibilityServiceInfo.FLAG_RETRIEVE_INTERACTIVE_WINDOWS
        }

        val scenario = ActivityScenario.launch<MainActivity>(launcher())
        waitFor(scenario, "page", 180, "document.querySelector('textarea') && !document.body.innerText.includes('Starting Quark')")
        // A phone opens on its first screen (Home.svelte): go to the conversation, as a person taps.
        js(scenario, "(() => { const c = document.querySelector('.home .open-here'); if (c) c.click(); return true })()")
        Thread.sleep(800)
        Thread.sleep(2000)
        val notes = mutableListOf<String>()
        val failed = mutableListOf<String>()
        notes += "page: ${js(scenario, "location.origin + ' secure=' + isSecureContext + ' clipboard=' + !!(navigator.clipboard && navigator.clipboard.writeText)")}"
        js(scenario, "window.__rejections = []; addEventListener('unhandledrejection', (e) => __rejections.push(String(e.reason))); true")

        // 0. Nothing copied: what the menu offers then (Android shows no Paste).
        instrumentation.runOnMainSync { clipboard.clearPrimaryClip() }
        longPress(scenario, "document.querySelector('textarea')")
        notes += "0-nada: menu ${menu()}"
        shot("0-nada-menu")
        clearComposer(scenario)

        // 1. Text copied in another app.
        copyElsewhere("other app", "copied elsewhere")
        if (!pasteInto(scenario, "1-otra-app", "copied elsewhere", notes)) failed += "1 (text from another app)"
        clearComposer(scenario)

        // 2. A message of the conversation copied with Quark's own Copy (long press on it, Copy).
        js(scenario, """(() => { const t = document.querySelector('textarea'); t.value = 'message to copy';
            t.dispatchEvent(new Event('input', { bubbles: true })); return true })()""")
        waitFor(scenario, "send button", 20, "!document.querySelector('button.send').disabled")
        js(scenario, "document.querySelector('button.send').click(); true")
        waitFor(scenario, "answer", 180, "document.body.innerText.includes('Want me to go deeper') && !document.querySelector('button.send.stop')")
        copyElsewhere("old", "old text")
        js(scenario, "[...document.querySelectorAll('.user .utext')].at(-1).scrollIntoView({ block: 'center' }); true")
        Thread.sleep(1500)
        // A phone shows the message's actions after a long press on it; a screen with a precise
        // pointer (as the emulator reports) keeps a Copy icon under it.
        val copyButton = "[...document.querySelectorAll('.user-actions button[title=\"Copy\"]')].at(-1)"
        if (!holds(scenario, copyButton)) longPress(scenario, "[...document.querySelectorAll('.user .utext')].at(-1)")
        val labelled = "[...document.querySelectorAll('.user-actions.labelled button')].findLast((b) => b.textContent.includes('Copy'))"
        val button = if (holds(scenario, copyButton)) copyButton else labelled
        shot("2-acciones")
        var copied = ""
        if (holds(scenario, button)) {
            tap(scenario, button)
            instrumentation.runOnMainSync { copied = clipboard.primaryClip?.getItemAt(0)?.coerceToText(context)?.toString() ?: "" }
            notes += "2: clipboard after Quark's Copy: '$copied' (by ${js(scenario, "document.documentElement.dataset.copiedBy || 'nothing'")}); page errors: ${js(scenario, "JSON.stringify(window.__rejections)")}"
        } else notes += "2: no Copy button for the message"
        if (copied != "message to copy") failed += "2 (Quark's Copy on a message didn't copy)"
        clearComposer(scenario)
        if (!pasteInto(scenario, "2-copiar-de-quark", "message to copy", notes)) failed += "2 (copied with Quark's Copy)"
        clearComposer(scenario)

        // 2b. A code block's own Copy button (a real tap).
        copyElsewhere("old", "old text")
        js(scenario, "document.querySelector('[data-copy]').scrollIntoView({ block: 'center' }); true")
        Thread.sleep(1500)
        tap(scenario, "document.querySelector('[data-copy]')")
        var code = ""
        instrumentation.runOnMainSync { code = clipboard.primaryClip?.getItemAt(0)?.coerceToText(context)?.toString() ?: "" }
        notes += "2b: clipboard after a code block's Copy: '${code.take(60)}' (by ${js(scenario, "document.documentElement.dataset.copiedBy || 'nothing'")}); page errors: ${js(scenario, "JSON.stringify(window.__rejections)")}"
        if (!code.contains("build_agent")) failed += "2b (a code block's Copy didn't copy)"
        clearComposer(scenario)

        // 3. After the left column was opened and closed (it clears a selection on the way).
        copyElsewhere("other app", "after the drawer")
        // Off to the first screen and back (it clears a selection on the way).
        js(scenario, "document.querySelector('.chat .bar .open-drawer').click(); true")
        Thread.sleep(1500)
        js(scenario, "document.querySelector('.home .open-here').click(); true")
        Thread.sleep(1000)
        shot("3-columna-cerrada")
        if (!pasteInto(scenario, "3-tras-columna", "after the drawer", notes)) failed += "3 (after opening the left column)"
        clearComposer(scenario)

        // 4. The box already has text in it.
        js(scenario, """(() => { const t = document.querySelector('textarea'); t.value = 'hello there';
            t.dispatchEvent(new Event('input', { bubbles: true })); return true })()""")
        copyElsewhere("other app", "more text")
        if (!pasteInto(scenario, "4-con-texto", "more text", notes)) failed += "4 (box with text)"

        File(shots, "pegar-notas.txt").writeText(notes.joinToString("\n"))
        android.util.Log.i("PasteTest", notes.joinToString("\n"))
        scenario.close()
        assertTrue("Paste failed in: $failed\n${notes.joinToString("\n")}", failed.isEmpty())
    }
}
