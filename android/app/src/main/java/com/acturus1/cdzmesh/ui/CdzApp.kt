package com.acturus1.cdzmesh.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.acturus1.cdzmesh.MainTab
import com.acturus1.cdzmesh.MainViewModel

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun CdzApp(viewModel: MainViewModel) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    val jobs by viewModel.jobs.collectAsStateWithLifecycle()
    val snackbarHostState = remember { SnackbarHostState() }

    LaunchedEffect(viewModel) {
        viewModel.messages.collect { message ->
            snackbarHostState.currentSnackbarData?.dismiss()
            snackbarHostState.showSnackbar(message)
        }
    }

    val detail = state.attemptDetail
    val attempt = state.attempt

    BackHandler(enabled = detail != null) {
        if (detail?.taskNumber != null) {
            viewModel.closeTask()
        } else {
            viewModel.closeAttempt()
        }
    }
    BackHandler(enabled = detail == null && state.mainTab != MainTab.CDZ) {
        viewModel.selectTab(MainTab.CDZ)
    }

    val title: String
    val showBack: Boolean
    when {
        detail != null && detail.taskNumber != null -> {
            title = "Задание ${detail.taskNumber}"
            showBack = true
        }
        detail != null -> {
            title = listOf(attempt?.subject, attempt?.title)
                .filter { !it.isNullOrBlank() }
                .joinToString(" — ")
                .ifBlank { "Попытка" }
            showBack = true
        }
        state.mainTab == MainTab.TASKS -> {
            title = "Задачи"
            showBack = true
        }
        state.mainTab == MainTab.SETTINGS -> {
            title = "Токен"
            showBack = true
        }
        else -> {
            title = "ЦДЗ МЭШ"
            showBack = false
        }
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = {
                    Text(
                        text = title,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                },
                navigationIcon = {
                    if (showBack) {
                        TextButton(
                            onClick = {
                                when {
                                    detail != null && detail.taskNumber != null ->
                                        viewModel.closeTask()
                                    detail != null -> viewModel.closeAttempt()
                                    else -> viewModel.selectTab(MainTab.CDZ)
                                }
                            },
                        ) {
                            Text("Назад")
                        }
                    }
                },
                actions = {
                    if (detail == null && state.mainTab == MainTab.CDZ) {
                        TextButton(
                            onClick = { viewModel.selectTab(MainTab.SETTINGS) },
                        ) {
                            Text("Токен")
                        }
                        if (jobs.isNotEmpty()) {
                            val active = jobs.count { it.isActive }
                            TextButton(
                                onClick = { viewModel.selectTab(MainTab.TASKS) },
                            ) {
                                Text(
                                    if (active > 0) {
                                        "Задачи ($active)"
                                    } else {
                                        "Задачи"
                                    }
                                )
                            }
                        }
                    }
                },
            )
        },
        snackbarHost = { SnackbarHost(snackbarHostState) },
    ) { padding ->
        Box(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding),
        ) {
            when {
                detail != null && detail.taskNumber != null && attempt != null -> {
                    TaskDetailScreen(
                        snapshot = attempt,
                        taskNumber = detail.taskNumber,
                        state = state,
                        onAnswerChange = viewModel::setAnswerInput,
                        onSend = viewModel::sendAnswer,
                    )
                }

                detail != null -> {
                    AttemptScreen(
                        state = state,
                        onOpenTask = viewModel::openTask,
                        onComplete = viewModel::completeCurrentAttempt,
                        onRetry = viewModel::retryLoadAttempt,
                        onClose = viewModel::closeAttempt,
                    )
                }

                state.mainTab == MainTab.TASKS -> {
                    TasksScreen(
                        jobs = jobs,
                        onOpenAttempt = viewModel::openAttempt,
                        onCancelQueued = viewModel::cancelQueued,
                        onClearFinished = viewModel::clearFinished,
                        onGoToCdz = { viewModel.selectTab(MainTab.CDZ) },
                    )
                }

                state.mainTab == MainTab.SETTINGS -> {
                    SettingsScreen(
                        state = state,
                        onSave = viewModel::saveToken,
                        onCheck = viewModel::checkToken,
                        loadTokens = viewModel::loadStoredTokens,
                    )
                }

                else -> {
                    CdzListScreen(
                        state = state,
                        jobs = jobs,
                        onPreset = viewModel::selectPreset,
                        onLoad = viewModel::loadCdz,
                        onManual = viewModel::startManual,
                        onAuto = viewModel::startAutoNew,
                        onOpenSettings = { viewModel.selectTab(MainTab.SETTINGS) },
                    )
                }
            }
        }
    }

    val error = state.errorDialog
    if (error != null) {
        AlertDialog(
            onDismissRequest = viewModel::dismissError,
            title = { Text("Ошибка") },
            text = {
                Box(
                    modifier = Modifier
                        .heightIn(max = 360.dp)
                        .verticalScroll(rememberScrollState()),
                ) {
                    SelectionContainer { Text(error) }
                }
            },
            confirmButton = {
                TextButton(onClick = viewModel::dismissError) {
                    Text("OK")
                }
            },
        )
    }
}
