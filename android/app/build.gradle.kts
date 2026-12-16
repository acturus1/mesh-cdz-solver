import java.util.Properties
import java.util.zip.ZipEntry
import java.util.zip.ZipFile
import java.util.zip.ZipOutputStream

// Модули стандартной библиотеки Python, которые приложение не импортирует.
// Список сверен с фактическим sys.modules после import cdz: всё, что нужно
// requests, urllib3, dotenv и самому cdz.py, здесь отсутствует.
val prunedStdlibModules = setOf(
    "asyncio",
    "multiprocessing",
    "unittest",
    "xml",
    "xmlrpc",
    "_pyrepl",
    "pdb",
    "pydoc",
    "pydoc_data",
    "doctest",
    "bdb",
    "imaplib",
    "mailbox",
    "pickletools",
    "ctypes",
    "tarfile",
    "sqlite3",
    "decimal",
    "_pydecimal",
    "wsgiref",
    "smtplib",
    "ftplib",
    "socketserver",
    "venv",
    "ensurepip",
    "modulefinder",
    "plistlib",
    "tomllib",
    "statistics",
    "difflib",
    "configparser",
    "optparse",
    "webbrowser",
    "wave",
    "gzip",
    "csv",
    "zoneinfo",
    "fractions",
    "numbers",
    "subprocess",
    "profile",
    "pstats",
    "trace",
    "compileall",
    "symtable",
    "html",
    "dbm",
    "shelve",
    "_pyio",
    "sysconfig",
    "_sysconfigdata__android_aarch64-linux-android",
    "_sysconfigdata__android_x86_64-linux-android",
)

// Нативные расширения под удалённые модули и тестовые заглушки CPython.
val prunedNativeModules = setOf(
    "_sqlite3",
    "_decimal",
    "pyexpat",
    "_elementtree",
    "_asyncio",
    "_statistics",
    "_lsprof",
    "_posixsubprocess",
    "_zoneinfo",
    "_csv",
    "_remote_debugging",
    "xxsubtype",
    "xxlimited",
    "xxlimited_35",
    "_xxtestfuzz",
)

private fun pruneImy(file: File, modules: Set<String>) {
    if (!file.isFile) return
    val temp = File(file.parentFile, file.name + ".tmp")
    ZipFile(file).use { zip ->
        ZipOutputStream(temp.outputStream().buffered()).use { out ->
            val entries = zip.entries()
            while (entries.hasMoreElements()) {
                val entry = entries.nextElement()
                if (entry.isDirectory) continue
                val topLevel = entry.name.substringBefore('/')
                val module = topLevel.removeSuffix(".pyc").substringBefore('.')
                if (module in modules) continue
                out.putNextEntry(ZipEntry(entry.name).apply { time = entry.time })
                zip.getInputStream(entry).use { it.copyTo(out) }
                out.closeEntry()
            }
        }
    }
    if (!temp.renameTo(file)) {
        temp.copyTo(file, overwrite = true)
        temp.delete()
    }
}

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
        versionCode = 2500
        versionName = "2.5.0"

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
            // sqlite3 приложению не нужен: убираем и модуль, и саму библиотеку.
            excludes += "**/libsqlite3_python.so"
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

androidComponents {
    onVariants { variant ->
        val capitalized = variant.name.replaceFirstChar { it.uppercase() }
        val miscDir = layout.buildDirectory
            .dir("python/assets/misc/${variant.name}").get().asFile
        // Врезаем лишние модули прямо в конце генерации ассетов Chaquopy,
        // чтобы задача видела уже урезанный результат и не перезапускалась
        // на каждом билде из-за изменённых выходных файлов.
        tasks.matching {
            it.name == "generate${capitalized}PythonMiscAssets"
        }.configureEach {
            doLast {
                pruneImy(
                    File(miscDir, "chaquopy/stdlib-common.imy"),
                    prunedStdlibModules,
                )
                pruneImy(
                    File(miscDir, "chaquopy/stdlib-arm64-v8a.imy"),
                    prunedNativeModules,
                )
                val bootstrapNative = File(
                    miscDir,
                    "chaquopy/bootstrap-native/arm64-v8a",
                )
                bootstrapNative.listFiles()?.forEach { file ->
                    if (file.name.startsWith("_ctypes.") ||
                        file.name.startsWith("mmap.")
                    ) {
                        file.delete()
                    }
                }
            }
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
