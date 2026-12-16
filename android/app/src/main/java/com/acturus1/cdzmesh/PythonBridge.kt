package com.acturus1.cdzmesh

import android.content.Context
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import org.json.JSONObject

class BridgeException(
    message: String,
    val payload: JSONObject? = null,
) : Exception(message)

/**
 * Тонкая обёртка над модулем cdz_mobile.py.
 * Все методы Python возвращают JSON-строки, поэтому обмен идёт через JSONObject.
 */
class PythonBridge(context: Context) {
    private val appContext = context.applicationContext

    private val module: PyObject by lazy(LazyThreadSafetyMode.SYNCHRONIZED) {
        try {
            if (!Python.isStarted()) {
                Python.start(AndroidPlatform(appContext))
            }
            val mod = Python.getInstance().getModule("cdz_mobile")
            val raw = mod.callAttr("configure", appContext.filesDir.absolutePath).toString()
            val result = JSONObject(raw)
            if (!result.optBoolean("ok", false)) {
                throw BridgeException(
                    result.optNullableString("error") ?: "Не удалось инициализировать Python."
                )
            }
            mod
        } catch (e: BridgeException) {
            throw e
        } catch (e: Exception) {
            throw BridgeException(
                e.message?.takeIf { it.isNotBlank() } ?: "Не удалось запустить Python."
            )
        }
    }

    fun call(method: String, vararg args: Any?): JSONObject {
        val raw = try {
            module.callAttr(method, *args).toString()
        } catch (e: BridgeException) {
            throw e
        } catch (e: Exception) {
            throw BridgeException(
                e.message?.takeIf { it.isNotBlank() }
                    ?: "Ошибка выполнения Python-метода $method."
            )
        }
        val json = try {
            JSONObject(raw)
        } catch (e: Exception) {
            throw BridgeException(
                "Python вернул некорректный ответ ($method): ${raw.take(300)}"
            )
        }
        if (!json.optBoolean("ok", false)) {
            throw BridgeException(
                json.optNullableString("error")?.takeIf { it.isNotBlank() }
                    ?: "Неизвестная ошибка Python ($method).",
                json,
            )
        }
        return json
    }
}
