package com.acturus1.cdzmesh

import android.content.Context
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

class CdzRepository private constructor(context: Context) {
    private val appContext = context.applicationContext
    private val bridge by lazy { PythonBridge(appContext) }
    private val ioScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val lock = Any()

    private val _jobs = MutableStateFlow<List<Job>>(emptyList())
    val jobs: StateFlow<List<Job>> = _jobs.asStateFlow()

    private val _events = MutableSharedFlow<RepoEvent>(extraBufferCapacity = 32)
    val events: SharedFlow<RepoEvent> = _events.asSharedFlow()

    private var nextJobId = 1L

    companion object {
        @Volatile
        private var instance: CdzRepository? = null

        fun get(context: Context): CdzRepository =
            instance ?: synchronized(this) {
                instance ?: CdzRepository(context.applicationContext).also { instance = it }
            }
    }

    private suspend fun <T> callBridge(
        method: String,
        vararg args: Any?,
        parse: (JSONObject) -> T,
    ): T = withContext(Dispatchers.IO) {
        parse(bridge.call(method, *args))
    }

    // ------------------------------------------------------------------
    // Токен
    // ------------------------------------------------------------------

    suspend fun getTokenStatus(): TokenStatus =
        callBridge("get_token_status") { TokenStatus.fromJson(it) }

    suspend fun getTokens(): Pair<String, String> =
        callBridge("get_tokens") {
            it.optStringOrEmpty("token") to it.optStringOrEmpty("refresh_token")
        }

    suspend fun saveToken(token: String, refreshToken: String): TokenStatus =
        callBridge("save_token", token, refreshToken) { TokenStatus.fromJson(it) }

    suspend fun checkToken(): CheckTokenResult =
        callBridge("check_token") {
            CheckTokenResult(
                status = TokenStatus.fromJson(it),
                profileId = it.optStringOrEmpty("profile_id"),
                personId = it.optStringOrEmpty("person_id"),
                message = it.optStringOrEmpty("message").ifBlank { "Токен в порядке." },
            )
        }

    // ------------------------------------------------------------------
    // Список ЦДЗ и попытки
    // ------------------------------------------------------------------

    suspend fun listCdz(dateFrom: String, dateTo: String): List<CdzItem> =
        callBridge("list_cdz", dateFrom, dateTo) { json ->
            val array = json.optJSONArray("items") ?: JSONArray()
            val result = mutableListOf<CdzItem>()
            for (i in 0 until array.length()) {
                val obj = array.optJSONObject(i) ?: continue
                result += CdzItem.fromJson(obj)
            }
            result
        }

    suspend fun loadAttempt(savePath: String): AttemptSnapshot =
        callBridge("load_attempt", savePath) { AttemptSnapshot.fromJson(it) }

    suspend fun sendAnswer(savePath: String, taskId: String, rawAnswer: String): String =
        callBridge("send_answer", savePath, taskId, rawAnswer) {
            it.optStringOrEmpty("message").ifBlank { "Ответ отправлен." }
        }

    suspend fun completeAttempt(savePath: String, challengeId: String): String =
        callBridge("complete_attempt", savePath, challengeId) {
            it.optStringOrEmpty("summary")
                .ifBlank { "Тест завершён, попытка отправлена на проверку." }
        }

    // ------------------------------------------------------------------
    // Фоновые задачи
    // ------------------------------------------------------------------

    private fun hasActiveKeyLocked(itemKey: String): Boolean =
        _jobs.value.any { it.isActive && it.itemKey == itemKey }

    private fun updateJob(jobId: Long, transform: (Job) -> Job) {
        _jobs.update { list ->
            list.map { job -> if (job.id == jobId) transform(job) else job }
        }
    }

    fun enqueueManual(item: CdzItem): Long {
        val job: Job
        synchronized(lock) {
            if (hasActiveKeyLocked(item.itemKey)) {
                throw BridgeException("Этот ЦДЗ уже выполняется или стоит в очереди.")
            }
            job = Job(
                id = nextJobId++,
                kind = JobKind.MANUAL,
                subject = item.subject,
                title = item.title,
                itemKey = item.itemKey,
                status = JobStatus.RUNNING,
                stage = "Запуск…",
                startedAtMs = System.currentTimeMillis(),
                itemJson = item.toJson().toString(),
            )
            _jobs.update { it + job }
        }
        TaskService.start(appContext)
        launchJob(job)
        return job.id
    }

    fun enqueueAutoNew(
        item: CdzItem,
        durationMinutes: Double = 0.0,
        durationJitterMinutes: Double = 0.0,
        taskNumbers: String? = null,
        skipTaskNumbers: String? = null,
    ): Long {
        val jobId: Long
        var startJob: Job? = null
        synchronized(lock) {
            if (hasActiveKeyLocked(item.itemKey)) {
                throw BridgeException("Этот ЦДЗ уже выполняется или стоит в очереди.")
            }
            val job = Job(
                id = nextJobId++,
                kind = JobKind.AUTO_NEW,
                subject = item.subject,
                title = item.title,
                itemKey = item.itemKey,
                status = JobStatus.QUEUED,
                stage = "В очереди",
                itemJson = item.toJson().toString(),
                durationMinutes = durationMinutes,
                durationJitterMinutes = durationJitterMinutes,
                taskNumbers = taskNumbers?.trim()?.takeIf { it.isNotEmpty() },
                skipTaskNumbers = skipTaskNumbers?.trim()?.takeIf { it.isNotEmpty() },
            )
            _jobs.update { it + job }
            jobId = job.id
            startJob = maybeStartNextAutoLocked()
        }
        TaskService.start(appContext)
        startJob?.let { launchJob(it) }
        return jobId
    }

    fun enqueueAutoExisting(
        snapshot: AttemptSnapshot,
        taskNumbers: String? = null,
        skipTaskNumbers: String? = null,
    ): Long {
        val jobId: Long
        var startJob: Job? = null
        synchronized(lock) {
            if (hasActiveKeyLocked(snapshot.itemKey)) {
                throw BridgeException("Этот ЦДЗ уже выполняется или стоит в очереди.")
            }
            val job = Job(
                id = nextJobId++,
                kind = JobKind.AUTO_EXISTING,
                subject = snapshot.subject,
                title = snapshot.title,
                itemKey = snapshot.itemKey,
                savePath = snapshot.savePath,
                challengeId = snapshot.challengeId.takeIf { it.isNotBlank() },
                attemptId = snapshot.attemptId,
                status = JobStatus.QUEUED,
                stage = "В очереди",
                taskNumbers = taskNumbers?.trim()?.takeIf { it.isNotEmpty() },
                skipTaskNumbers = skipTaskNumbers?.trim()?.takeIf { it.isNotEmpty() },
            )
            _jobs.update { it + job }
            jobId = job.id
            startJob = maybeStartNextAutoLocked()
        }
        TaskService.start(appContext)
        startJob?.let { launchJob(it) }
        return jobId
    }

    fun cancelQueued(jobId: Long) {
        synchronized(lock) {
            val target = _jobs.value.firstOrNull {
                it.id == jobId && it.isAuto && it.status == JobStatus.QUEUED
            } ?: return
            _jobs.update { list -> list.filterNot { it.id == target.id } }
        }
    }

    fun clearFinished() {
        _jobs.update { list -> list.filter { it.isActive } }
    }

    private fun maybeStartNextAutoLocked(): Job? {
        if (_jobs.value.any { it.isAuto && it.status == JobStatus.RUNNING }) {
            return null
        }
        val candidate = _jobs.value.firstOrNull {
            it.isAuto && it.status == JobStatus.QUEUED
        } ?: return null
        val started = candidate.copy(
            status = JobStatus.RUNNING,
            stage = "Выполняется…",
            startedAtMs = System.currentTimeMillis(),
        )
        _jobs.update { list ->
            list.map { if (it.id == started.id) started else it }
        }
        return started
    }

    private fun startNextQueuedAuto() {
        var next: Job? = null
        synchronized(lock) {
            next = maybeStartNextAutoLocked()
        }
        next?.let { launchJob(it) }
    }

    private fun launchJob(job: Job) {
        ioScope.launch {
            try {
                val result = when (job.kind) {
                    JobKind.MANUAL -> {
                        val itemJson = job.itemJson
                            ?: throw BridgeException("Нет данных ЦДЗ для ручного запуска.")
                        bridge.call("start_manual_attempt", itemJson)
                    }

                    JobKind.AUTO_NEW -> {
                        val itemJson = job.itemJson
                            ?: throw BridgeException("Нет данных ЦДЗ для auto-запуска.")
                        val payload = JSONObject().apply {
                            put("mode", "new")
                            put("item", JSONObject(itemJson))
                            put("complete_mode", "auto")
                            put("reanswer", false)
                            put("duration_minutes", job.durationMinutes)
                            put("duration_jitter_minutes", job.durationJitterMinutes)
                            job.taskNumbers?.let { put("task_numbers", it) }
                            job.skipTaskNumbers?.let { put("skip_task_numbers", it) }
                        }
                        bridge.call("run_auto_job", payload.toString())
                    }

                    JobKind.AUTO_EXISTING -> {
                        val payload = JSONObject().apply {
                            put("mode", "existing")
                            put("save_path", job.savePath ?: "")
                            put("challenge_id", job.challengeId ?: "")
                            put("complete_mode", "auto")
                            put("reanswer", false)
                            job.taskNumbers?.let { put("task_numbers", it) }
                            job.skipTaskNumbers?.let { put("skip_task_numbers", it) }
                        }
                        bridge.call("run_auto_job", payload.toString())
                    }
                }
                handleJobSuccess(job, result)
            } catch (e: Exception) {
                handleJobFailure(job, e)
            } finally {
                if (job.isAuto) {
                    startNextQueuedAuto()
                }
            }
        }
    }

    private fun handleJobSuccess(job: Job, json: JSONObject) {
        val savePath = json.optNullableString("save_path") ?: job.savePath
        val challengeId = json.optNullableString("challenge_id") ?: job.challengeId
        val attemptId = json.optAnyString("attempt_id") ?: job.attemptId
        val answered = json.optNullableInt("answered")
        val total = json.optNullableInt("total")
        val message = json.optStringOrEmpty("message")
        val subject = json.optStringOrEmpty("subject").ifBlank { job.subject }
        val title = json.optStringOrEmpty("title").ifBlank { job.title }
        val itemKey = json.optStringOrEmpty("item_key").ifBlank { job.itemKey }
        val finalStage = when (job.kind) {
            JobKind.MANUAL -> "Попытка создана"
            JobKind.AUTO_NEW, JobKind.AUTO_EXISTING ->
                if (answered != null && total != null) {
                    "Готово: ответов $answered/$total"
                } else {
                    "Готово"
                }
        }
        val now = System.currentTimeMillis()
        updateJob(job.id) {
            it.copy(
                status = JobStatus.DONE,
                stage = finalStage,
                itemKey = itemKey,
                savePath = savePath,
                challengeId = challengeId,
                attemptId = attemptId,
                answered = answered,
                total = total,
                message = message.ifBlank { finalStage },
                finishedAtMs = now,
            )
        }
        when (job.kind) {
            JobKind.MANUAL -> {
                if (!savePath.isNullOrBlank()) {
                    _events.tryEmit(RepoEvent.ManualReady(savePath, subject, title))
                }
            }

            JobKind.AUTO_NEW, JobKind.AUTO_EXISTING -> {
                _events.tryEmit(
                    RepoEvent.AutoFinished(
                        jobId = job.id,
                        savePath = savePath,
                        message = message.ifBlank { finalStage },
                    )
                )
            }
        }
    }

    private fun handleJobFailure(job: Job, error: Exception) {
        val message = error.message?.trim()?.takeIf { it.isNotBlank() }
            ?: "Неизвестная ошибка"
        val payload = (error as? BridgeException)?.payload
        val partialSavePath = payload?.optNullableString("save_path")
        val partialChallengeId = payload?.optNullableString("challenge_id")
        val partialAttemptId = payload?.optAnyString("attempt_id")
        val now = System.currentTimeMillis()
        updateJob(job.id) {
            it.copy(
                status = JobStatus.ERROR,
                stage = "Ошибка",
                error = message,
                message = message,
                savePath = partialSavePath ?: it.savePath,
                challengeId = partialChallengeId ?: it.challengeId,
                attemptId = partialAttemptId ?: it.attemptId,
                finishedAtMs = now,
            )
        }
        _events.tryEmit(
            RepoEvent.JobFailed(
                jobId = job.id,
                message = message,
                manual = job.kind == JobKind.MANUAL,
            )
        )
    }
}
