package io.github.rmoya81.quark

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LinksTest {
    @Test fun pairingLinkOfTheQr() {
        val link = Links.parsePairing("  https://PC.tail1234.ts.net:8444/?pair=pA9IO6rov9uiIC6ZTepnIPrP\n")!!
        assertEquals("https://pc.tail1234.ts.net:8444", link.origin)
        assertEquals("pA9IO6rov9uiIC6ZTepnIPrP", link.code)
        assertTrue(link.secure)
        assertEquals("pc.tail1234.ts.net", link.host)
    }

    @Test fun plainHttpAtHomeIsAPairingLinkButNotSecure() {
        val link = Links.parsePairing("http://192.168.1.20:8765/?pair=abcdefgh12")!!
        assertEquals("http://192.168.1.20:8765", link.origin)
        assertFalse(link.secure)
    }

    @Test fun notPairingLinks() {
        assertNull(Links.parsePairing("hello"))
        assertNull(Links.parsePairing("https://pc/?token=abcdefgh12"))
        assertNull(Links.parsePairing("https://pc/?pair=short"))
        assertNull(Links.parsePairing("javascript:alert(1)//?pair=abcdefgh12"))
        assertNull(Links.parsePairing("file:///sdcard/?pair=abcdefgh12"))
        assertNull(Links.parsePairing("https://user@evil.example/?pair=abcdefgh12"))
        assertNull(Links.parsePairing("https://pc/?pair=abc%22%3Edefgh"))
    }

    @Test fun cookieNameComesFromSetCookie() {
        assertEquals("quark_web_token_8765", Links.cookieName("quark_web_token_8765=qd_x; Path=/; HttpOnly; SameSite=Strict"))
        assertEquals("quark_web_token", Links.cookieName("quark_web_token=qd_x; Path=/"))
        assertNull(Links.cookieName("session=abc"))
        assertNull(Links.cookieName("quark_web_token;evil=1"))
        assertNull(Links.cookieName(null))
    }

    @Test fun sameOrigin() {
        assertTrue(Links.sameOrigin("https://pc.ts.net/?session=a", "https://pc.ts.net"))
        assertTrue(Links.sameOrigin("https://pc.ts.net:443/x", "https://pc.ts.net"))
        assertFalse(Links.sameOrigin("https://pc.ts.net.evil.com/", "https://pc.ts.net"))
        assertFalse(Links.sameOrigin("http://pc.ts.net/", "https://pc.ts.net"))
        assertFalse(Links.sameOrigin("https://pc.ts.net:8444/", "https://pc.ts.net"))
    }

    @Test fun noticeLinksStayOnTheComputer() {
        val origin = "https://pc.ts.net:8444"
        assertEquals("$origin/?n=abc", Links.noticeTarget("/?n=abc", origin))
        assertEquals("$origin/?session=s1", Links.noticeTarget("$origin/?session=s1", origin))
        assertEquals("$origin/", Links.noticeTarget("https://evil.example/?n=abc", origin))
        assertEquals("$origin/", Links.noticeTarget("//evil.example/x", origin))
        assertEquals("$origin/", Links.noticeTarget(null, origin))
    }

    @Test fun versionCodes() {
        assertEquals(1000, Links.versionCode("0.10.0"))
        assertEquals(1102, Links.versionCode("0.11.2"))
        assertEquals(10400, Links.versionCode("1.4.0"))
        assertEquals(1100, Links.versionCode("0.11.0rc1"))
        assertEquals(1100, Links.versionCode("0.11"))
    }

    @Test fun relayPairingLink() {
        val room = "eEJJss17VP-LApGpvq7gECrmO7sd6LHwqJp__JML8b8"
        val pin = "cjMJP6Oo6Z4EAVf8_bsGi7imAbnmeL3R-AIx7bIkuuA"
        val link = Links.parsePairing(" quark://relay?url=wss%3A%2F%2FRelay.Example.com%2Fq%2F&room=$room&pin=$pin&pair=p0T1nhDrQCnqcin-v0A97Kks\n")!!
        assertEquals(Links.Relay("wss://relay.example.com/q", room, pin), link.relay)
        assertEquals("p0T1nhDrQCnqcin-v0A97Kks", link.code)
        assertTrue(link.secure) // the tunnel is TLS to the computer even over ws://
        assertEquals("relay.example.com", link.host)
        assertEquals(link.relay, Links.Relay.fromJson(link.relay!!.toJson()))
    }

    @Test fun notRelayLinks() {
        val room = "eEJJss17VP-LApGpvq7gECrmO7sd6LHwqJp__JML8b8"
        val pin = "cjMJP6Oo6Z4EAVf8_bsGi7imAbnmeL3R-AIx7bIkuuA"
        assertNull(Links.parsePairing("quark://relay?url=https%3A%2F%2Fr.example&room=$room&pin=$pin&pair=abcdefgh12"))
        assertNull(Links.parsePairing("quark://relay?url=wss%3A%2F%2Fu%40r.example&room=$room&pin=$pin&pair=abcdefgh12"))
        assertNull(Links.parsePairing("quark://relay?url=wss%3A%2F%2Fr.example&room=short&pin=$pin&pair=abcdefgh12"))
        assertNull(Links.parsePairing("quark://relay?url=wss%3A%2F%2Fr.example&room=$room&pin=$pin"))
    }

    @Test fun pinIsSha256OfTheKeyBase64Url() {
        // echo -n abc | sha256sum, in base64url without padding
        assertEquals("ungWv48Bz-pBQUDeXa4iI7ADYaOWF3qctBD_YfIAFa0", Links.spkiPin("abc".toByteArray()))
    }

    @Test
    fun tailscaleAddresses() {
        assertTrue(Links.isTailscale("https://ptmoyar.tail1234.ts.net:8444"))
        assertTrue(Links.isTailscale("http://100.101.2.3:8765"))
        assertFalse(Links.isTailscale("http://100.20.2.3:8765"))
        assertFalse(Links.isTailscale("http://192.168.1.20:8765"))
        assertFalse(Links.isTailscale("http://10.0.2.2:8765"))
    }

    @Test fun oldRelayLabelsAreTheRelaysNameOnly() {
        val relay = Links.Relay("wss://ragnotti.tail1234.ts.net/relay", "room", "A".repeat(43))
        assertTrue(Pairing.oldRelayLabel("ragnotti (relay)", relay))
        assertTrue(Pairing.oldRelayLabel("ragnotti (relé)", relay))
        assertFalse(Pairing.oldRelayLabel("PTMOYAR (relé)", relay))
        assertFalse(Pairing.oldRelayLabel("ragnotti", relay))
        assertFalse(Pairing.oldRelayLabel("Mi portátil", relay))
    }
}
