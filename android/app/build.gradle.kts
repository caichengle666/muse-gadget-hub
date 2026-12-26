plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

// The version comes from the Python package, so the APK and the daemon agree.
val pkgVersion: String = Regex("__version__ = \"([^\"]+)\"")
    .find(rootDir.resolve("../musegadget/__init__.py").readText())!!.groupValues[1]

// versionCode = major*10_000_000 + minor*100_000 + patch*100 + build (build: -PmuseBuild=0..99,
// for a rebuild of the same version). 0.2.4 -> 200400, above the 20400 the old scheme gave
// 0.2.4, so this build installs over every APK released so far. Suffixes ("rc1", ".dev0") are
// ignored; out-of-range parts fail the build instead of silently wrapping.
fun museVersionCode(version: String, build: Int): Int {
    val parts = Regex("\\d+").findAll(version.substringBefore('-').substringBefore('+')).map { it.value.toInt() }.take(3).toList()
    require(parts.isNotEmpty()) { "no version number in '$version'" }
    val (major, minor, patch) = (parts + listOf(0, 0, 0)).take(3)
    require(major in 0..209 && minor in 0..99 && patch in 0..999 && build in 0..99) {
        "version $version / build $build does not fit the versionCode scheme"
    }
    // Pre-releases count up so each installs over the last: 0.2.13rc7 -> ..07, the final -> ..50
    // (above every rc of its version, below the next version's rc1).
    val rc = Regex("(?:rc|a|b|c)(\\d+)$", RegexOption.IGNORE_CASE).find(version)?.groupValues?.get(1)?.toInt()
    val step = if (rc != null) { require(rc in 1..49) { "pre-release number $rc must be 1..49" }; rc } else 50
    require(step + build <= 99) { "build $build too large for $version" }
    val code = major * 10_000_000 + minor * 100_000 + patch * 100 + step + build
    // Last code of the old scheme (0.2.4 -> 20400): never go below it, or updates stop installing.
    check(code > 20_400) { "versionCode $code must stay above 20400 (released 0.2.4)" }
    return code
}

// -PmuseAbi32=true builds the 32-bit ARM APK (armeabi-v7a: older TVs and displays).
// Chaquopy ships 32-bit ABIs only for Python 3.11 and older, so that build uses 3.11.
val abi32: Boolean = (findProperty("museAbi32") as String?) == "true"

android {
    namespace = "com.musegadget.hub"
    compileSdk = 35
    defaultConfig {
        applicationId = "com.musegadget.hub"
        minSdk = 24
        targetSdk = 35
        versionName = pkgVersion
        versionCode = museVersionCode(pkgVersion, (findProperty("museBuild") as String?)?.toInt() ?: 0)
        ndk { abiFilters += if (abi32) listOf("armeabi-v7a") else listOf("arm64-v8a", "x86_64") }
    }
    // Release signing key from ~/.gradle/gradle.properties (or -P): museKeystore,
    // museKeystorePassword, museKeyAlias. Kept out of the repo; one key for every
    // release, so a new APK installs over the old one. Without it: debug signing.
    val keystore = (findProperty("museKeystore") as String?)?.let { file(it) }
    signingConfigs {
        if (keystore != null) {
            create("release") {
                storeFile = keystore
                storePassword = findProperty("museKeystorePassword") as String
                keyAlias = (findProperty("museKeyAlias") as String?) ?: "muse-gadget"
                keyPassword = findProperty("museKeystorePassword") as String
            }
        }
    }
    buildTypes {
        getByName("release") {
            isMinifyEnabled = false
            signingConfig = signingConfigs.findByName("release") ?: signingConfigs.getByName("debug")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
    // The relay Worker's code (部署说明与代码), copied in by syncRelayWorker below.
    sourceSets { getByName("main") { assets.srcDir(layout.buildDirectory.dir("relay-assets")) } }
}

dependencies {
    // screen.ocr: Google ML Kit text recognition with the Chinese script model bundled in the
    // APK (reads Chinese, English and digits on the phone: no model download, no Google Play).
    implementation("com.google.mlkit:text-recognition-chinese:16.0.1")
}

// The daemon's Python: the same package the PC runs, copied in at build time.
val syncPython by tasks.registering(Sync::class) {
    from(rootDir.resolve("..")) {
        include("musegadget/**", "token_wizard.py")
        exclude("**/__pycache__/**")
    }
    into(layout.buildDirectory.dir("python-src"))
}
tasks.named("preBuild") { dependsOn(syncPython) }

// The relay Worker's source for 部署说明与代码: repo relay-worker/worker.js (the one copy, also
// embedded in the Windows GUI) lands in the APK as assets/relay-worker/worker.js.
val syncRelayWorker by tasks.registering(Sync::class) {
    from(rootDir.resolve("../relay-worker")) { include("worker.js") }
    into(layout.buildDirectory.dir("relay-assets/relay-worker"))
}
tasks.named("preBuild") { dependsOn(syncRelayWorker) }
tasks.matching { it.name.startsWith("merge") && it.name.endsWith("Assets") }
    .configureEach { dependsOn(syncRelayWorker) }

chaquopy {
    defaultConfig {
        version = if (abi32) "3.11" else "3.13"
        pip {
            install("cryptography==42.0.8")
            install("websockets>=15")
            install("python-socks[asyncio]")
        }
    }
    sourceSets {
        getByName("main") {
            srcDir(layout.buildDirectory.dir("python-src"))
        }
    }
}

tasks.matching { it.name.startsWith("merge") && it.name.endsWith("PythonSources") }
    .configureEach { dependsOn(syncPython) }
