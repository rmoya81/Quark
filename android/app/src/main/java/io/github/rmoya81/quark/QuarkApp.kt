package io.github.rmoya81.quark

import android.app.Application

class QuarkApp : Application() {
    override fun onCreate() {
        super.onCreate()
        Push.channels(this)
        Relays.ensure(this) // computers reached through a relay: their tunnels, for the page, notices and the widget
    }
}
