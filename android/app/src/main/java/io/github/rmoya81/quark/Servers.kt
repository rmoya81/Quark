package io.github.rmoya81.quark

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import org.json.JSONArray
import org.json.JSONObject
import java.security.KeyStore
import java.util.UUID
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** A computer running `quark web` that this phone is paired with. */
data class Server(
    val id: String,
    val name: String,
    val origin: String,
    /** The cookie `quark web` signs pages in with (its name carries the port it listens on). */
    val cookie: String,
    /** The device id `quark web` gave this phone (`quark web --devices` lists it). */
    val device: String,
    /** The device key, encrypted with a key of the Android Keystore. */
    val sealedKey: String,
    val added: Long,
    /** Reached through a relay (docs/relay.md): [origin] is then this phone's tunnel, http://127.0.0.1:PORT. */
    val relay: Links.Relay? = null,
) {
    /** What to show as this computer's address. */
    val address: String get() = relay?.let { "${it.url} (relay)" } ?: origin

    fun toJson(): JSONObject = JSONObject()
        .put("id", id).put("name", name).put("origin", origin).put("cookie", cookie)
        .put("device", device).put("key", sealedKey).put("added", added)
        .also { o -> relay?.let { o.put("relay", it.toJson()) } }

    companion object {
        fun fromJson(o: JSONObject) = Server(
            id = o.getString("id"),
            name = o.getString("name"),
            origin = o.getString("origin"),
            cookie = o.getString("cookie"),
            device = o.optString("device"),
            sealedKey = o.getString("key"),
            added = o.optLong("added"),
            relay = Links.Relay.fromJson(o.optJSONObject("relay")),
        )
    }
}

/**
 * The paired computers. Their device keys never touch the disk in the clear: they are sealed
 * with an AES key that lives in the Android Keystore (hardware-backed on a Pixel) and can't be
 * taken out of the phone. Backups leave this file out (res/xml/backup_rules.xml).
 */
class Servers(private val context: Context) {
    private val prefs = context.getSharedPreferences("servers", Context.MODE_PRIVATE)

    fun all(): List<Server> {
        val raw = prefs.getString("list", null) ?: return emptyList()
        return try {
            val array = JSONArray(raw)
            (0 until array.length()).map { Server.fromJson(array.getJSONObject(it)) }
        } catch (_: Exception) {
            emptyList()
        }
    }

    fun get(id: String?): Server? = all().firstOrNull { it.id == id }

    var currentId: String?
        get() = prefs.getString("current", null)?.takeIf { id -> all().any { it.id == id } } ?: all().firstOrNull()?.id
        set(value) = prefs.edit().putString("current", value).apply()

    fun current(): Server? = get(currentId)

    /** Adds (or replaces, for the same address) a paired computer and makes it the current one. */
    fun add(name: String, origin: String, cookie: String, device: String, key: String, relay: Links.Relay? = null): Server {
        val same = all().firstOrNull { if (relay != null) it.relay?.room == relay.room else it.origin == origin && it.relay == null }
        val server = Server(
            id = same?.id ?: UUID.randomUUID().toString(),
            name = same?.name ?: name, origin = origin, cookie = cookie, device = device,
            sealedKey = Vault.seal(key), added = System.currentTimeMillis(), relay = relay,
        )
        save(all().filter { it.id != server.id } + server)
        currentId = server.id
        return server
    }

    fun rename(id: String, name: String) = save(all().map { if (it.id == id) it.copy(name = name) else it })

    fun remove(id: String) {
        get(id)?.relay?.let { Relays.stop(it) }
        save(all().filter { it.id != id })
        if (prefs.getString("current", null) == id) prefs.edit().remove("current").apply()
    }

    private fun save(list: List<Server>) {
        prefs.edit().putString("list", JSONArray(list.map { it.toJson() }).toString()).apply()
        Shortcuts.update(context.applicationContext, list)
    }

    /** The device key of `server`, or null if the Keystore can't open it any more. */
    fun key(server: Server): String? = Vault.open(server.sealedKey)
}

/** AES-GCM with a key that stays in the Android Keystore. */
object Vault {
    private const val ALIAS = "quark-device-keys"
    private const val STORE = "AndroidKeyStore"

    private fun secret(): SecretKey {
        val store = KeyStore.getInstance(STORE).apply { load(null) }
        (store.getEntry(ALIAS, null) as? KeyStore.SecretKeyEntry)?.let { return it.secretKey }
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, STORE)
        generator.init(
            KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build(),
        )
        return generator.generateKey()
    }

    fun seal(text: String): String {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, secret())
        val sealed = cipher.iv + cipher.doFinal(text.toByteArray(Charsets.UTF_8))
        return Base64.encodeToString(sealed, Base64.NO_WRAP)
    }

    fun open(sealed: String): String? = try {
        val bytes = Base64.decode(sealed, Base64.NO_WRAP)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, secret(), GCMParameterSpec(128, bytes, 0, 12))
        String(cipher.doFinal(bytes, 12, bytes.size - 12), Charsets.UTF_8)
    } catch (_: Exception) {
        null
    }
}
