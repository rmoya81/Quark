package io.github.rmoya81.quark

import android.app.AlertDialog
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.graphics.Typeface
import android.net.Uri
import android.os.Bundle
import android.text.InputType
import android.text.format.DateUtils
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.EditText
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Switch
import android.widget.TextView
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.enableEdgeToEdge
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions
import org.unifiedpush.android.connector.UnifiedPush

/**
 * The app's own screen: pairing (QR or pasted link), the paired computers, notices, the
 * fingerprint for approvals and updates. It's the first screen until a computer is paired;
 * afterwards the page opens it from its sidebar (the phone button).
 */
class SettingsActivity : ComponentActivity() {
    private lateinit var servers: Servers
    private lateinit var column: LinearLayout
    private var pairing = false
    private var introPage = 0

    private val scan = registerForActivityResult(ScanContract()) { result ->
        result.contents?.let { offer(it) }
    }

    override fun attachBaseContext(base: android.content.Context) = super.attachBaseContext(Look.wrap(base))

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        servers = Servers(this)
        enableEdgeToEdge()
        column = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(16), dp(20), dp(32))
        }
        val scroll = ScrollView(this).apply {
            setBackgroundColor(getColor(R.color.background))
            // The column is at least the screen's height, so a screen can keep its main button
            // at the bottom, where the thumb is (the intro).
            isFillViewport = true
            addView(column, ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        }
        ViewCompat.setOnApplyWindowInsetsListener(scroll) { view, insets ->
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
            view.setPadding(bars.left, bars.top, bars.right, bars.bottom)
            WindowInsetsCompat.CONSUMED
        }
        setContentView(scroll)
        intent.getStringExtra(EXTRA_LINK)?.let { offer(it) }
    }

    override fun onResume() {
        super.onResume()
        render()
        Updater.check(this) { if (!isFinishing) render() } // at most every 6 hours
    }

    private fun render() {
        column.removeAllViews()
        val list = servers.all()
        if (list.isEmpty()) {
            if (introSeen()) welcome() else intro()
            // A newer version (or why it can't install) matters even before pairing.
            if (Updater.known(this) != null) updates()
            return
        }
        // A way back, not the screen's main action: a quiet link at the top, as on the page.
        if (servers.current() != null) backLink(getString(R.string.back_to_quark)) { openMain() }

        // Computers
        title(getString(R.string.computers))
        val current = servers.currentId
        for (server in list) {
            val row = card()
            val name = TextView(this).apply {
                text = server.name
                textSize = 17f
                setTypeface(typeface, Typeface.BOLD)
                setTextColor(getColor(R.color.text))
            }
            row.addView(name)
            if (server.id == current) row.addView(small(getString(R.string.in_use)).apply { setTextColor(getColor(R.color.accent)) })
            row.addView(small(server.address.removePrefix("https://").removePrefix("http://")))
            row.addView(small(pushLine(server)))
            row.setOnClickListener {
                servers.currentId = server.id
                openMain()
            }
            row.setOnLongClickListener {
                manage(server)
                true
            }
        }
        button(getString(R.string.add_computer)) { startScan() }
        textButton(getString(R.string.paste_link)) { paste() }

        // This phone's own settings, apart from the list.
        title(getString(R.string.phone_settings))

        // Notices
        servers.current()?.let { server ->
            section(getString(R.string.notices))
            text(noticesText(server))
            if (Push.state(this, server) == Push.State.SERVER_CANT) {
                button(getString(R.string.copy_command)) { copy(CRYPTOGRAPHY_COMMAND) }
            }
            if (Push.state(this, server) != Push.State.ON) {
                button(getString(R.string.notices_turn_on)) {
                    if (!Push.pickDistributor(this)) {
                        // No Google services and no distributor app: ntfy does it.
                        startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(NTFY_LINK)))
                    } else {
                        Push.ensure(this, server, force = true)
                        column.postDelayed({ render() }, 1500)
                    }
                }
            }
            small(getString(R.string.notices_other_app_hint)).also { column.addView(it) }
            button(getString(R.string.notices_other_app)) { chooseDistributor() }
        }

        // Approvals
        run {
            section(getString(R.string.approvals))
            val toggle = Switch(this).apply {
                text = getString(R.string.biometric_approvals)
                isChecked = Biometric.enabled(this@SettingsActivity)
                setTextColor(getColor(R.color.text))
                textSize = 15f
                setPadding(0, dp(8), 0, dp(8))
                setOnCheckedChangeListener { view, on ->
                    if (on && !Biometric.available(this@SettingsActivity)) {
                        view.isChecked = false
                        Toast.makeText(this@SettingsActivity, R.string.biometric_unavailable, Toast.LENGTH_LONG).show()
                    } else {
                        Biometric.setEnabled(this@SettingsActivity, on)
                    }
                }
            }
            column.addView(toggle)
            text(getString(R.string.biometric_explain))
        }

        updates()
    }

    /** Version and updates: in the settings, and on the first screens only when there is one. */
    private fun updates() {
        section(getString(R.string.updates))
        text(getString(R.string.version_line, BuildConfig.VERSION_NAME))
        val update = Updater.known(this)
        if (!BuildConfig.SELF_UPDATE) {
            text(getString(R.string.update_by_store))
        } else if (!Updater.selfUpdates()) {
            text(getString(R.string.update_test_build))
        } else if (update != null) {
            text(getString(R.string.update_available, update.version), muted = false)
            if (update.notes.isNotBlank()) text(update.notes)
            val why = Updater.blockedText(this)
            if (why == null) {
                button(getString(R.string.update_now), primary = true) { Updater.install(this) }
            } else {
                text(why, muted = false)
                button(getString(R.string.update_copy_command), primary = true) { Updater.copyCommand(this, update) }
            }
        } else {
            val checked = Updater.lastChecked(this)
            val line = when {
                checked == 0L -> getString(R.string.update_never_checked)
                Updater.lastError(this) != null -> getString(R.string.update_check_failed, Updater.lastError(this))
                else -> getString(R.string.update_none, DateUtils.getRelativeTimeSpanString(checked).toString())
            }
            text(line)
        }
        if (Updater.selfUpdates()) button(getString(R.string.update_check)) {
            Toast.makeText(this, R.string.update_checking, Toast.LENGTH_SHORT).show()
            Updater.check(this, force = true) { render() }
        }
    }

    /**
     * The first screen, before any computer is paired: what Quark is, the one command to run on
     * the computer (with Copy), and one big button. Updates and the rest wait until there is
     * something to set.
     */
    private fun welcome() {
        column.addView(ImageView(this).apply {
            setImageResource(R.mipmap.ic_launcher)
            contentDescription = null
        }, LinearLayout.LayoutParams(dp(88), dp(88)).apply {
            gravity = Gravity.CENTER_HORIZONTAL
            topMargin = dp(32)
        })
        column.addView(TextView(this).apply {
            text = "Quark"
            textSize = 30f
            setTypeface(typeface, Typeface.BOLD)
            setTextColor(getColor(R.color.text))
            gravity = Gravity.CENTER_HORIZONTAL
            setPadding(0, dp(12), 0, dp(4))
        })
        column.addView(TextView(this).apply {
            text = getString(R.string.welcome)
            textSize = 17f
            setTextColor(getColor(R.color.muted))
            gravity = Gravity.CENTER_HORIZONTAL
            setLineSpacing(0f, 1.15f)
            setPadding(dp(8), 0, dp(8), dp(24))
        })
        val steps = card().apply { isClickable = false; isFocusable = false }
        steps.addView(stepLine(getString(R.string.welcome_step1)))
        val command = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, dp(6), 0, dp(10))
        }
        command.addView(TextView(this).apply {
            text = PAIR_COMMAND
            typeface = Typeface.MONOSPACE
            textSize = 15f
            setTextColor(getColor(R.color.text))
        }, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        command.addView(Button(this, null, 0, R.style.Quark_TextButton).apply {
            text = getString(R.string.copy)
            setOnClickListener { copy(PAIR_COMMAND) }
        })
        steps.addView(command)
        steps.addView(stepLine(getString(R.string.welcome_step2)))
        button(getString(R.string.scan_qr), primary = true) { startScan() }
        textButton(getString(R.string.paste_link)) { paste() }
        column.addView(small(getString(R.string.welcome_private)).apply {
            gravity = Gravity.CENTER_HORIZONTAL
            setPadding(dp(8), dp(20), dp(8), 0)
        })
        column.addView(small(getString(R.string.version_line, BuildConfig.VERSION_NAME)).apply {
            gravity = Gravity.CENTER_HORIZONTAL
            setPadding(0, dp(16), 0, 0)
        })
    }

    // -- the first time: three short screens on what the app is for, before the welcome

    private fun introSeen() = getSharedPreferences(PREFS, MODE_PRIVATE).getBoolean("intro_seen", false)

    private fun finishIntro() {
        getSharedPreferences(PREFS, MODE_PRIVATE).edit().putBoolean("intro_seen", true).apply()
        render()
    }

    private fun intro() {
        val pages = listOf(
            Triple(R.drawable.ic_intro_allow, R.string.intro_1_title, R.string.intro_1_text),
            Triple(R.drawable.ic_intro_voice, R.string.intro_2_title, R.string.intro_2_text),
            Triple(R.drawable.ic_intro_watch, R.string.intro_3_title, R.string.intro_3_text),
        )
        val (icon, heading, body) = pages[introPage]
        column.addView(TextView(this).apply {
            text = getString(R.string.intro_skip)
            textSize = 15f
            setTextColor(getColor(R.color.accent))
            gravity = Gravity.END
            setPadding(dp(8), dp(8), dp(4), dp(8))
            setOnClickListener { finishIntro() }
        }, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply { gravity = Gravity.END })
        column.addView(ImageView(this).apply {
            setImageResource(icon)
            setBackgroundResource(R.drawable.intro_tile)
            setPadding(dp(36), dp(36), dp(36), dp(36))
            contentDescription = null
        }, LinearLayout.LayoutParams(dp(150), dp(150)).apply {
            gravity = Gravity.CENTER_HORIZONTAL
            topMargin = dp(48)
        })
        column.addView(TextView(this).apply {
            text = getString(heading)
            textSize = 26f
            setTypeface(typeface, Typeface.BOLD)
            setTextColor(getColor(R.color.text))
            gravity = Gravity.CENTER_HORIZONTAL
            setPadding(dp(8), dp(32), dp(8), dp(10))
        })
        column.addView(TextView(this).apply {
            text = getString(body)
            textSize = 17f
            setTextColor(getColor(R.color.muted))
            gravity = Gravity.CENTER_HORIZONTAL
            setLineSpacing(0f, 1.2f)
            setPadding(dp(16), 0, dp(16), dp(28))
        })
        // The dots and Next stay at the bottom, in the same place on every page: no jump
        // under the thumb when a text is a line longer.
        column.addView(View(this), LinearLayout.LayoutParams(0, 0, 1f))
        val dots = LinearLayout(this).apply { gravity = Gravity.CENTER_HORIZONTAL }
        pages.indices.forEach { i ->
            dots.addView(View(this).apply {
                setBackgroundResource(R.drawable.dot)
                alpha = if (i == introPage) 1f else 0.25f
            }, LinearLayout.LayoutParams(dp(8), dp(8)).apply { marginStart = dp(4); marginEnd = dp(4) })
        }
        column.addView(dots, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply { bottomMargin = dp(16) })
        val last = introPage == pages.lastIndex
        button(getString(if (last) R.string.intro_start else R.string.intro_next), primary = true) {
            if (last) finishIntro() else {
                introPage++
                render()
            }
        }
    }

    private fun stepLine(value: String) = TextView(this).apply {
        text = value
        textSize = 15f
        setTextColor(getColor(R.color.text))
        setLineSpacing(0f, 1.15f)
    }

    private fun copy(value: String) {
        getSystemService(ClipboardManager::class.java)?.setPrimaryClip(ClipData.newPlainText("Quark", value))
        // Android 13+ shows its own "copied" bubble.
        if (android.os.Build.VERSION.SDK_INT < 33) Toast.makeText(this, R.string.copied, Toast.LENGTH_SHORT).show()
    }

    /** Through what the notices travel, in a line. */
    private fun distributorText(): String =
        if (Push.usingBuiltIn(this)) getString(R.string.notices_via_google)
        else getString(R.string.notices_via_app, appLabel(UnifiedPush.getSavedDistributor(this) ?: ""))

    private fun appLabel(pkg: String): String = runCatching {
        packageManager.getApplicationLabel(packageManager.getApplicationInfo(pkg, 0)).toString()
    }.getOrDefault(pkg)

    /** Advanced: notices through a distributor app (ntfy…) instead of the built-in one, or back. */
    private fun chooseDistributor() {
        val rows = mutableListOf<Sheet.Row>()
        val current = UnifiedPush.getSavedDistributor(this)
        fun pick(pkg: String, label: String) = Sheet.Row(label, if (pkg == current) getString(R.string.in_use) else null, current = pkg == current) {
            Push.useDistributor(this, pkg)
            column.postDelayed({ render() }, 1500)
        }
        if (Push.builtInAvailable(this)) rows += pick(packageName, getString(R.string.notices_builtin))
        Push.otherDistributors(this).forEach { pkg -> rows += pick(pkg, appLabel(pkg)) }
        if (Push.otherDistributors(this).isEmpty()) {
            rows += Sheet.Row(getString(R.string.notices_get_ntfy)) { startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(NTFY_LINK))) }
        }
        Sheet.show(this, getString(R.string.notices_other_app), rows)
    }

    private fun pushLine(server: Server) = when (Push.state(this, server)) {
        Push.State.ON -> getString(R.string.push_on)
        Push.State.WAITING -> getString(R.string.push_waiting)
        else -> getString(R.string.push_off)
    }

    private fun noticesText(server: Server): String = when (Push.state(this, server)) {
        Push.State.ON -> getString(R.string.notices_on, server.name) + "\n\n" + distributorText()
        Push.State.WAITING -> getString(R.string.push_waiting)
        Push.State.NO_DISTRIBUTOR -> getString(R.string.notices_no_distributor)
        Push.State.SERVER_CANT -> getString(R.string.notices_server_cant)
        Push.State.FAILED -> getString(R.string.notices_failed, Push.detail(this, server) ?: "")
        Push.State.OFF -> getString(R.string.notices_off)
    }

    // -- pairing

    private fun startScan() {
        scan.launch(
            ScanOptions()
                .setDesiredBarcodeFormats(ScanOptions.QR_CODE)
                .setPrompt(getString(R.string.scan_prompt))
                .setBeepEnabled(false)
                .setOrientationLocked(true),
        )
    }

    private fun paste() {
        val field = EditText(this).apply {
            hint = "https://…/?pair=…"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            val clip = getSystemService(ClipboardManager::class.java)?.primaryClip
            val text = clip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(this@SettingsActivity)?.toString()
            if (text != null && Links.parsePairing(text) != null) setText(text.trim())
        }
        AlertDialog.Builder(this)
            .setTitle(R.string.paste_link)
            .setMessage(R.string.paste_explain)
            .setView(wrap(field))
            .setPositiveButton(R.string.next) { _, _ -> offer(field.text.toString()) }
            .setNegativeButton(android.R.string.cancel, null)
            .show()
    }

    /** Asks before pairing: the link decides which computer this phone will trust. */
    private fun offer(text: String) {
        val link = Links.parsePairing(text)
        if (link == null) {
            AlertDialog.Builder(this).setMessage(R.string.not_a_pair_link).setPositiveButton(android.R.string.ok, null).show()
            return
        }
        val message = buildString {
            append(getString(R.string.pair_confirm, link.origin))
            if (link.relay != null) append("\n\n").append(getString(R.string.pair_relay_note))
            if (!link.secure) append("\n\n").append(getString(R.string.pair_http_warning))
        }
        val dialog = AlertDialog.Builder(this)
            .setTitle(R.string.pair_title)
            .setMessage(message)
            .setPositiveButton(R.string.pair_do) { _, _ -> pair(link) }
            .setNegativeButton(android.R.string.cancel, null)
        if (!link.secure && link.relay == null) {
            dialog.setNeutralButton(R.string.tailscale_help) { _, _ ->
                startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(TAILSCALE_LINK)))
            }
        }
        dialog.show()
    }

    private fun pair(link: Links.Pairing) {
        if (pairing) return
        pairing = true
        val wait = Toast.makeText(this, getString(R.string.pairing_with, link.host), Toast.LENGTH_SHORT)
        wait.show()
        Thread {
            val outcome = runCatching { Pairing.pair(this, link) }
            runOnUiThread {
                pairing = false
                outcome.onSuccess { server ->
                    Toast.makeText(this, getString(R.string.paired_with, server.name), Toast.LENGTH_LONG).show()
                    Push.ensure(this, server, force = true)
                    openMain()
                }.onFailure { e ->
                    AlertDialog.Builder(this)
                        .setTitle(R.string.pair_failed_title)
                        .setMessage(e.message)
                        .setPositiveButton(android.R.string.ok, null)
                        .show()
                }
            }
        }.start()
    }

    private fun manage(server: Server) {
        Sheet.show(this, server.name, listOf(
            Sheet.Row(getString(R.string.rename)) { rename(server) },
            Sheet.Row(getString(R.string.forget), danger = true) { forget(server) },
        ))
    }

    private fun rename(server: Server) {
        val field = EditText(this).apply { setText(server.name) }
        AlertDialog.Builder(this)
            .setTitle(R.string.rename)
            .setView(wrap(field))
            .setPositiveButton(android.R.string.ok) { _, _ ->
                field.text.toString().trim().takeIf { it.isNotEmpty() }?.let { servers.rename(server.id, it) }
                render()
            }
            .setNegativeButton(android.R.string.cancel, null)
            .show()
    }

    private fun forget(server: Server) {
        AlertDialog.Builder(this)
            .setTitle(getString(R.string.forget_title, server.name))
            .setMessage(R.string.forget_text)
            .setPositiveButton(R.string.forget) { _, _ ->
                // The computer takes this phone's key back too, if it can be reached; if not,
                // the key can still be taken back there (Open on your phone → the list).
                val key = servers.key(server)
                if (key != null && server.device.isNotBlank()) Thread {
                    val ok = runCatching {
                        Http.request("${server.origin}/api/devices/revoke", "POST", org.json.JSONObject().put("id", server.device).toString(), key).ok
                    }.getOrDefault(false)
                    if (!ok) runOnUiThread { Toast.makeText(this, R.string.forget_unreached, Toast.LENGTH_LONG).show() }
                }.start()
                Push.forget(this, server)
                servers.remove(server.id)
                android.webkit.CookieManager.getInstance().apply {
                    setCookie(server.origin, "${server.cookie}=; Path=/; Max-Age=0")
                    flush()
                }
                render()
            }
            .setNegativeButton(android.R.string.cancel, null)
            .show()
    }

    private fun openMain() {
        startActivity(Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP))
        finish()
    }

    // -- small view helpers

    private fun dp(value: Int) = (value * resources.displayMetrics.density).toInt()

    private fun title(value: String) {
        column.addView(TextView(this).apply {
            text = value
            textSize = 22f
            setTypeface(typeface, Typeface.BOLD)
            setTextColor(getColor(R.color.text))
            setPadding(0, dp(24), 0, dp(4))
        })
    }

    private fun section(value: String) {
        column.addView(TextView(this).apply {
            text = value
            textSize = 15f
            setTypeface(typeface, Typeface.BOLD)
            setTextColor(getColor(R.color.muted))
            setPadding(0, dp(20), 0, dp(4))
        })
    }

    private fun text(value: String, muted: Boolean = true) {
        column.addView(TextView(this).apply {
            text = value
            textSize = 15f
            setTextColor(getColor(if (muted) R.color.muted else R.color.text))
            setPadding(0, dp(4), 0, dp(4))
            setLineSpacing(0f, 1.15f)
        })
    }

    private fun small(value: String) = TextView(this).apply {
        text = value
        textSize = 13f
        setTextColor(getColor(R.color.muted))
    }

    private fun card(): LinearLayout {
        val card = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(16), dp(12), dp(16), dp(12))
            setBackgroundResource(R.drawable.card)
            isClickable = true
            isFocusable = true
        }
        column.addView(card, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            topMargin = dp(8)
        })
        return card
    }

    private fun button(label: String, primary: Boolean = false, action: () -> Unit) {
        val view = Button(this, null, 0, if (primary) R.style.Quark_Button else R.style.Quark_OutlineButton).apply {
            text = label
            isAllCaps = false
            setOnClickListener { action() }
        }
        column.addView(view, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(52)).apply { topMargin = dp(10) })
    }

    private fun backLink(label: String, action: () -> Unit) {
        val view = Button(this, null, 0, R.style.Quark_TextButton).apply {
            text = "‹  $label"
            gravity = Gravity.START or Gravity.CENTER_VERTICAL
            setPadding(dp(4), 0, dp(4), 0)
            setOnClickListener { action() }
        }
        column.addView(view, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, dp(48)))
    }

    private fun textButton(label: String, action: () -> Unit) {
        val view = Button(this, null, 0, R.style.Quark_TextButton).apply {
            text = label
            setOnClickListener { action() }
        }
        column.addView(view, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(48)).apply { topMargin = dp(4) })
    }

    private fun wrap(view: View) = LinearLayout(this).apply {
        setPadding(dp(20), dp(8), dp(20), 0)
        gravity = Gravity.CENTER_VERTICAL
        addView(view, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
    }

    companion object {
        const val EXTRA_LINK = "io.github.rmoya81.quark.LINK"
        private const val PREFS = "settings_screen"
        private const val PAIR_COMMAND = "quark web --pair"
        private const val CRYPTOGRAPHY_COMMAND = "pipx inject quark-ai cryptography"
        private const val TAILSCALE_LINK = "https://tailscale.com/download"
        private const val NTFY_LINK = "https://f-droid.org/packages/io.heckel.ntfy/"
    }
}
