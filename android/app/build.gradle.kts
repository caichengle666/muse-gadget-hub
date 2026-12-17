plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

// The version comes from the Python package, so the APK and the daemon agree.
val pkgVersion: String = Regex("__version__ = \"([^\"]+)\"")
    .find(rootDir.resolve("../musegadget/__init__.py").readText())!!.groupValues[1]

android {
    namespace = "com.musegadget.hub"
    compileSdk = 35
    defaultConfig {
        applicationId = "com.musegadget.hub"
        minSdk = 24
        targetSdk = 35
        versionName = pkgVersion
        // Two spare digits (0.2.3 -> 20300) so a rebuild can always be installed over an older one.
        versionCode = pkgVersion.split(".").fold(0) { acc, part -> acc * 100 + part.toInt() } * 100
        ndk { abiFilters += listOf("arm64-v8a", "x86_64") }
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

chaquopy {
    defaultConfig {
        version = "3.13"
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
