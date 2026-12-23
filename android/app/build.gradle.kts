import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// The app carries Quark's own version (pyproject.toml), so a Quark release and its app match.
val quarkVersion: String = Regex("""(?m)^version\s*=\s*"([^"]+)"""")
    .find(rootDir.resolve("../pyproject.toml").readText())!!.groupValues[1]

// 0.11.2 -> 1102; 1.4.0 -> 10400. Pre-releases (0.11.0rc1) count as their release.
fun versionCodeOf(version: String): Int {
    val parts = version.split(".").map { part -> part.takeWhile { it.isDigit() }.ifEmpty { "0" }.toInt() }
    val (major, minor, patch) = (parts + listOf(0, 0, 0)).take(3)
    return major * 10000 + minor * 100 + patch
}

// The release key: from keystore.properties (never committed) or the environment (CI secrets).
// See android/README.md, "Signing key".
val signing = Properties().apply {
    val file = rootDir.resolve("keystore.properties")
    if (file.isFile) file.inputStream().use { load(it) }
}
fun signingValue(name: String, env: String): String? = signing.getProperty(name) ?: System.getenv(env)

android {
    namespace = "io.github.rmoya81.quark"
    compileSdk = 36

    defaultConfig {
        applicationId = "io.github.rmoya81.quark"
        minSdk = 28
        targetSdk = 36
        versionCode = (findProperty("quark.versionCode") as String?)?.toInt() ?: versionCodeOf(quarkVersion)
        versionName = (findProperty("quark.versionName") as String?) ?: quarkVersion
        // Where the app looks for a newer version of itself (android/README.md, "Updates").
        buildConfigField(
            "String", "UPDATE_MANIFEST",
            "\"" + ((findProperty("quark.updateManifest") as String?)
                ?: "https://github.com/rmoya81/Quark/releases/latest/download/quark-android.json") + "\"",
        )
        // The only place an update may be downloaded from (unless the manifest URL is overridden).
        buildConfigField(
            "String", "UPDATE_PREFIX",
            "\"" + ((findProperty("quark.updatePrefix") as String?)
                ?: "https://github.com/rmoya81/Quark/releases/download/") + "\"",
        )
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
    }

    signingConfigs {
        val store = signingValue("storeFile", "QUARK_ANDROID_KEYSTORE")
        if (store != null) {
            create("release") {
                storeFile = file(store)
                storePassword = signingValue("storePassword", "QUARK_ANDROID_KEYSTORE_PASSWORD")
                keyAlias = signingValue("keyAlias", "QUARK_ANDROID_KEY_ALIAS")
                keyPassword = signingValue("keyPassword", "QUARK_ANDROID_KEY_PASSWORD")
            }
        }
    }

    // Two builds of the same app. "github": the one on GitHub Releases, which updates itself and
    // has a notices distributor built in (Google's push service). "fdroid": what F-Droid builds
    // from source: no Google library and no self-update (F-Droid updates it); notices go through
    // a UnifiedPush app such as ntfy. See android/README.md, "F-Droid".
    flavorDimensions += "store"
    productFlavors {
        create("github") {
            dimension = "store"
            isDefault = true
            buildConfigField("boolean", "SELF_UPDATE", "true")
        }
        create("fdroid") {
            dimension = "store"
            buildConfigField("boolean", "SELF_UPDATE", "false")
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            signingConfig = signingConfigs.findByName("release")
        }
        debug {
            applicationIdSuffix = ".debug"
            versionNameSuffix = "-debug"
        }
    }

    buildFeatures {
        buildConfig = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    packaging {
        resources.excludes += setOf("META-INF/*.version", "META-INF/LICENSE*", "META-INF/NOTICE*", "kotlin/**")
    }

    dependenciesInfo {
        // No Google-encrypted dependency block in the APK: F-Droid and reproducible builds want it out.
        includeInApk = false
        includeInBundle = false
    }

    lint {
        abortOnError = true
        disable += setOf("GradleDependency", "NewerVersionAvailable", "AndroidGradlePluginVersion", "OldTargetApi")
    }
}

kotlin {
    compilerOptions {
        jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17)
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.17.0")
    implementation("androidx.activity:activity-ktx:1.11.0")
    implementation("androidx.webkit:webkit:1.14.0")
    implementation("org.unifiedpush.android:connector:3.3.6")
    // Notices with nothing else to install: Web Push through the phone's Google Play services
    // (no Firebase project or SDK; LGPL, no proprietary code). ntfy & co. stay as an option.
    // Only in the GitHub build: F-Droid takes no library that talks to Google's services.
    "githubImplementation"("org.unifiedpush.android:embedded-fcm-distributor:3.1.0")
    implementation("com.journeyapps:zxing-android-embedded:4.3.0") { isTransitive = false }
    implementation("com.google.zxing:core:3.5.3")
    // The relay's WebSocket (RelayTunnel.kt); TLS inside it is the platform's.
    implementation("com.squareup.okhttp3:okhttp:4.12.0")

    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20250517")

    androidTestImplementation("androidx.test:runner:1.7.0")
    androidTestImplementation("androidx.test:rules:1.7.0")
    androidTestImplementation("androidx.test.ext:junit:1.3.0")
}
