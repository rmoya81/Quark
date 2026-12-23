package io.github.rmoya81.quark

import android.app.Application

class QuarkApp : Application() {
    override fun onCreate() {
        super.onCreate()
        Push.channels(this)
    }
}
