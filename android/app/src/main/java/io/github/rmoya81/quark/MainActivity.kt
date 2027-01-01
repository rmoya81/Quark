package io.github.rmoya81.quark

import android.Manifest
import android.annotation.SuppressLint
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.net.Uri
import android.os.Bundle
import android.view.View
import android.webkit.CookieManager
import android.webkit.PermissionRequest
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.TextView
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import org.json.JSONObject

/**
 * The remote control: the interface of the paired computer's `quark web`, the same one its
 * browser shows, in a WebView signed in with this phone's device key. Nothing of the agent runs
 * here; the conversation, its tools and its files stay on the computer.
 *
 * Around the page the app adds what a browser tab can't do: the key kept in the Keystore,
 * notices through UnifiedPush, updates of the app itself, sharing into Quark, and a native
 * screen when the computer can't be reached.
 */
class MainActivity : ComponentActivity() {
    /** The page (the device test in androidTest drives it). */
    internal lateinit var web: WebView
    private lateinit var servers: Servers
    private var server: Server? = null
    private var mainFrameFailed = false
    private var fileCallback: ValueCallback<Array<Uri>>? = null
    private var pendingPermission: PermissionRequest? = null
    private var shared: Shared? = null

    private val pickFiles = registerForActivityResult(ActivityResultContracts.GetMultipleContents()) { uris ->
        fileCallback?.onReceiveValue(uris.toTypedArray())
        fileCallback = null
    }

    private val askMic = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        val request = pendingPermission ?: return@registerForActivityResult
        pendingPermission = null
        if (granted) request.grant(arrayOf(PermissionRequest.RESOURCE_AUDIO_CAPTURE)) else request.deny()
    }

    private val askNotices = registerForActivityResult(ActivityResultContracts.RequestPermission()) { }

    @SuppressLint("SetJavaScriptEnabled")
    override fun attachBaseContext(base: android.content.Context) = super.attachBaseContext(Look.wrap(base))

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        servers = Servers(this)
        enableEdgeToEdge()
        setContentView(R.layout.activity_main)
        val root = findViewById<View>(R.id.root)
        ViewCompat.setOnApplyWindowInsetsListener(root) { view, insets ->
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
            val ime = insets.getInsets(WindowInsetsCompat.Type.ime())
            view.setPadding(bars.left, bars.top, bars.right, maxOf(bars.bottom, ime.bottom))
            WindowInsetsCompat.CONSUMED
        }

        newWebView()

        findViewById<Button>(R.id.problem_retry).setOnClickListener { reload() }
        findViewById<Button>(R.id.problem_settings).setOnClickListener { chooseComputer() }
        findViewById<Button>(R.id.problem_tailscale).setOnClickListener { openTailscale() }
        findViewById<Button>(R.id.update_now).setOnClickListener { Updater.install(this) }
        findViewById<Button>(R.id.update_later).setOnClickListener {
            Updater.snooze(this)
            showUpdate(null)
        }

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (web.canGoBack()) web.goBack() else finish()
            }
        })

        if (android.os.Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED &&
            servers.current() != null
        ) {
            askNotices.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
        // A screen Android remade loads the page once, afresh: the page itself comes back to the
        // conversation it showed. (Restoring the WebView's saved state on top loaded it twice and
        // left a step in its history, so the first Back reloaded the page instead of leaving.)
        handle(intent, fresh = savedInstanceState == null)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handle(intent, fresh = true)
    }

    override fun onResume() {
        super.onResume()
        web.onResume()
        // Paired or forgotten in the settings screen meanwhile.
        if (servers.current()?.id != server?.id) handle(Intent(), fresh = true)
        Updater.check(this) { update -> showUpdate(update) }
    }

    override fun onPause() {
        web.onPause()
        super.onPause()
    }

    override fun onStop() {
        super.onStop()
        Widget.refresh(this) // what you answered or started shows on the home screen
    }

    /**
     * The screen is gone (Back out of the app, or Android remade it in the background): its page
     * must go too. A WebView nobody destroys keeps running in the app's process with its live
     * connections to the computer, so the conversation it showed stays held by its old core and
     * the next screen's page can run out of connections (6 per computer over http) and hang when
     * it opens that conversation.
     */
    override fun onDestroy() {
        (web.parent as? android.view.ViewGroup)?.removeView(web)
        web.stopLoading()
        web.loadUrl("about:blank")
        web.destroy()
        super.onDestroy()
    }

    /** The WebView, made at start and again after its renderer process died. */
    @SuppressLint("SetJavaScriptEnabled")
    private fun newWebView() {
        web = WebView(this)
        web.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            allowFileAccess = false
            allowContentAccess = false
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
            mediaPlaybackRequiresUserGesture = true
            setSupportMultipleWindows(false)
            // QuarkMic/1: this build can open the microphone (MODIFY_AUDIO_SETTINGS), so the page
            // stops telling a "Could not start audio source" to update the app (desktop/src/lib/mic.js).
            userAgentString = "$userAgentString QuarkAndroid/${BuildConfig.VERSION_NAME} QuarkMic/1"
        }
        if (WebViewFeature.isFeatureSupported(WebViewFeature.SAFE_BROWSING_ENABLE)) {
            androidx.webkit.WebSettingsCompat.setSafeBrowsingEnabled(web.settings, false) // a computer of yours, not the web
        }
        WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG)
        web.webViewClient = Client()
        web.webChromeClient = Chrome()
        findViewById<android.widget.FrameLayout>(R.id.stage).addView(web, 0, android.widget.FrameLayout.LayoutParams(-1, -1))
        bridgeAttached = false
        server?.let { attachBridge(it) }
    }

    /** Opens the computer (and conversation) a notice, a share or the launcher asks for. */
    private fun handle(intent: Intent, fresh: Boolean) {
        // A relay's pairing link opened by the camera app or a chat (quark://relay?...) comes as the data.
        intent.dataString?.takeIf { it.startsWith(Links.RELAY_PREFIX) && Links.parsePairing(it) != null }?.let { link ->
            startActivity(Intent(this, SettingsActivity::class.java).putExtra(SettingsActivity.EXTRA_LINK, link))
            if (servers.current() == null) finish()
            return
        }
        // A notice, the widget or a shortcut of another computer switches to it, and it stays the
        // one the app opens on: say so, or its conversations look gone from the other one's list.
        intent.getStringExtra(EXTRA_SERVER)?.let { id ->
            val other = servers.get(id)
            if (other != null && id != servers.currentId) {
                servers.currentId = id
                if (servers.all().size > 1) {
                    Toast.makeText(this, getString(R.string.now_on_computer, other.name), Toast.LENGTH_LONG).show()
                }
            }
        }
        val target = servers.current()
        if (target == null) {
            val link = intent.getStringExtra(Intent.EXTRA_TEXT)?.takeIf { Links.parsePairing(it) != null }
            startActivity(Intent(this, SettingsActivity::class.java).putExtra(SettingsActivity.EXTRA_LINK, link))
            finish()
            return
        }
        // A pairing link shared from another app (a chat, the camera) goes to pairing.
        intent.getStringExtra(Intent.EXTRA_TEXT)?.takeIf { Links.parsePairing(it) != null }?.let { link ->
            startActivity(Intent(this, SettingsActivity::class.java).putExtra(SettingsActivity.EXTRA_LINK, link))
            return
        }
        Shared.from(intent)?.let { shared = it }
        val changed = target.id != server?.id
        server = target
        if (changed) attachBridge(target)
        if (!signIn(target)) return
        Push.ensure(this, target)
        Pairing.refreshName(this, target)
        val url = Links.noticeTarget(intent.getStringExtra(EXTRA_URL), target.origin)
        // A notice opens its conversation; the launcher or a share keeps the page as it is
        // (reloading it would drop what's being typed and restart the page's connections).
        val wanted = intent.hasExtra(EXTRA_URL)
        if (changed || web.url == null || (fresh && wanted) || (fresh && !pageReady && shared == null)) {
            load(url)
        } else if (pageReady) {
            shared?.let { pending ->
                shared = null
                pending.deliver(web)
            }
        }
    }

    /** Whether the page on screen said it's ready (lib/android.js), so a share can go straight in. */
    private var pageReady = false

    /** Puts this phone's key in the cookie `quark web` expects, for the page and its requests. */
    private fun signIn(target: Server): Boolean {
        val key = servers.key(target)
        if (key == null) {
            problem(getString(R.string.key_lost_title), getString(R.string.key_lost_text))
            return false
        }
        val cookies = CookieManager.getInstance()
        cookies.setAcceptCookie(true)
        val secure = if (target.origin.startsWith("https://")) "; Secure" else ""
        cookies.setCookie(target.origin, "${target.cookie}=$key; Path=/; HttpOnly; SameSite=Strict$secure")
        cookies.flush()
        return true
    }

    private fun load(url: String) {
        mainFrameFailed = false
        pageReady = false
        findViewById<View>(R.id.problem).visibility = View.GONE
        web.loadUrl(url)
    }

    private fun reload() {
        val target = server ?: return
        if (signIn(target)) load(web.url?.takeIf { Links.sameOrigin(it, target.origin) } ?: "${target.origin}/")
    }

    /** The computer can't be reached: which one, what to check, and the ways out. */
    private fun unreachable(detail: String?) {
        val target = server
        val tailscale = target != null && Links.isTailscale(target.origin)
        val text = getString(if (tailscale) R.string.unreachable_tailscale else R.string.unreachable_text_short) +
            (detail?.let { "\n\n($it)" } ?: "")
        problem(getString(R.string.unreachable_title, target?.name ?: ""), text)
        findViewById<Button>(R.id.problem_tailscale).visibility = if (tailscale) View.VISIBLE else View.GONE
    }

    /** Opens the Tailscale app, or its page in the store when it isn't installed. */
    private fun openTailscale() {
        val app = packageManager.getLaunchIntentForPackage(TAILSCALE_PACKAGE)
        try {
            startActivity(app ?: Intent(Intent.ACTION_VIEW, Uri.parse("market://details?id=$TAILSCALE_PACKAGE")))
        } catch (_: Exception) {
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse("https://tailscale.com/download/android")))
        }
    }

    private fun problem(title: String, text: String) {
        findViewById<Button>(R.id.problem_tailscale).visibility = View.GONE
        findViewById<Button>(R.id.problem_settings).text =
            getString(if (servers.all().size > 1) R.string.switch_computer else R.string.app_settings)
        findViewById<TextView>(R.id.problem_title).text = title
        findViewById<TextView>(R.id.problem_text).text = text
        findViewById<View>(R.id.problem).visibility = View.VISIBLE
    }

    private fun openSettings() = startActivity(Intent(this, SettingsActivity::class.java))

    /** The page's phone button: with several computers, a quick switch first. */
    private fun chooseComputer() {
        val list = servers.all()
        if (list.size < 2) return openSettings()
        val current = server?.id
        val rows = list.map { computer ->
            Sheet.Row(computer.name, if (computer.id == current) getString(R.string.in_use) else null, current = computer.id == current) {
                if (computer.id != current) {
                    servers.currentId = computer.id
                    handle(Intent(), fresh = true)
                }
            }
        }
        Sheet.show(this, getString(R.string.switch_computer), rows, getString(R.string.open_settings) to { openSettings() })
    }

    private fun showUpdate(update: Update?) {
        val bar = findViewById<View>(R.id.update_bar)
        if (update == null) {
            bar.visibility = View.GONE
            return
        }
        findViewById<TextView>(R.id.update_text).text = getString(R.string.update_available, update.version)
        bar.visibility = View.VISIBLE
    }

    /**
     * `window.quarkAndroid` for the page of the paired computer only (not for any other origin
     * the WebView might show): the page uses it to open this app's settings and to know it runs
     * inside the app (desktop/src/lib/android.js).
     */
    private fun attachBridge(target: Server) {
        if (!WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) return
        if (bridgeAttached) WebViewCompat.removeWebMessageListener(web, BRIDGE)
        WebViewCompat.addWebMessageListener(web, BRIDGE, setOf(target.origin)) { _, message, origin, isMainFrame, reply ->
            if (!isMainFrame || !Links.sameOrigin(origin.toString(), target.origin)) return@addWebMessageListener
            val data = try {
                JSONObject(message.data ?: return@addWebMessageListener)
            } catch (_: Exception) {
                return@addWebMessageListener
            }
            when (data.optString("type")) {
                "settings" -> chooseComputer()
                "colors" -> paintBars(data.optString("background"), data.optBoolean("dark"), data.optBoolean("chosen"))
                "share-file" -> SharedOut.share(
                    this,
                    data.optString("name"),
                    data.optString("mime"),
                    data.optString("text"),
                )
                // The Download button on a file Quark wrote (Downloads.kt).
                "download" -> servers.key(target)?.let { key ->
                    if (Downloads.start(this, target, key, data.optString("url"), data.optString("name"))) {
                        reply.postMessage(JSONObject().put("type", "download-started").put("id", data.optInt("id")).toString())
                    }
                }
                "open-file" -> servers.key(target)?.let { key ->
                    if (Downloads.open(this, target, key, data.optString("url"), data.optString("name"))) {
                        reply.postMessage(JSONObject().put("type", "download-started").put("id", data.optInt("id")).toString())
                    }
                }
                // The page's Copy buttons: the WebView refuses the page the async clipboard
                // (desktop/src/lib/clipboard.js), so the app copies for it as a last resort.
                "copy" -> data.optString("text").takeIf { it.isNotEmpty() }?.let { text ->
                    getSystemService(android.content.ClipboardManager::class.java)
                        ?.setPrimaryClip(android.content.ClipData.newPlainText("Quark", text))
                }
                "confirm" -> {
                    val id = data.optInt("id")
                    Biometric.confirm(this) { ok ->
                        reply.postMessage(JSONObject().put("type", "confirmed").put("id", id).put("ok", ok).toString())
                    }
                }
                "ready" -> {
                    pageReady = true
                    shared?.let { pending ->
                        shared = null
                        pending.deliver(web)
                    }
                }
            }
        }
        bridgeAttached = true
    }

    private var bridgeAttached = false

    /** The bars around the page in the page's own background, with icons that read on it. */
    private fun paintBars(background: String, dark: Boolean, chosen: Boolean) {
        val color = runCatching { android.graphics.Color.parseColor(background) }.getOrNull() ?: return
        findViewById<View>(R.id.root).setBackgroundColor(color)
        Look.remember(this, if (chosen) dark else null)
        WindowCompat.getInsetsController(window, window.decorView).apply {
            isAppearanceLightStatusBars = !dark
            isAppearanceLightNavigationBars = !dark
        }
    }

    private inner class Client : WebViewClient() {
        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
            val origin = server?.origin ?: return true
            val url = request.url.toString()
            if (Links.sameOrigin(url, origin)) return false
            // Links in answers open in the browser, never inside the signed-in WebView.
            try {
                startActivity(Intent(Intent.ACTION_VIEW, request.url).addCategory(Intent.CATEGORY_BROWSABLE))
            } catch (_: Exception) {
            }
            return true
        }

        override fun onPageStarted(view: WebView, url: String, favicon: Bitmap?) {
            mainFrameFailed = false
            pageReady = false
        }

        override fun onPageFinished(view: WebView, url: String) {
            // With no connection the page's service worker answers with its own offline page
            // (an older one may be saved from an earlier version, in English): the app shows
            // its own screen instead, in the phone's language, with a way out.
            if (view.title?.startsWith(OFFLINE_TITLE) == true) {
                mainFrameFailed = true
                unreachable(null)
                return
            }
            if (!mainFrameFailed) findViewById<View>(R.id.problem).visibility = View.GONE
        }

        /**
         * The page's renderer died (out of memory in the background, a crash): without this the
         * whole app would close. A fresh WebView takes its place and the page loads again.
         */
        override fun onRenderProcessGone(view: WebView, detail: android.webkit.RenderProcessGoneDetail): Boolean {
            if (view !== web) return true
            val stage = findViewById<android.widget.FrameLayout>(R.id.stage)
            stage.removeView(view)
            view.destroy()
            newWebView()
            if (!detail.didCrash()) {
                reload() // killed to free memory: just come back
            } else {
                problem(getString(R.string.page_crashed_title), getString(R.string.page_crashed_text))
            }
            return true
        }

        override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
            if (!request.isForMainFrame) return
            mainFrameFailed = true
            unreachable(error.description?.toString())
        }

        override fun onReceivedHttpError(view: WebView, request: WebResourceRequest, response: WebResourceResponse) {
            if (!request.isForMainFrame) return
            if (response.statusCode == 401) {
                mainFrameFailed = true
                problem(getString(R.string.revoked_title), getString(R.string.revoked_text))
            } else if (response.statusCode == 403) {
                mainFrameFailed = true
                problem(getString(R.string.refused_title), getString(R.string.refused_text))
            }
        }
    }

    private inner class Chrome : WebChromeClient() {
        override fun onConsoleMessage(message: android.webkit.ConsoleMessage): Boolean {
            if (BuildConfig.DEBUG) android.util.Log.i("QuarkPage", "${message.messageLevel()}: ${message.message()} (${message.sourceId()}:${message.lineNumber()})")
            return BuildConfig.DEBUG
        }

        override fun onShowFileChooser(view: WebView, callback: ValueCallback<Array<Uri>>, params: FileChooserParams): Boolean {
            fileCallback?.onReceiveValue(null)
            fileCallback = callback
            val type = params.acceptTypes.firstOrNull { it.isNotBlank() } ?: "*/*"
            return try {
                pickFiles.launch(type)
                true
            } catch (_: Exception) {
                fileCallback = null
                false
            }
        }

        /** The microphone, for voice notes: only for the paired computer's page. */
        override fun onPermissionRequest(request: PermissionRequest) {
            val origin = server?.origin
            val audioOnly = request.resources.all { it == PermissionRequest.RESOURCE_AUDIO_CAPTURE }
            if (origin == null || !audioOnly || !Links.sameOrigin(request.origin.toString(), origin)) {
                request.deny()
                return
            }
            if (ContextCompat.checkSelfPermission(this@MainActivity, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                request.grant(arrayOf(PermissionRequest.RESOURCE_AUDIO_CAPTURE))
            } else {
                pendingPermission = request
                askMic.launch(Manifest.permission.RECORD_AUDIO)
            }
        }
    }

    companion object {
        const val EXTRA_SERVER = "io.github.rmoya81.quark.SERVER"
        const val EXTRA_URL = "io.github.rmoya81.quark.URL"
        private const val BRIDGE = "quarkAndroid"
        /** The title of quark web's offline page (desktop/web/offline.html), in every version. */
        const val OFFLINE_TITLE = "Quark · not reachable"
        private const val TAILSCALE_PACKAGE = "com.tailscale.ipn"
    }
}
