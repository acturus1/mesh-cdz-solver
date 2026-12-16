package com.acturus1.cdzmesh

import org.json.JSONArray
import org.json.JSONObject

private fun JSONObject.hasValue(key: String): Boolean =
    has(key) && !isNull(key) && opt(key) != JSONObject.NULL

internal fun JSONObject.optNullableString(key: String): String? {
    if (!hasValue(key)) return null
    val value = opt(key)?.toString() ?: return null
    return value.takeUnless { it == "null" }
}

internal fun JSONObject.optStringOrEmpty(key: String): String =
    optNullableString(key) ?: ""

internal fun JSONObject.optNullableInt(key: String): Int? {
    if (!hasValue(key)) return null
    return when (val value = opt(key)) {
        is Number -> value.toInt()
        is String -> value.toIntOrNull()
        else -> null
    }
}

internal fun JSONObject.optNullableLong(key: String): Long? {
    if (!hasValue(key)) return null
    return when (val value = opt(key)) {
        is Number -> value.toLong()
        is String -> value.toLongOrNull()
        else -> null
    }
}

internal fun JSONObject.optNullableBoolean(key: String): Boolean? {
    if (!hasValue(key)) return null
    return when (val value = opt(key)) {
        is Boolean -> value
        is String -> value.toBooleanStrictOrNull()
        else -> null
    }
}

internal fun JSONObject.optAnyString(key: String): String? {
    if (!hasValue(key)) return null
    return opt(key)?.toString()?.takeUnless { it == "null" || it.isBlank() }
}

data class TokenStatus(
    val hasToken: Boolean,
    val refreshToken: Boolean,
    val secondsLeft: Long?,
    val expiryText: String,
    val status: String,
    val label: String,
    val refreshLink: String,
) {
    val isUsable: Boolean
        get() = hasToken && status != "expired"

    val refreshModeLabel: String
        get() = if (refreshToken) "автообновление" else "без автообновления"

    companion object {
        fun fromJson(json: JSONObject): TokenStatus = TokenStatus(
            hasToken = json.optBoolean("has_token", false),
            refreshToken = json.optBoolean("refresh_token", false),
            secondsLeft = json.optNullableLong("seconds_left"),
            expiryText = json.optStringOrEmpty("expiry_text"),
            status = json.optStringOrEmpty("status"),
            label = json.optStringOrEmpty("label").ifBlank { "Токен не задан" },
            refreshLink = json.optStringOrEmpty("refresh_link"),
        )
    }
}

data class CheckTokenResult(
    val status: TokenStatus,
    val profileId: String,
    val personId: String,
    val message: String,
)

data class CdzProgress(
    val status: String,
    val statusText: String,
    val attemptsUsed: Int?,
    val attemptsMax: Int?,
    val bestGot: Int?,
    val bestMax: Int?,
    val lastGot: Int?,
    val lastMax: Int?,
    val completedCount: Int,
    val openCount: Int,
) {
    val scoreGot: Int?
        get() = bestGot ?: lastGot

    val scoreMax: Int?
        get() = if (bestGot != null) bestMax else lastMax

    companion object {
        fun fromJson(json: JSONObject): CdzProgress = CdzProgress(
            status = json.optStringOrEmpty("status"),
            statusText = json.optStringOrEmpty("status_text"),
            attemptsUsed = json.optNullableInt("attempts_used"),
            attemptsMax = json.optNullableInt("attempts_max"),
            bestGot = json.optNullableInt("best_got"),
            bestMax = json.optNullableInt("best_max"),
            lastGot = json.optNullableInt("last_got"),
            lastMax = json.optNullableInt("last_max"),
            completedCount = json.optInt("completed_count", 0),
            openCount = json.optInt("open_count", 0),
        )
    }
}

data class CdzItem(
    val index: Int,
    val eventDate: String,
    val subject: String,
    val title: String,
    val homeworkEntryId: Long,
    val materialUuid: String,
    val description: String,
    val eventId: Long?,
    val progress: CdzProgress? = null,
) {
    val itemKey: String
        get() = "$homeworkEntryId:$materialUuid"

    fun toJson(): JSONObject = JSONObject().apply {
        put("index", index)
        put("event_date", eventDate)
        put("subject", subject)
        put("title", title)
        put("homework_entry_id", homeworkEntryId)
        put("material_uuid", materialUuid)
        put("description", description)
        if (eventId != null) put("event_id", eventId) else put("event_id", JSONObject.NULL)
    }

    companion object {
        fun fromJson(json: JSONObject): CdzItem = CdzItem(
            index = json.optNullableInt("index") ?: 0,
            eventDate = json.optStringOrEmpty("event_date"),
            subject = json.optStringOrEmpty("subject").ifBlank { "Без предмета" },
            title = json.optStringOrEmpty("title").ifBlank { "ЦДЗ" },
            homeworkEntryId = json.optNullableLong("homework_entry_id") ?: 0L,
            materialUuid = json.optStringOrEmpty("material_uuid"),
            description = json.optStringOrEmpty("description"),
            eventId = json.optNullableLong("event_id"),
            progress = json.optJSONObject("progress")
                ?.let(CdzProgress::fromJson),
        )
    }
}

data class AttemptTask(
    val number: Int,
    val taskId: String,
    val type: String,
    val typeLabel: String,
    val question: String,
    val detail: String,
    val instruction: String,
    val answered: Boolean,
    val answerText: String,
) {
    companion object {
        fun fromJson(json: JSONObject): AttemptTask = AttemptTask(
            number = json.optNullableInt("number") ?: 0,
            taskId = json.optStringOrEmpty("task_id"),
            type = json.optStringOrEmpty("type"),
            typeLabel = json.optStringOrEmpty("type_label"),
            question = json.optStringOrEmpty("question"),
            detail = json.optStringOrEmpty("detail"),
            instruction = json.optStringOrEmpty("instruction"),
            answered = json.optBoolean("answered", false),
            answerText = json.optStringOrEmpty("answer_text"),
        )
    }
}

data class AttemptSnapshot(
    val savePath: String,
    val challengeId: String,
    val attemptId: String?,
    val subject: String,
    val title: String,
    val eventDate: String,
    val itemKey: String,
    val savedAt: String,
    val answeredCount: Int,
    val total: Int,
    val tasks: List<AttemptTask>,
) {
    companion object {
        fun fromJson(json: JSONObject): AttemptSnapshot {
            val tasks = mutableListOf<AttemptTask>()
            val array: JSONArray? = json.optJSONArray("tasks")
            if (array != null) {
                for (i in 0 until array.length()) {
                    val task = array.optJSONObject(i) ?: continue
                    tasks += AttemptTask.fromJson(task)
                }
            }
            val savePath = json.optStringOrEmpty("save_path")
            val itemKey = json.optStringOrEmpty("item_key").let {
                if (it.isBlank() || it == "0:") "attempt:$savePath" else it
            }
            return AttemptSnapshot(
                savePath = savePath,
                challengeId = json.optStringOrEmpty("challenge_id"),
                attemptId = json.optAnyString("attempt_id"),
                subject = json.optStringOrEmpty("subject"),
                title = json.optStringOrEmpty("title"),
                eventDate = json.optStringOrEmpty("event_date"),
                itemKey = itemKey,
                savedAt = json.optStringOrEmpty("saved_at"),
                answeredCount = json.optNullableInt("answered_count") ?: 0,
                total = json.optNullableInt("total") ?: tasks.size,
                tasks = tasks,
            )
        }
    }
}

enum class JobKind {
    MANUAL,
    AUTO_NEW,
    AUTO_EXISTING,
}

enum class JobStatus {
    QUEUED,
    RUNNING,
    DONE,
    ERROR,
}

data class Job(
    val id: Long,
    val kind: JobKind,
    val subject: String,
    val title: String,
    val itemKey: String,
    val savePath: String? = null,
    val challengeId: String? = null,
    val attemptId: String? = null,
    val status: JobStatus = JobStatus.QUEUED,
    val stage: String = "В очереди",
    val error: String? = null,
    val startedAtMs: Long? = null,
    val finishedAtMs: Long? = null,
    val answered: Int? = null,
    val total: Int? = null,
    val message: String? = null,
    val itemJson: String? = null,
    val durationMinutes: Double = 0.0,
    val durationJitterMinutes: Double = 0.0,
    val taskNumbers: String? = null,
    val skipTaskNumbers: String? = null,
) {
    val isActive: Boolean
        get() = status == JobStatus.QUEUED || status == JobStatus.RUNNING

    val isAuto: Boolean
        get() = kind != JobKind.MANUAL

    val headerTitle: String
        get() = listOf(subject, title).filter { it.isNotBlank() }.joinToString(" — ").ifBlank { title.ifBlank { "ЦДЗ" } }

    val modeLabel: String
        get() = when (kind) {
            JobKind.MANUAL -> "Решить тест"
            JobKind.AUTO_NEW -> "Авторешение"
            JobKind.AUTO_EXISTING -> "Авторешение"
        }

    val statusLabel: String
        get() = when (status) {
            JobStatus.QUEUED -> "В очереди"
            JobStatus.RUNNING -> "Выполняется"
            JobStatus.DONE -> "Готово"
            JobStatus.ERROR -> "Ошибка"
        }
}

fun formatElapsed(ms: Long): String {
    val total = (ms.coerceAtLeast(0L)) / 1000L
    val hours = total / 3600L
    val minutes = (total % 3600L) / 60L
    val seconds = total % 60L
    return if (hours > 0) {
        "$hours:${minutes.toString().padStart(2, '0')}:${seconds.toString().padStart(2, '0')}"
    } else {
        "$minutes:${seconds.toString().padStart(2, '0')}"
    }
}

sealed interface RepoEvent {
    data class ManualReady(
        val savePath: String,
        val subject: String,
        val title: String,
    ) : RepoEvent

    data class AutoFinished(
        val jobId: Long,
        val savePath: String?,
        val message: String,
    ) : RepoEvent

    data class JobFailed(
        val jobId: Long,
        val message: String,
        val manual: Boolean,
    ) : RepoEvent
}
