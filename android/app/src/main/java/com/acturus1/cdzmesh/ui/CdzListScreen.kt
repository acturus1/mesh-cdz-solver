package com.acturus1.cdzmesh.ui

import androidx.compose.foundation.horizontalScroll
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
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.acturus1.cdzmesh.CdzItem
import com.acturus1.cdzmesh.CdzProgress
import com.acturus1.cdzmesh.Job
import com.acturus1.cdzmesh.PeriodPreset
import com.acturus1.cdzmesh.UiState

@Composable
fun CdzListScreen(
    state: UiState,
    jobs: List<Job>,
    onPreset: (PeriodPreset) -> Unit,
    onLoad: () -> Unit,
    onManual: (CdzItem) -> Unit,
    onAuto: (CdzItem, Double, Double, String?, String?) -> Unit,
    onOpenSettings: () -> Unit,
) {
    var manualCandidate by remember { mutableStateOf<CdzItem?>(null) }
    var autoCandidate by remember { mutableStateOf<CdzItem?>(null) }
    var autoMinutes by rememberSaveable { mutableStateOf("10") }
    var autoJitter by rememberSaveable { mutableStateOf("") }
    var autoInclude by rememberSaveable { mutableStateOf("") }
    var autoSkip by rememberSaveable { mutableStateOf("") }
    var autoError by remember { mutableStateOf<String?>(null) }

    val tokenUsable = state.tokenStatus?.isUsable == true

    LaunchedEffect(state.tokenStatus?.isUsable) {
        if (tokenUsable && !state.cdzLoaded && !state.cdzLoading) {
            onLoad()
        }
    }

    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        val status = state.tokenStatus
        if (status == null || !status.isUsable) {
            item {
                Card(
                    colors = CardDefaults.cardColors(
                        containerColor = MaterialTheme.colorScheme.errorContainer,
                    ),
                ) {
                    Column(Modifier.padding(16.dp)) {
                        Text(
                            text = status?.label ?: "Проверяю токен…",
                            style = MaterialTheme.typography.titleMedium,
                            color = MaterialTheme.colorScheme.onErrorContainer,
                        )
                        Spacer(Modifier.height(6.dp))
                        Text(
                            text = "Без токена список ЦДЗ не загрузится.",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onErrorContainer,
                        )
                        Spacer(Modifier.height(10.dp))
                        Button(onClick = onOpenSettings) {
                            Text("Указать токен")
                        }
                    }
                }
            }
        }

        item {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f)) {
                    Text("Период", style = MaterialTheme.typography.titleSmall)
                    Text(
                        text = "${state.dateFrom} — ${state.dateTo}",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                TextButton(
                    onClick = onLoad,
                    enabled = tokenUsable && !state.cdzLoading,
                ) {
                    if (state.cdzLoading) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(16.dp),
                            strokeWidth = 2.dp,
                            color = LocalContentColor.current,
                        )
                    } else {
                        Text(if (state.cdzLoaded) "Обновить" else "Загрузить")
                    }
                }
            }
            Spacer(Modifier.height(8.dp))
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                PeriodPreset.entries.forEach { preset ->
                    FilterChip(
                        selected = state.preset == preset,
                        onClick = { onPreset(preset) },
                        label = { Text(preset.label) },
                    )
                }
            }
            if (state.cdzLoading) {
                Spacer(Modifier.height(8.dp))
                LinearProgressIndicator(Modifier.fillMaxWidth())
            }
        }

        val error = state.cdzError
        if (error != null) {
            item {
                Card(
                    colors = CardDefaults.cardColors(
                        containerColor = MaterialTheme.colorScheme.errorContainer,
                    ),
                ) {
                    Column(Modifier.padding(16.dp)) {
                        Text(
                            text = "Не удалось загрузить список",
                            style = MaterialTheme.typography.titleSmall,
                            color = MaterialTheme.colorScheme.onErrorContainer,
                        )
                        Spacer(Modifier.height(4.dp))
                        Text(
                            text = error,
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onErrorContainer,
                        )
                    }
                }
            }
        }

        if (state.cdzItems.isEmpty()) {
            if (!state.cdzLoading && error == null) {
                item {
                    Text(
                        text = if (state.cdzLoaded) {
                            "За выбранный период ЦДЗ не найдено."
                        } else {
                            "Выбери период и загрузи список."
                        },
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(vertical = 16.dp),
                    )
                }
            }
        } else {
            itemsIndexed(
                items = state.cdzItems,
                key = { index, item -> "${item.itemKey}:$index" },
            ) { _, item ->
                val activeJob = jobs.firstOrNull {
                    it.isActive && it.itemKey == item.itemKey
                }
                Card(modifier = Modifier.fillMaxWidth()) {
                    Column(Modifier.padding(16.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text(
                                text = item.eventDate,
                                style = MaterialTheme.typography.labelMedium,
                                color = MaterialTheme.colorScheme.primary,
                            )
                            Spacer(Modifier.size(8.dp))
                            Text(
                                text = item.subject,
                                style = MaterialTheme.typography.titleMedium,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.weight(1f),
                            )
                        }
                        Spacer(Modifier.height(4.dp))
                        Text(
                            text = item.title,
                            style = MaterialTheme.typography.bodyLarge,
                        )
                        item.progress?.let { progress ->
                            Spacer(Modifier.height(8.dp))
                            ProgressBadge(progress)
                        }

                        if (activeJob != null) {
                            Spacer(Modifier.height(10.dp))
                            Surface(
                                shape = MaterialTheme.shapes.small,
                                color = MaterialTheme.colorScheme.secondaryContainer,
                                modifier = Modifier.fillMaxWidth(),
                            ) {
                                Row(
                                    modifier = Modifier.padding(
                                        horizontal = 12.dp,
                                        vertical = 10.dp,
                                    ),
                                    verticalAlignment = Alignment.CenterVertically,
                                ) {
                                    CircularProgressIndicator(
                                        modifier = Modifier.size(14.dp),
                                        strokeWidth = 2.dp,
                                    )
                                    Spacer(Modifier.size(8.dp))
                                    Text(
                                        text = "${activeJob.modeLabel}: ${activeJob.stage}",
                                        style = MaterialTheme.typography.labelLarge,
                                        color = MaterialTheme.colorScheme.onSecondaryContainer,
                                    )
                                }
                            }
                        } else {
                            Spacer(Modifier.height(12.dp))
                            Button(
                                onClick = {
                                    autoCandidate = item
                                    autoError = null
                                },
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .height(54.dp),
                            ) {
                                Text(
                                    text = "Авторешение",
                                    style = MaterialTheme.typography.titleMedium,
                                )
                            }
                            Spacer(Modifier.height(6.dp))
                            OutlinedButton(
                                onClick = { manualCandidate = item },
                                modifier = Modifier.fillMaxWidth(),
                            ) {
                                Text(
                                    text = "Решить самому",
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                        }
                    }
                }
            }
        }

        item { Spacer(Modifier.height(8.dp)) }
    }

    manualCandidate?.let { item ->
        AlertDialog(
            onDismissRequest = { manualCandidate = null },
            title = { Text("Решить тест") },
            text = {
                Text(
                    "${item.subject} — ${item.title}\n\n" +
                        "Будет создана новая попытка. После запуска откроется " +
                        "список заданий."
                )
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        manualCandidate = null
                        onManual(item)
                    },
                ) {
                    Text("Начать")
                }
            },
            dismissButton = {
                TextButton(onClick = { manualCandidate = null }) {
                    Text("Отмена")
                }
            },
        )
    }

    autoCandidate?.let { item ->
        AlertDialog(
            onDismissRequest = { autoCandidate = null },
            title = { Text("Авторешение") },

            text = {
                Column(
                    modifier = Modifier.verticalScroll(rememberScrollState()),
                ) {
                    Text(
                        "${item.subject} — ${item.title}",
                        style = MaterialTheme.typography.bodyMedium,
                    )
                    Spacer(Modifier.height(12.dp))
                    OutlinedTextField(
                        value = autoInclude,
                        onValueChange = { value ->
                            if (value.length <= 80 && value.all(::isTaskSpecChar)) {
                                autoInclude = value
                                autoError = null
                            }
                        },
                        label = { Text("Решать задания") },
                        placeholder = { Text("например, 1-5, 8") },
                        supportingText = {
                            Text("Пусто — все задания. Номера через запятую или диапазоном.")
                        },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Spacer(Modifier.height(6.dp))
                    OutlinedTextField(
                        value = autoSkip,
                        onValueChange = { value ->
                            if (value.length <= 80 && value.all(::isTaskSpecChar)) {
                                autoSkip = value
                                autoError = null
                            }
                        },
                        label = { Text("Не решать задания") },
                        placeholder = { Text("например, 2, 7") },
                        supportingText = {
                            Text("Эти задания пропустить. Пусто — ничего не исключать.")
                        },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Spacer(Modifier.height(6.dp))
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        OutlinedTextField(
                            value = autoMinutes,
                            onValueChange = { value ->
                                if (value.length <= 6 &&
                                    value.all { it.isDigit() || it == '.' || it == ',' }
                                ) {
                                    autoMinutes = value
                                    autoError = null
                                }
                            },
                            label = { Text("Время, минут") },
                            placeholder = { Text("10") },
                            singleLine = true,
                            isError = autoError != null,
                            keyboardOptions = KeyboardOptions(
                                keyboardType = KeyboardType.Decimal,
                            ),
                            modifier = Modifier.weight(1f),
                        )
                        OutlinedTextField(
                            value = autoJitter,
                            onValueChange = { value ->
                                if (value.length <= 6 &&
                                    value.all { it.isDigit() || it == '.' || it == ',' }
                                ) {
                                    autoJitter = value
                                    autoError = null
                                }
                            },
                            label = { Text("Погрешность ±") },
                            placeholder = { Text("0") },
                            singleLine = true,
                            isError = autoError != null,
                            keyboardOptions = KeyboardOptions(
                                keyboardType = KeyboardType.Decimal,
                            ),
                            modifier = Modifier.weight(1f),
                        )
                    }
                    Spacer(Modifier.height(4.dp))
                    Text(
                        text = "Время 0–240 мин; погрешность добавляет случайное " +
                            "отклонение ± минут (0 — без задержки и разброса).",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    val error = autoError
                    if (error != null) {
                        Spacer(Modifier.height(4.dp))
                        Text(
                            text = error,
                            color = MaterialTheme.colorScheme.error,
                            style = MaterialTheme.typography.bodySmall,
                        )
                    }
                }
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        val minutes = autoMinutes
                            .replace(',', '.')
                            .toDoubleOrNull()
                        if (minutes == null || minutes < 0.0 || minutes > 240.0) {
                            autoError = "Время — число от 0 до 240 минут."
                            return@TextButton
                        }
                        val jitterText = autoJitter.trim().replace(',', '.')
                        val jitter = if (jitterText.isEmpty()) {
                            0.0
                        } else {
                            jitterText.toDoubleOrNull()
                        }
                        if (jitter == null || jitter < 0.0 || jitter > 240.0) {
                            autoError = "Погрешность — число от 0 до 240 минут."
                            return@TextButton
                        }
                        if (jitter > 0.0 && minutes <= 0.0) {
                            autoError = "Погрешность работает только при времени больше 0."
                            return@TextButton
                        }
                        val includeError = validateTaskSpec(
                            autoInclude,
                            "Решать задания",
                        )
                        if (includeError != null) {
                            autoError = includeError
                            return@TextButton
                        }
                        val skipError = validateTaskSpec(
                            autoSkip,
                            "Не решать задания",
                        )
                        if (skipError != null) {
                            autoError = skipError
                            return@TextButton
                        }
                        autoCandidate = null
                        onAuto(
                            item,
                            minutes,
                            jitter,
                            autoInclude.trim().takeIf { it.isNotEmpty() },
                            autoSkip.trim().takeIf { it.isNotEmpty() },
                        )
                    },
                ) {
                    Text("Запустить")
                }
            },
            dismissButton = {
                TextButton(onClick = { autoCandidate = null }) {
                    Text("Отмена")
                }
            },
        )
    }
}

private val taskSpecToken = Regex("^([0-9]+)(?:[-–—:]([0-9]+))?$")

private fun isTaskSpecChar(ch: Char): Boolean =
    ch.isDigit() ||
        ch == ' ' ||
        ch == ',' ||
        ch == ';' ||
        ch == '-' ||
        ch == '–' ||
        ch == '—' ||
        ch == ':'

private fun validateTaskSpec(raw: String, label: String): String? {
    val text = raw.trim()
    if (text.isEmpty()) return null
    val chunks = text.split(Regex("[,;\\s]+")).filter { it.isNotEmpty() }
    for (chunk in chunks) {
        val match = taskSpecToken.matchEntire(chunk)
            ?: return "$label: неверный фрагмент «$chunk». Пример: 1-5, 8."
        val first = match.groupValues[1].toIntOrNull()
            ?: return "$label: слишком большой номер задания."
        if (first < 1) return "$label: номера заданий начинаются с 1."
        if (match.groupValues[2].isNotEmpty()) {
            val second = match.groupValues[2].toIntOrNull()
                ?: return "$label: слишком большой номер задания."
            if (second < 1) return "$label: номера заданий начинаются с 1."
            if (first > second) {
                return "$label: начало диапазона больше конца."
            }
        }
    }
    return null
}

@Composable
private fun ProgressBadge(progress: CdzProgress) {
    val statusLabel = when (progress.status) {
        "completed" -> "Решено"
        "open" -> "Не завершено"
        else -> "Не решено"
    }
    val containerColor = when (progress.status) {
        "completed" -> MaterialTheme.colorScheme.primaryContainer
        "open" -> MaterialTheme.colorScheme.secondaryContainer
        else -> MaterialTheme.colorScheme.surfaceVariant
    }
    val contentColor = when (progress.status) {
        "completed" -> MaterialTheme.colorScheme.onPrimaryContainer
        "open" -> MaterialTheme.colorScheme.onSecondaryContainer
        else -> MaterialTheme.colorScheme.onSurfaceVariant
    }
    val parts = buildList {
        add(statusLabel)
        val got = progress.scoreGot
        val max = progress.scoreMax
        if (got != null && max != null) {
            add("$got/$max баллов")
        }
        val used = progress.attemptsUsed
        if (used != null && used > 0) {
            add(
                if (progress.attemptsMax != null) {
                    "попыток $used/${progress.attemptsMax}"
                } else {
                    "попыток $used"
                }
            )
        }
    }
    Surface(
        shape = MaterialTheme.shapes.small,
        color = containerColor,
    ) {
        Text(
            text = parts.joinToString(" · "),
            modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp),
            style = MaterialTheme.typography.labelMedium,
            color = contentColor,
        )
    }
}
