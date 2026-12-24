package io.github.rmoya81.quark

import android.Manifest
import android.content.pm.PackageManager
import android.os.Handler
import android.os.Looper
import android.webkit.JavascriptInterface
import android.webkit.PermissionRequest
import android.webkit.WebChromeClient
import android.webkit.WebView
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * The microphone inside the app's WebView, as the voice note and the spoken conversation open
 * it. On a Pixel 10 Pro it failed with "Could not start audio source" (NotReadableError): with
 * RECORD_AUDIO alone, Chromium's audio manager lists no input device; it also needs
 * MODIFY_AUDIO_SETTINGS.
 */
@RunWith(AndroidJUnit4::class)
class MicTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context = instrumentation.targetContext

    @Test
    fun theAppMayOpenTheMicrophone() {
        val info = context.packageManager.getPackageInfo(context.packageName, PackageManager.GET_PERMISSIONS)
        val asked = info.requestedPermissions?.toSet().orEmpty()
        assertTrue(Manifest.permission.RECORD_AUDIO in asked)
        assertTrue(Manifest.permission.MODIFY_AUDIO_SETTINGS in asked)
        assertEquals(
            PackageManager.PERMISSION_GRANTED,
            context.checkSelfPermission(Manifest.permission.MODIFY_AUDIO_SETTINGS),
        )
    }

    @Test
    fun aWebPageGetsTheMicrophone() {
        instrumentation.uiAutomation.grantRuntimePermission(context.packageName, Manifest.permission.RECORD_AUDIO)
        val done = CountDownLatch(1)
        var result = "no answer"
        val page = """
            <script>
            navigator.mediaDevices.getUserMedia({audio: {echoCancellation: true, noiseSuppression: true}})
              .then(s => { const n = s.getAudioTracks().length; s.getTracks().forEach(t => t.stop()); probe.done('ok ' + n); })
              .catch(e => probe.done(e.name + ': ' + e.message));
            </script>
        """.trimIndent()
        Handler(Looper.getMainLooper()).post {
            val web = WebView(context)
            web.settings.javaScriptEnabled = true
            web.addJavascriptInterface(object {
                @JavascriptInterface
                fun done(text: String) {
                    result = text
                    done.countDown()
                }
            }, "probe")
            web.webChromeClient = object : WebChromeClient() {
                override fun onPermissionRequest(request: PermissionRequest) {
                    request.grant(arrayOf(PermissionRequest.RESOURCE_AUDIO_CAPTURE))
                }
            }
            web.loadDataWithBaseURL("https://localhost/", page, "text/html", "utf-8", null)
        }
        assertTrue("getUserMedia didn't answer", done.await(30, TimeUnit.SECONDS))
        assertEquals("ok 1", result)
    }
}
