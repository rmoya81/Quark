package io.github.rmoya81.quark

import android.app.Activity
import android.app.KeyguardManager
import android.content.Context
import android.hardware.biometrics.BiometricManager
import android.hardware.biometrics.BiometricPrompt
import android.os.Build
import android.os.CancellationSignal

/**
 * "Confirm approvals with fingerprint": allowing a step Quark asks about (a command, an edit)
 * first needs the phone's fingerprint, face or screen lock, so a phone left unlocked on a table
 * can't be used to allow `rm -rf`. Refusing never needs it.
 */
object Biometric {
    private fun prefs(context: Context) = context.getSharedPreferences("approvals", Context.MODE_PRIVATE)

    fun enabled(context: Context) = prefs(context).getBoolean("biometric", false)

    fun setEnabled(context: Context, on: Boolean) = prefs(context).edit().putBoolean("biometric", on).apply()

    /** Whether the phone has a screen lock (and so a fingerprint, face, PIN or pattern) to ask for. */
    fun available(context: Context): Boolean {
        if (Build.VERSION.SDK_INT >= 30) {
            val manager = context.getSystemService(BiometricManager::class.java)
            val kinds = BiometricManager.Authenticators.BIOMETRIC_WEAK or BiometricManager.Authenticators.DEVICE_CREDENTIAL
            return manager.canAuthenticate(kinds) == BiometricManager.BIOMETRIC_SUCCESS
        }
        return context.getSystemService(KeyguardManager::class.java).isDeviceSecure
    }

    /** Calls `done(true)` right away when the setting is off; otherwise after the prompt. */
    fun confirm(activity: Activity, done: (Boolean) -> Unit) {
        if (!enabled(activity)) return done(true)
        if (!available(activity)) return done(false) // the lock was removed: refuse rather than skip
        var answered = false
        val builder = BiometricPrompt.Builder(activity)
            .setTitle(activity.getString(R.string.biometric_title))
            .setSubtitle(activity.getString(R.string.biometric_subtitle))
        if (Build.VERSION.SDK_INT >= 30) {
            builder.setAllowedAuthenticators(
                BiometricManager.Authenticators.BIOMETRIC_WEAK or BiometricManager.Authenticators.DEVICE_CREDENTIAL,
            )
        } else if (Build.VERSION.SDK_INT == 29) {
            @Suppress("DEPRECATION")
            builder.setDeviceCredentialAllowed(true)
        } else {
            // Android 9: fingerprint only, with a way out.
            builder.setNegativeButton(activity.getString(android.R.string.cancel), activity.mainExecutor) { _, _ ->
                if (!answered) {
                    answered = true
                    done(false)
                }
            }
        }
        builder.build().authenticate(CancellationSignal(), activity.mainExecutor, object : BiometricPrompt.AuthenticationCallback() {
            override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) {
                if (!answered) {
                    answered = true
                    done(true)
                }
            }

            override fun onAuthenticationError(errorCode: Int, errString: CharSequence) {
                if (!answered) {
                    answered = true
                    done(false)
                }
            }
            // onAuthenticationFailed: a finger not recognised; the prompt lets the user try again.
        })
    }
}
