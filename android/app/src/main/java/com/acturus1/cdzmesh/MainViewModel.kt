package com.acturus1.cdzmesh

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Locale

enum class MainTab {
    CDZ,
    TASKS,
    SETTINGS,
}

enum class PeriodPreset(val label: String) {
    TODAY("Сегодня"),
    WEEK("Неделя"),
    TWO_WEEKS("14 дней"),
    MONTH("Месяц"),
}

data class AttemptDetail(
    val savePath: String,
    val taskNumber: Int? = null,
)

data class UiState(
    val tokenStatus: TokenStatus? = null,
    val tokenChecking: Boolean = false,
    val tokenSaving: Boolean = false,
    val preset: PeriodPreset = PeriodPreset.TWO_WEEKS,
    val dateFrom: String = "",
    val dateTo: String = "",
    val cdzItems: List<CdzItem> = emptyList(),
    val cdzLoading: Boolean = false,
    val cdzLoaded: Boolean = false,
    val cdzError: String? = null,
    val mainTab: MainTab = MainTab.CDZ,
    val attemptDetail: AttemptDetail? = null,
    val attempt: AttemptSnapshot? = null,
    val attemptLoading: Boolean = false,
    val attemptError: String? = null,
    val answerInput: String = "",
    val sendingAnswer: Boolean = false,
    val completing: Boolean = false,
    val completedAttempt: Boolean = false,
    val completionSummary: String? = null,
    val errorDialog: String? = null,
)

private fun isoDateWithOffset(offsetDays: Int): String {
    val calendar = Calendar.getInstance()
    calendar.add(Calendar.DAY_OF_YEAR, offsetDays)
    return SimpleDateFormat("yyyy-MM-dd", Locale.US).format(calendar.time)
}

private fun rangeForPreset(preset: PeriodPreset): Pair<String, String> = when (preset) {
    PeriodPreset.TODAY -> isoDateWithOffset(0) to isoDateWithOffset(0)
    PeriodPreset.WEEK -> isoDateWithOffset(-7) to isoDateWithOffset(7)
    PeriodPreset.TWO_WEEKS -> isoDateWithOffset(-14) to isoDateWithOffset(7)
    PeriodPreset.MONTH -> isoDateWithOffset(-15) to isoDateWithOffset(15)
}

class MainViewModel(application: Application) : AndroidViewModel(application) {
    private val repository = CdzRepository.get(application)
    val jobs: StateFlow<List<Job>> = repository.jobs

    private val _state = MutableStateFlow(initialState())
    val state: StateFlow<UiState> = _state.asStateFlow()

    private val _messages = MutableSharedFlow<String>(extraBufferCapacity = 16)
    val messages: SharedFlow<String> = _messages.asSharedFlow()

    init {
        refreshTokenStatus(notifyFailure = true)
        viewModelScope.launch {
            repository.events.collect { event -> handleRepoEvent(event) }
        }
        viewModelScope.launch {
            while (isActive) {
                delay(30_000)
                refreshTokenStatus(notifyFailure = false)
            }
        }
    }

    private fun initialState(): UiState {
        val (from, to) = rangeForPreset(PeriodPreset.TWO_WEEKS)
        return UiState(
            preset = PeriodPreset.TWO_WEEKS,
            dateFrom = from,
            dateTo = to,
        )
    }

    private fun errorMessage(error: Throwable): String =
        error.message?.trim()?.takeIf { it.isNotBlank() }
            ?: "Произошла неизвестная ошибка."

    private fun showError(message: String) {
        _state.update { it.copy(errorDialog = message) }
    }

    fun dismissError() {
        _state.update { it.copy(errorDialog = null) }
    }

    fun cancelQueued(jobId: Long) {
        repository.cancelQueued(jobId)
    }

    fun clearFinished() {
        repository.clearFinished()
    }

    private fun refreshTokenStatus(notifyFailure: Boolean) {
        viewModelScope.launch {
            try {
                val status = repository.getTokenStatus()
                _state.update { it.copy(tokenStatus = status) }
            } catch (e: Exception) {
                if (notifyFailure || _state.value.tokenStatus == null) {
                    if (notifyFailure) showError(errorMessage(e))
                }
            }
        }
    }

    // ------------------------------------------------------------------
    // Настройки / токен
    // ------------------------------------------------------------------

    suspend fun loadStoredTokens(): Pair<String, String> =
        try {
            repository.getTokens()
        } catch (e: Exception) {
            showError(errorMessage(e))
            "" to ""
        }

    fun saveToken(token: String, refreshToken: String) {
        if (_state.value.tokenSaving) return
        _state.update { it.copy(tokenSaving = true) }
        viewModelScope.launch {
            try {
                val status = repository.saveToken(token, refreshToken)
                _state.update {
                    it.copy(
                        tokenSaving = false,
                        tokenStatus = status,
                    )
                }
                _messages.tryEmit("Токен сохранён.")
            } catch (e: Exception) {
                _state.update { it.copy(tokenSaving = false) }
                showError(errorMessage(e))
            }
        }
    }

    fun checkToken() {
        if (_state.value.tokenChecking) return
        _state.update { it.copy(tokenChecking = true) }
        viewModelScope.launch {
            try {
                val result = repository.checkToken()
                _state.update {
                    it.copy(
                        tokenChecking = false,
                        tokenStatus = result.status,
                    )
                }
                _messages.tryEmit(result.message)
            } catch (e: Exception) {
                _state.update { it.copy(tokenChecking = false) }
                refreshTokenStatus(notifyFailure = false)
                showError(errorMessage(e))
            }
        }
    }

    // ------------------------------------------------------------------
    // Навигация
    // ------------------------------------------------------------------

    fun selectTab(tab: MainTab) {
        _state.update {
            it.copy(
                mainTab = tab,
                attemptDetail = null,
                attempt = null,
                attemptLoading = false,
                attemptError = null,
                answerInput = "",
                sendingAnswer = false,
                completing = false,
                completedAttempt = false,
                completionSummary = null,
            )
        }
    }

    fun openTasksTab() {
        selectTab(MainTab.TASKS)
    }

    fun selectPreset(preset: PeriodPreset) {
        val (from, to) = rangeForPreset(preset)
        _state.update {
            it.copy(
                preset = preset,
                dateFrom = from,
                dateTo = to,
                cdzItems = emptyList(),
                cdzLoaded = false,
                cdzError = null,
            )
        }
    }

    // ------------------------------------------------------------------
    // Список ЦДЗ
    // ------------------------------------------------------------------

    fun loadCdz() {
        if (_state.value.cdzLoading) return
        val snapshot = _state.value
        _state.update { it.copy(cdzLoading = true, cdzError = null) }
        viewModelScope.launch {
            try {
                val items = repository.listCdz(snapshot.dateFrom, snapshot.dateTo)
                _state.update {
                    it.copy(
                        cdzItems = items,
                        cdzLoading = false,
                        cdzLoaded = true,
                        cdzError = null,
                    )
                }
                _messages.tryEmit("Найдено ЦДЗ: ${items.size}")
                refreshTokenStatus(notifyFailure = false)
            } catch (e: Exception) {
                _state.update {
                    it.copy(
                        cdzLoading = false,
                        cdzLoaded = true,
                        cdzError = errorMessage(e),
                    )
                }
            }
        }
    }

    fun startManual(item: CdzItem) {
        try {
            repository.enqueueManual(item)
            _messages.tryEmit("Ручная попытка запущена.")
        } catch (e: Exception) {
            showError(errorMessage(e))
        }
    }

    fun startAutoNew(
        item: CdzItem,
        durationMinutes: Double,
        durationJitterMinutes: Double = 0.0,
        taskNumbers: String? = null,
        skipTaskNumbers: String? = null,
    ) {
        try {
            repository.enqueueAutoNew(
                item,
                durationMinutes,
                durationJitterMinutes,
                taskNumbers,
                skipTaskNumbers,
            )
            _state.update { it.copy(mainTab = MainTab.TASKS) }
            _messages.tryEmit("Авторешение запущено.")
        } catch (e: Exception) {
            showError(errorMessage(e))
        }
    }

    // ------------------------------------------------------------------
    // Попытка и задания
    // ------------------------------------------------------------------

    fun openAttempt(savePath: String) {
        _state.update {
            it.copy(
                attemptDetail = AttemptDetail(savePath, null),
                attempt = null,
                attemptLoading = true,
                attemptError = null,
                answerInput = "",
                sendingAnswer = false,
                completing = false,
                completedAttempt = false,
                completionSummary = null,
            )
        }
        viewModelScope.launch {
            try {
                val snapshot = repository.loadAttempt(savePath)
                _state.update { current ->
                    if (current.attemptDetail?.savePath != savePath) {
                        current
                    } else {
                        current.copy(
                            attempt = snapshot,
                            attemptLoading = false,
                            attemptError = null,
                        )
                    }
                }
            } catch (e: Exception) {
                _state.update { current ->
                    if (current.attemptDetail?.savePath != savePath) {
                        current
                    } else {
                        current.copy(
                            attemptLoading = false,
                            attemptError = errorMessage(e),
                        )
                    }
                }
            }
        }
    }

    fun retryLoadAttempt() {
        val path = _state.value.attemptDetail?.savePath ?: return
        openAttempt(path)
    }

    fun closeAttempt() {
        _state.update {
            it.copy(
                attemptDetail = null,
                attempt = null,
                attemptLoading = false,
                attemptError = null,
                answerInput = "",
                sendingAnswer = false,
                completing = false,
                completedAttempt = false,
                completionSummary = null,
            )
        }
    }

    fun openTask(number: Int) {
        val detail = _state.value.attemptDetail ?: return
        _state.update {
            it.copy(
                attemptDetail = detail.copy(taskNumber = number),
                answerInput = "",
            )
        }
    }

    fun closeTask() {
        val detail = _state.value.attemptDetail ?: return
        _state.update {
            it.copy(
                attemptDetail = detail.copy(taskNumber = null),
                answerInput = "",
            )
        }
    }

    fun setAnswerInput(value: String) {
        _state.update { it.copy(answerInput = value) }
    }

    fun sendAnswer(rawAnswer: String) {
        val current = _state.value
        if (current.sendingAnswer) return
        val snapshot = current.attempt ?: return
        val taskNumber = current.attemptDetail?.taskNumber ?: return
        val task = snapshot.tasks.firstOrNull { it.number == taskNumber } ?: return
        val raw = rawAnswer.trim()
        if (raw.isEmpty()) {
            showError("Введи ответ перед отправкой.")
            return
        }
        _state.update { it.copy(sendingAnswer = true) }
        viewModelScope.launch {
            try {
                val message = repository.sendAnswer(
                    snapshot.savePath,
                    task.taskId,
                    raw,
                )
                val refreshed = try {
                    repository.loadAttempt(snapshot.savePath)
                } catch (_: Exception) {
                    null
                }
                _state.update { state ->
                    state.copy(
                        sendingAnswer = false,
                        answerInput = "",
                        attempt = refreshed ?: state.attempt,
                    )
                }
                _messages.tryEmit(message)
            } catch (e: Exception) {
                _state.update { it.copy(sendingAnswer = false) }
                showError(errorMessage(e))
            }
        }
    }

    fun startAutoForCurrentAttempt(
        taskNumbers: String? = null,
        skipTaskNumbers: String? = null,
    ) {
        val snapshot = _state.value.attempt ?: return
        try {
            repository.enqueueAutoExisting(snapshot, taskNumbers, skipTaskNumbers)
            _state.update {
                it.copy(
                    mainTab = MainTab.TASKS,
                    attemptDetail = null,
                )
            }
            _messages.tryEmit("Auto-задача добавлена в список задач.")
        } catch (e: Exception) {
            showError(errorMessage(e))
        }
    }

    fun completeCurrentAttempt() {
        val current = _state.value
        if (current.completing) return
        val snapshot = current.attempt ?: return
        _state.update { it.copy(completing = true) }
        viewModelScope.launch {
            try {
                val summary = repository.completeAttempt(
                    snapshot.savePath,
                    snapshot.challengeId,
                )
                _state.update {
                    it.copy(
                        completing = false,
                        completedAttempt = true,
                        completionSummary = summary,
                    )
                }
                _messages.tryEmit("Тест завершён — попытка отправлена на проверку.")
                refreshTokenStatus(notifyFailure = false)
            } catch (e: Exception) {
                _state.update { it.copy(completing = false) }
                showError(errorMessage(e))
            }
        }
    }

    private fun handleRepoEvent(event: RepoEvent) {
        when (event) {
            is RepoEvent.ManualReady -> {
                _messages.tryEmit("Ручная попытка создана: ${event.subject} — ${event.title}")
                if (_state.value.mainTab != MainTab.SETTINGS) {
                    openAttempt(event.savePath)
                }
            }

            is RepoEvent.AutoFinished -> {
                _messages.tryEmit(event.message)
                val savePath = event.savePath ?: return
                val current = _state.value
                if (current.attempt?.savePath == savePath &&
                    current.attemptDetail?.savePath == savePath
                ) {
                    viewModelScope.launch {
                        try {
                            val snapshot = repository.loadAttempt(savePath)
                            _state.update { state ->
                                if (state.attemptDetail?.savePath == savePath) {
                                    state.copy(attempt = snapshot)
                                } else {
                                    state
                                }
                            }
                        } catch (_: Exception) {
                            // При следующем открытии попытка загрузится заново.
                        }
                    }
                }
            }

            is RepoEvent.JobFailed -> {
                _messages.tryEmit("Задача #${event.jobId}: ошибка")
                showError(event.message)
            }
        }
    }
}
