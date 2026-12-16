package com.acturus1.cdzmesh.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp
import com.acturus1.cdzmesh.Job
import com.acturus1.cdzmesh.JobStatus
import com.acturus1.cdzmesh.formatElapsed
import kotlinx.coroutines.delay

@Composable
fun TasksScreen(
    jobs: List<Job>,
    onOpenAttempt: (String) -> Unit,
    onCancelQueued: (Long) -> Unit,
    onClearFinished: () -> Unit,
    onGoToCdz: () -> Unit,
) {
    var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
    val hasRunning = jobs.any { it.status == JobStatus.RUNNING }
    LaunchedEffect(hasRunning) {
        while (hasRunning) {
            now = System.currentTimeMillis()
            delay(1000)
        }
    }

    val ordered = remember(jobs) {
        jobs.sortedWith(
            compareBy<Job> { !it.isActive }.thenByDescending { it.id }
        )
    }
    val finishedCount = jobs.count { !it.isActive }

    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        if (jobs.isEmpty()) {
            item {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(vertical = 32.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    Text(
                        text = "Задач пока нет.",
                        style = MaterialTheme.typography.titleMedium,
                    )
                    Text(
                        text = "Запусти «Решить тест» или «Авторешение» " +
                            "из списка ЦДЗ.",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Button(onClick = onGoToCdz) {
                        Text("К списку ЦДЗ")
                    }
                }
            }
        } else {
            item {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        text = "Всего: ${jobs.size}",
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.weight(1f),
                    )
                    TextButton(
                        onClick = onClearFinished,
                        enabled = finishedCount > 0,
                    ) {
                        Text("Очистить завершённые")
                    }
                }
            }

            items(items = ordered, key = { it.id }) { job ->
                JobCard(
                    job = job,
                    now = now,
                    onOpenAttempt = onOpenAttempt,
                    onCancelQueued = onCancelQueued,
                )
            }
        }
    }
}

@Composable
private fun JobCard(
    job: Job,
    now: Long,
    onOpenAttempt: (String) -> Unit,
    onCancelQueued: (Long) -> Unit,
) {
    val active = job.isActive
    val statusColor: Color = when (job.status) {
        JobStatus.RUNNING -> MaterialTheme.colorScheme.primary
        JobStatus.QUEUED -> MaterialTheme.colorScheme.secondary
        JobStatus.DONE -> MaterialTheme.colorScheme.tertiary
        JobStatus.ERROR -> MaterialTheme.colorScheme.error
    }
    val elapsed = job.startedAtMs?.let { started ->
        (job.finishedAtMs ?: now) - started
    }

    Card(modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp)) {
            Row(verticalAlignment = Alignment.Top) {
                Column(Modifier.weight(1f)) {
                    Text(
                        text = job.headerTitle,
                        style = MaterialTheme.typography.titleMedium,
                    )
                    Spacer(Modifier.height(2.dp))
                    Text(
                        text = job.modeLabel,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                Surface(
                    shape = MaterialTheme.shapes.small,
                    color = statusColor.copy(alpha = 0.12f),
                ) {
                    Text(
                        text = job.statusLabel,
                        style = MaterialTheme.typography.labelMedium,
                        color = statusColor,
                        modifier = Modifier.padding(
                            horizontal = 10.dp,
                            vertical = 4.dp,
                        ),
                    )
                }
            }

            Spacer(Modifier.height(8.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                if (job.status == JobStatus.RUNNING) {
                    CircularProgressIndicator(
                        modifier = Modifier.size(14.dp),
                        strokeWidth = 2.dp,
                    )
                    Spacer(Modifier.size(8.dp))
                }
                Text(
                    text = job.stage,
                    style = MaterialTheme.typography.bodyMedium,
                )
            }

            if (job.error != null) {
                Spacer(Modifier.height(4.dp))
                Text(
                    text = job.error,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                )
            } else if (!active &&
                job.message != null &&
                job.message != job.stage
            ) {
                Spacer(Modifier.height(4.dp))
                Text(
                    text = job.message.orEmpty(),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }

            if (elapsed != null) {
                Spacer(Modifier.height(4.dp))
                Text(
                    text = "Время: ${formatElapsed(elapsed)}",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            if (
                job.kind.name.startsWith("AUTO") &&
                (job.durationMinutes > 0 || job.durationJitterMinutes > 0)
            ) {
                val jitterText = if (job.durationJitterMinutes > 0) {
                    " ± ${formatMinutes(job.durationJitterMinutes)}"
                } else {
                    ""
                }
                Text(
                    text = "Заданное время: ${formatMinutes(job.durationMinutes)}$jitterText мин",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            if (job.isAuto && !job.taskNumbers.isNullOrBlank()) {
                Text(
                    text = "Решать задания: ${job.taskNumbers}",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            if (job.isAuto && !job.skipTaskNumbers.isNullOrBlank()) {
                Text(
                    text = "Не решать задания: ${job.skipTaskNumbers}",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }

            val savePath = job.savePath
            val showOpen = !savePath.isNullOrBlank()
            val showCancel = job.isAuto && job.status == JobStatus.QUEUED
            if (showOpen || showCancel) {
                Spacer(Modifier.height(10.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (showOpen && savePath != null) {
                        OutlinedButton(
                            onClick = { onOpenAttempt(savePath) },
                        ) {
                            Text("Открыть")
                        }
                    }
                    if (showCancel) {
                        TextButton(onClick = { onCancelQueued(job.id) }) {
                            Text("Отменить")
                        }
                    }
                }
            }
        }
    }
}

private fun formatMinutes(value: Double): String =
    if (value % 1.0 == 0.0) {
        value.toInt().toString()
    } else {
        String.format(java.util.Locale.US, "%.1f", value)
    }
