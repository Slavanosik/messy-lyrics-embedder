plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

android {
    namespace = "io.github.slavanosik.messylyricsembedder"
    compileSdk = 35
    buildToolsVersion = "35.0.0"

    defaultConfig {
        applicationId = "io.github.slavanosik.messylyricsembedder"
        minSdk = 26
        targetSdk = 35
        versionCode = 200
        versionName = "2.0.0"

        ndk {
            abiFilters += listOf("arm64-v8a", "armeabi-v7a")
        }
    }

    signingConfigs {
        val storePath = System.getenv("SIGNING_STORE_FILE")?.trim().orEmpty()
        if (storePath.isNotEmpty()) {
            create("release") {
                storeFile = file(storePath)
                storePassword = System.getenv("SIGNING_STORE_PASSWORD") ?: ""
                keyAlias = System.getenv("SIGNING_KEY_ALIAS") ?: ""
                keyPassword = System.getenv("SIGNING_KEY_PASSWORD") ?: ""
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.findByName("release") ?: signingConfigs.getByName("debug")
        }
    }

    buildFeatures {
        viewBinding = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }
}

chaquopy {
    defaultConfig {
        version = "3.10"
        findProperty("chaquopy.buildPython")?.toString()?.takeIf { it.isNotBlank() }?.let {
            buildPython(it)
        }
        pip {
            install("mutagen>=1.47.0")
            install("requests>=2.31.0")
        }
    }
}

val syncEmbedLyrics by tasks.registering(Copy::class) {
    val rootScript = file("../../embed_lyrics.py")
    onlyIf { rootScript.exists() }
    from(rootScript)
    into(file("src/main/python"))
}

tasks.named("preBuild") {
    dependsOn(syncEmbedLyrics)
}

tasks.matching { it.name.startsWith("merge") && it.name.endsWith("PythonSources") }.configureEach {
    dependsOn(syncEmbedLyrics)
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("com.google.android.material:material:1.12.0")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.7")
}
