package io.github.rmoya81.quark

import android.content.Context
import android.content.res.Configuration

/**
 * Light or dark as the page shows it: when the theme is chosen in Quark's own settings (not
 * "as the system"), the app's own screens and sheets follow that choice too, so the two
 * halves of the app never disagree. The page tells it through the bridge ("colors").
 */
object Look {
    private const val PREFS = "look"

    /** [dark] null: the page follows the system, and so does the app. */
    fun remember(context: Context, dark: Boolean?) {
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
        if (dark == null) prefs.remove("dark") else prefs.putBoolean("dark", dark)
        prefs.apply()
    }

    /** The context for an activity: the page's last light/dark, or the system's if none yet. */
    fun wrap(base: Context): Context {
        val prefs = base.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        if (!prefs.contains("dark")) return base
        val night = if (prefs.getBoolean("dark", false)) Configuration.UI_MODE_NIGHT_YES else Configuration.UI_MODE_NIGHT_NO
        val config = Configuration(base.resources.configuration)
        if (config.uiMode and Configuration.UI_MODE_NIGHT_MASK == night) return base
        config.uiMode = (config.uiMode and Configuration.UI_MODE_NIGHT_MASK.inv()) or night
        return base.createConfigurationContext(config)
    }
}
