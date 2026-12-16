package com.acturus1.cdzmesh.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.acturus1.cdzmesh.AttemptSnapshot
import com.acturus1.cdzmesh.AttemptTask
import com.acturus1.cdzmesh.UiState

@Composable
fun AttemptScreen(
    state: UiState,
    onOpenTask: (Int) -> Unit,
    onComplete: () -> Unit,
    onRetry: () -> Unit,
    onClose: () -> Unit,
) {
    val snapshot = state.attempt

    if (snapshot == null) {
        if (state.attemptLoading) {
            Column(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(24.dp),
                verticalArrangement = Arrangement.Center,
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                CircularProgressIndicator()
                Spacer(Modifier.height(12.dp))
                Text("Загрузка попытки…")
            }
        } else {
            val error = state.attemptError
            Column(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(24.dp),
                verticalArrangement = Arrangement.Center,
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Text(
                    text = error ?: "Не удалось открыть попытку.",
                    color = MaterialTheme.colorScheme.error,
                    style = MaterialTheme.typography.bodyMedium,
                )
                Spacer(Modifier.height(16.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(onClick = onRetry) { Text("Повторить") }
                    OutlinedButton(onClick = onClose) { Text("Назад") }
                }
            }
        }
        return
    }

    var showCompleteDialog by remember(snapshot.savePath) {
        mutableStateOf(false)
    }
    var summaryDismissed by remember(snapshot.savePath) {
        mutableStateOf(false)
    }

    if (state.completedAttempt &&
        state.completionSummary != null &&
        !summaryDismissed
    ) {
        AlertDialog(
            onDismissRequest = { summaryDismissed = true },
            title = { Text("Тест завершён") },
            text = {
                Box(
                    modifier = Modifier
                        .heightIn(max = 360.dp)
                        .verticalScroll(rememberScrollState()),
                ) {
                    SelectionContainer {
                        Text(state.completionSummary.orEmpty())
                    }
                }
            },
            confirmButton = {
                TextButton(onClick = { summaryDismissed = true }) {
                    Text("Понятно")
                }
            },
        )
    }

    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item {
            AttemptHeader(snapshot = snapshot, completed = state.completedAttempt)
        }

        if (state.attemptLoading) {
            item { LinearProgressIndicator(Modifier.fillMaxWidth()) }
        }

        val error = state.attemptError
        if (error != null) {
            item {
                Card(
                    colors = CardDefaults.cardColors(
                        containerColor = MaterialTheme.colorScheme.errorContainer,
                    ),
                ) {
                    Column(Modifier.padding(16.dp)) {
                        Text(
                            text = error,
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onErrorContainer,
                        )
                        Spacer(Modifier.height(8.dp))
                        TextButton(onClick = onRetry) {
                            Text("Обновить")
                        }
                    }
                }
            }
        }

        if (state.completedAttempt && state.completionSummary != null) {
            item {
                Card(
                    colors = CardDefaults.cardColors(
                        containerColor = MaterialTheme.colorScheme.tertiaryContainer,
                    ),
                ) {
                    Column(Modifier.padding(16.dp)) {
                        Text(
                            text = "Результат",
                            style = MaterialTheme.typography.titleSmall,
                            color = MaterialTheme.colorScheme.onTertiaryContainer,
                        )
                        Spacer(Modifier.height(6.dp))
                        SelectionContainer {
                            Text(
                                text = state.completionSummary.orEmpty(),
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onTertiaryContainer,
                            )
                        }
                    }
                }
            }
        }

        if (snapshot.tasks.isEmpty()) {
            item {
                Text(
                    text = "В попытке нет заданий.",
                    style = MaterialTheme.typography.bodyMedium,
                )
            }
        } else {
            items(items = snapshot.tasks, key = { "${it.number}:${it.taskId}" }) { task ->
                TaskCard(task = task, onClick = { onOpenTask(task.number) })
            }
        }

        item {
            Card(modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp)) {
                    if (state.completedAttempt) {
                        Text(
                            text = "Тест завершён. Ответы больше не отправляются.",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    } else {
                        Text(
                            text = "Отвечено ${snapshot.answeredCount} " +
                                "из ${snapshot.total}.",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        Spacer(Modifier.height(8.dp))
                        Button(
                            onClick = { showCompleteDialog = true },
                            enabled = !state.completing,
                            colors = ButtonDefaults.buttonColors(
                                containerColor = MaterialTheme.colorScheme.error,
                                contentColor = MaterialTheme.colorScheme.onError,
                            ),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            if (state.completing) {
                                CircularProgressIndicator(
                                    modifier = Modifier.size(16.dp),
                                    strokeWidth = 2.dp,
                                    color = LocalContentColor.current,
                                )
                            } else {
                                Text("Завершить тест")
                            }
                        }
                    }
                }
            }
        }

        item { Spacer(Modifier.height(8.dp)) }
    }

    if (showCompleteDialog) {
        val unanswered = (snapshot.total - snapshot.answeredCount)
            .coerceAtLeast(0)
        AlertDialog(
            onDismissRequest = { showCompleteDialog = false },
            title = { Text("Завершить тест?") },
            text = {
                Text(
                    buildString {
                        if (unanswered > 0) {
                            append(
                                "Отвечено ${snapshot.answeredCount} из " +
                                    "${snapshot.total}. Незавершённые задания " +
                                    "будут засчитаны как пропущенные.\n\n"
                            )
                        }
                        append(
                            "После завершения попытка будет отправлена на " +
                                "проверку, изменить ответы будет нельзя."
                        )
                    }
                )
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        showCompleteDialog = false
                        onComplete()
                    },
                ) {
                    Text(
                        "Завершить",
                        color = MaterialTheme.colorScheme.error,
                    )
                }
            },
            dismissButton = {
                TextButton(onClick = { showCompleteDialog = false }) {
                    Text("Отмена")
                }
            },
        )
    }
}

@Composable
private fun AttemptHeader(
    snapshot: AttemptSnapshot,
    completed: Boolean,
) {
    val progress = if (snapshot.total > 0) {
        snapshot.answeredCount.toFloat() / snapshot.total
    } else {
        0f
    }
    Card(modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp)) {
            Text(
                text = listOf(snapshot.subject, snapshot.title)
                    .filter { it.isNotBlank() }
                    .joinToString(" — ")
                    .ifBlank { "Попытка" },
                style = MaterialTheme.typography.titleLarge,
            )
            if (snapshot.eventDate.isNotBlank()) {
                Spacer(Modifier.height(2.dp))
                Text(
                    text = snapshot.eventDate,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            Spacer(Modifier.height(12.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    text = "Ответов: ${snapshot.answeredCount}/${snapshot.total}",
                    style = MaterialTheme.typography.titleSmall,
                    modifier = Modifier.weight(1f),
                )
                if (completed) {
                    Text(
                        text = "Тест завершён",
                        style = MaterialTheme.typography.labelLarge,
                        color = MaterialTheme.colorScheme.tertiary,
                    )
                }
            }
            Spacer(Modifier.height(8.dp))
            LinearProgressIndicator(
                progress = { progress.coerceIn(0f, 1f) },
                modifier = Modifier
                    .fillMaxWidth()
                    .height(8.dp),
                color = if (completed) {
                    MaterialTheme.colorScheme.tertiary
                } else {
                    MaterialTheme.colorScheme.primary
                },
            )
        }
    }
}

@Composable
private fun TaskCard(task: AttemptTask, onClick: () -> Unit) {
    Card(
        modifier = Modifier
            .fillMaxWidth()
            .clickable(onClick = onClick),
    ) {
        Column(Modifier.padding(16.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    text = "Задание ${task.number}",
                    style = MaterialTheme.typography.titleMedium,
                    modifier = Modifier.weight(1f),
                )
                Surface(
                    shape = MaterialTheme.shapes.small,
                    color = if (task.answered) {
                        MaterialTheme.colorScheme.tertiaryContainer
                    } else {
                        MaterialTheme.colorScheme.surfaceVariant
                    },
                ) {
                    Text(
                        text = task.typeLabel.ifBlank { "задание" },
                        style = MaterialTheme.typography.labelMedium,
                        color = if (task.answered) {
                            MaterialTheme.colorScheme.onTertiaryContainer
                        } else {
                            MaterialTheme.colorScheme.onSurfaceVariant
                        },
                        modifier = Modifier.padding(
                            horizontal = 10.dp,
                            vertical = 4.dp,
                        ),
                    )
                }
            }
            Spacer(Modifier.height(6.dp))
            Text(
                text = task.question,
                style = MaterialTheme.typography.bodyMedium,
                maxLines = 3,
                overflow = TextOverflow.Ellipsis,
            )
            Spacer(Modifier.height(8.dp))
            if (task.answered) {
                Text(
                    text = "Ответ: " + task.answerText.ifBlank { "отправлен" },
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.tertiary,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            } else {
                Text(
                    text = "Нет ответа",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}

@Composable
fun TaskDetailScreen(
    snapshot: AttemptSnapshot,
    taskNumber: Int,
    state: UiState,
    onAnswerChange: (String) -> Unit,
    onSend: (String) -> Unit,
) {
    val task = snapshot.tasks.firstOrNull { it.number == taskNumber }
    if (task == null) {
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(24.dp),
            verticalArrangement = Arrangement.Center,
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Text("Задание не найдено.")
        }
        return
    }

    var showReanswerDialog by remember(snapshot.savePath, task.number) {
        mutableStateOf(false)
    }
    val rawAnswer = state.answerInput
    val canEdit = !state.sendingAnswer && !state.completedAttempt
    val canSend = canEdit && rawAnswer.isNotBlank()

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .imePadding()
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Card(modifier = Modifier.fillMaxWidth()) {
            Column(Modifier.padding(16.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        text = "Задание ${task.number} из ${snapshot.total}",
                        style = MaterialTheme.typography.titleMedium,
                        modifier = Modifier.weight(1f),
                    )
                    Text(
                        text = task.typeLabel,
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.primary,
                    )
                }
                if (state.completedAttempt) {
                    Spacer(Modifier.height(6.dp))
                    Text(
                        text = "Тест завершён — ответы больше не отправляются.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }

        if (task.answered) {
            Card(
                colors = CardDefaults.cardColors(
                    containerColor = MaterialTheme.colorScheme.tertiaryContainer,
                ),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Column(Modifier.padding(16.dp)) {
                    Text(
                        text = "Отправленный ответ",
                        style = MaterialTheme.typography.labelLarge,
                        color = MaterialTheme.colorScheme.onTertiaryContainer,
                    )
                    Spacer(Modifier.height(4.dp))
                    SelectionContainer {
                        Text(
                            text = task.answerText.ifBlank { "отправлен" },
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onTertiaryContainer,
                        )
                    }
                }
            }
        }

        Card(modifier = Modifier.fillMaxWidth()) {
            Column(Modifier.padding(16.dp)) {
                Text(
                    text = "Условие",
                    style = MaterialTheme.typography.labelLarge,
                    color = MaterialTheme.colorScheme.primary,
                )
                Spacer(Modifier.height(8.dp))
                SelectionContainer {
                    Text(
                        text = task.detail.ifBlank { task.question },
                        style = MaterialTheme.typography.bodyMedium,
                    )
                }
            }
        }

        if (task.instruction.isNotBlank()) {
            Card(
                colors = CardDefaults.cardColors(
                    containerColor = MaterialTheme.colorScheme.secondaryContainer,
                ),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Column(Modifier.padding(16.dp)) {
                    Text(
                        text = "Формат ответа",
                        style = MaterialTheme.typography.labelLarge,
                        color = MaterialTheme.colorScheme.onSecondaryContainer,
                    )
                    Spacer(Modifier.height(4.dp))
                    Text(
                        text = task.instruction,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSecondaryContainer,
                    )
                }
            }
        }

        Card(modifier = Modifier.fillMaxWidth()) {
            Column(Modifier.padding(16.dp)) {
                OutlinedTextField(
                    value = rawAnswer,
                    onValueChange = onAnswerChange,
                    label = { Text("Твой ответ") },
                    placeholder = {
                        Text(
                            if (task.answered) {
                                "Новый ответ для замены"
                            } else {
                                "Введи ответ"
                            }
                        )
                    },
                    enabled = canEdit,
                    maxLines = 8,
                    modifier = Modifier
                        .fillMaxWidth()
                        .heightIn(min = 120.dp),
                )
                Spacer(Modifier.height(10.dp))
                Button(
                    onClick = {
                        if (task.answered) {
                            showReanswerDialog = true
                        } else {
                            onSend(rawAnswer)
                        }
                    },
                    enabled = canSend,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    if (state.sendingAnswer) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(16.dp),
                            strokeWidth = 2.dp,
                            color = LocalContentColor.current,
                        )
                    } else {
                        Text(
                            if (task.answered) {
                                "Отправить новый ответ"
                            } else {
                                "Отправить ответ"
                            }
                        )
                    }
                }
            }
        }

        Spacer(Modifier.height(8.dp))
    }

    if (showReanswerDialog) {
        AlertDialog(
            onDismissRequest = { showReanswerDialog = false },
            title = { Text("Повторный ответ") },
            text = {
                Text(
                    "На это задание уже отправлен ответ. Новый ответ " +
                        "заменит предыдущий. Отправить?"
                )
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        showReanswerDialog = false
                        onSend(rawAnswer)
                    },
                ) {
                    Text("Отправить")
                }
            },
            dismissButton = {
                TextButton(onClick = { showReanswerDialog = false }) {
                    Text("Отмена")
                }
            },
        )
    }
}
