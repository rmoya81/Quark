package io.github.rmoya81.quark

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class DownloadsTest {
    private val origin = "https://ptmoyar.example.ts.net:8444"

    @Test fun onlyThePairedComputersDownloadAddress() {
        assertTrue(Downloads.allowed("$origin/api/file?client=a&path=docs%2Fx.md", origin))
        assertFalse(Downloads.allowed("https://evil.example/api/file?client=a&path=x", origin))
        assertFalse(Downloads.allowed("$origin/api/devices", origin))
        assertFalse(Downloads.allowed("$origin/api/file?client=a&path=x&check=1", origin))
        assertFalse(Downloads.allowed("http://ptmoyar.example.ts.net:8444/api/file?client=a&path=x", origin))
    }

    @Test fun savesUnderAPlainName() {
        assertEquals("comparativa-mercado.md", Downloads.safeName("comparativa-mercado.md"))
        assertEquals("passwd", Downloads.safeName("../../etc/passwd"))
        assertEquals("a_b_.md", Downloads.safeName("a:b?.md"))
        assertEquals("informe año.pdf", Downloads.safeName("informe año.pdf"))
        assertEquals("quark-file", Downloads.safeName("..."))
    }
}
