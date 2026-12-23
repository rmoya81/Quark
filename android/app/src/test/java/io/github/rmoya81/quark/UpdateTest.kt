package io.github.rmoya81.quark

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class UpdateTest {
    private val prefix = "https://github.com/rmoya81/Quark/releases/download/"
    private val hash = "a".repeat(64)

    private fun manifest(apk: String = "${prefix}v0.11.0/quark-android.apk", sha: String = hash, code: Int = 1100, cert: String? = null) =
        """{"version":"0.11.0","versionCode":$code,"apk":"$apk","sha256":"$sha"${cert?.let { ",\"cert\":\"$it\"" } ?: ""},"notes":"New"}"""

    @Test fun readsTheManifest() {
        val update = Update.parse(manifest(cert = "B".repeat(64)), prefix)!!
        assertEquals("0.11.0", update.version)
        assertEquals(1100, update.versionCode)
        assertEquals("b".repeat(64), update.cert)
        assertTrue(update.newerThan(1000))
        assertFalse(update.newerThan(1100))
    }

    @Test fun refusesDownloadsFromElsewhere() {
        assertNull(Update.parse(manifest(apk = "https://evil.example/quark.apk"), prefix))
        assertNull(Update.parse(manifest(apk = "${prefix}../../evil/quark.apk"), prefix))
        assertNull(Update.parse(manifest(apk = "http://github.com/rmoya81/Quark/releases/download/v1/q.apk"), prefix))
    }

    @Test fun refusesMalformedManifests() {
        assertNull(Update.parse(manifest(sha = "xyz"), prefix))
        assertNull(Update.parse(manifest(code = 0), prefix))
        assertNull(Update.parse(manifest(cert = "nothex"), prefix))
        assertNull(Update.parse("not json", prefix))
        assertNull(Update.parse("{}", prefix))
        assertNotNull(Update.parse(manifest(), prefix))
    }

    @Test fun sha256() {
        assertEquals("e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855", Update.sha256(ByteArray(0)))
    }
}
