import java.util.Properties

plugins {
    id("com.android.application")
    id("com.chaquo.python")
    id("org.jetbrains.kotlin.plugin.compose")
}

val repoRoot = rootProject.projectDir.parentFile

val keystorePropertiesFile = rootProject.file("keystore.properties")
val keystoreProperties = Properties().apply {
    if (keystorePropertiesFile.exists()) {
        keystorePropertiesFile.inputStream().use { load(it) }
    }
}

fun signingValue(propertyName: String, envName: String): String? =
    System.getenv(envName)?.takeIf { it.isNotBlank() }
        ?: keystoreProperties.getProperty(propertyName)?.takeIf { it.isNotBlank() }

val releaseStoreFile = signingValue("storeFile", "CDZ_KEYSTORE_FILE")
val releaseStorePassword = signingValue("storePassword", "CDZ_KEYSTORE_PASSWORD")
val releaseKeyAlias = signingValue("keyAlias", "CDZ_KEY_ALIAS")
val releaseKeyPassword = signingValue("keyPassword", "CDZ_KEY_PASSWORD")
val hasReleaseSigning = listOf(
    releaseStoreFile,
    releaseStorePassword,
    releaseKeyAlias,
    releaseKeyPassword,
).all { !it.isNullOrBlank() }

android {
    namespace = "com.acturus1.cdzmesh"
    compileSdk = 37
    compileSdkMinor = 2

    defaultConfig {
        applicationId = "com.acturus1.cdzmesh"
        minSdk = 24
        targetSdk = 36
        versionCode = 2501
        versionName = "2.5.1"

        ndk {
            abiFilters += listOf("arm64-v8a")
        }
    }

    androidResources {
        // Материалы AndroidX тянут переводы десятков языков; приложению
        // достаточно русского и английского.
        localeFilters += listOf("ru", "en")
    }

    signingConfigs {
        if (hasReleaseSigning) {
            create("release") {
                val storePath = releaseStoreFile!!
                storeFile = if (File(storePath).isAbsolute) {
                    File(storePath)
                } else {
                    rootProject.file(storePath)
                }
                storePassword = releaseStorePassword
                keyAlias = releaseKeyAlias
                keyPassword = releaseKeyPassword
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro",
            )
            // Без релизного ключа собираем сжатый APK с отладочной
            // подписью, чтобы его можно было установить на телефон.
            signingConfig = if (hasReleaseSigning) {
                signingConfigs.getByName("release")
            } else {
                signingConfigs.getByName("debug")
            }
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    buildFeatures {
        compose = true
    }

    packaging {
        resources {
            excludes += "/META-INF/{AL2.0,LGPL2.1}"
        }
        // Сжимать .so внутри APK: файл для передачи становится меньше,
        // но при установке библиотеки распаковываются в память устройства.
        jniLibs {
            useLegacyPackaging = true
        }
    }
}

chaquopy {
    defaultConfig {
        version = "3.14"
        pip {
            install("requests>=2.31.3")
            install("python-dotenv>=1.0.0")
        }
    }
    sourceSets {
        getByName("main") {
            srcDir(layout.buildDirectory.dir("generated/python").get().asFile.absolutePath)
        }
    }
}

val syncPythonSources by tasks.registering(Sync::class) {
    description = "Копирует cdz.py и cdz_mobile.py из корня репозитория в APK"
    from(repoRoot.resolve("cdz.py"), repoRoot.resolve("cdz_mobile.py"))
    into(layout.buildDirectory.dir("generated/python"))
}

tasks.matching {
    it.name != "syncPythonSources" &&
        (it.name.contains("Python") || it.name.contains("Chaquopy"))
}.configureEach {
    dependsOn(syncPythonSources)
}
tasks.named("preBuild") {
    dependsOn(syncPythonSources)
}

dependencies {
    implementation(platform("androidx.compose:compose-bom:2026.12.00"))
    implementation("androidx.activity:activity-compose:1.13.0")
    implementation("androidx.core:core-ktx:1.19.1")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.11.1")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.11.1")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.11.1")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.material3:material3")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.11.0")
    debugImplementation("androidx.compose.ui:ui-tooling")
}
