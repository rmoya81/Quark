package io.github.rmoya81.quark

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SharedOutTest {
    @Test fun keepsAPlainName() {
        assertEquals("charla.html", SharedOut.safeName("charla.html"))
    }

    @Test fun dropsFoldersAndOddCharacters() {
        assertEquals("passwd", SharedOut.safeName("../../etc/passwd"))
        assertEquals("evil.html", SharedOut.safeName("..\\..\\evil.html"))
        assertEquals("a_b_.html", SharedOut.safeName("a\$b<.html"))
        assertEquals("hidden.html", SharedOut.safeName(".hidden.html"))
    }

    @Test fun neverEmpty() {
        assertEquals("quark-conversation.html", SharedOut.safeName("..."))
        assertEquals("quark-conversation.html", SharedOut.safeName(""))
    }

    @Test fun onlyTextTypes() {
        assertTrue(SharedOut.allowedType("text/html"))
        assertTrue(SharedOut.allowedType("application/json"))
        assertFalse(SharedOut.allowedType("application/vnd.android.package-archive"))
        assertFalse(SharedOut.allowedType("text/html; charset=utf-8"))
    }
}
