package com.acturus1.cdzmesh.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import com.acturus1.cdzmesh.TokenStatus
import com.acturus1.cdzmesh.UiState

@Composable
fun SettingsScreen(
    state: UiState,
    onSave: (String, String) -> Unit,
    onCheck: () -> Unit,
    loadTokens: suspend () -> Pair<String, String>,
) {
    var token by rememberSaveable { mutableStateOf("") }
    var refreshToken by rememberSaveable { mutableStateOf("") }
    var showTokens by rememberSaveable { mutableStateOf(false) }
    var loaded by remember { mutableStateOf(false) }
    val uriHandler = LocalUriHandler.current

    LaunchedEffect(Unit) {
        val (storedToken, storedRefresh) = loadTokens()
        token = storedToken
        refreshToken = storedRefresh
        loaded = true
    }

    if (!loaded) {
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(24.dp),
            verticalArrangement = Arrangement.Center,
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            CircularProgressIndicator()
            Spacer(Modifier.height(12.dp))
            Text("Загрузка настроек…")
        }
        return
    }

    val status = state.tokenStatus
    val statusContainer = when {
        status == null || !status.hasToken || status.status == "expired" ->
            MaterialTheme.colorScheme.errorContainer
        status.status == "valid" -> MaterialTheme.colorScheme.tertiaryContainer
        else -> MaterialTheme.colorScheme.secondaryContainer
    }
    val statusContent = when {
        status == null || !status.hasToken || status.status == "expired" ->
            MaterialTheme.colorScheme.onErrorContainer
        status.status == "valid" -> MaterialTheme.colorScheme.onTertiaryContainer
        else -> MaterialTheme.colorScheme.onSecondaryContainer
    }
    val refreshLink = status?.refreshLink
        ?.takeIf { it.isNotBlank() }
        ?: "https://school.mos.ru/"

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .imePadding()
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Card(
            colors = CardDefaults.cardColors(containerColor = statusContainer),
            modifier = Modifier.fillMaxWidth(),
        ) {
            Column(Modifier.padding(16.dp)) {
                Text(
                    text = status?.label ?: "Проверяю токен…",
                    style = MaterialTheme.typography.titleMedium,
                    color = statusContent,
                )
                if (status?.hasToken == true) {
                    Spacer(Modifier.height(4.dp))
                    Text(
                        text = if (status.refreshToken) {
                            "Автообновление включено."
                        } else {
                            "Автообновление выключено."
                        },
                        style = MaterialTheme.typography.bodySmall,
                        color = statusContent,
                    )
                }
            }
        }

        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Button(
                onClick = {
                    runCatching { uriHandler.openUri(refreshLink) }
                },
                modifier = Modifier.weight(1f),
            ) {
                Text("Получить токен")
            }
            OutlinedButton(
                onClick = onCheck,
                enabled = !state.tokenChecking,
                modifier = Modifier.weight(1f),
            ) {
                if (state.tokenChecking) {
                    CircularProgressIndicator(
                        modifier = Modifier.size(16.dp),
                        strokeWidth = 2.dp,
                        color = LocalContentColor.current,
                    )
                } else {
                    Text("Проверить")
                }
            }
        }

        Card(modifier = Modifier.fillMaxWidth()) {
            Column(
                modifier = Modifier.padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        text = "Показывать токены",
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.weight(1f),
                    )
                    Switch(
                        checked = showTokens,
                        onCheckedChange = { showTokens = it },
                    )
                }
                val transformation: VisualTransformation =
                    if (showTokens) {
                        VisualTransformation.None
                    } else {
                        PasswordVisualTransformation()
                    }
                OutlinedTextField(
                    value = token,
                    onValueChange = { token = it },
                    label = { Text("MESH_TOKEN") },
                    placeholder = { Text("cookie aupd_token") },
                    supportingText = {
                        Text("Можно вставить значение с префиксом Bearer.")
                    },
                    visualTransformation = transformation,
                    maxLines = 6,
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = refreshToken,
                    onValueChange = { refreshToken = it },
                    label = { Text("MESH_REFRESH_TOKEN (необязательно)") },
                    placeholder = { Text("cookie aupd_refresh_token") },
                    supportingText = {
                        Text("Нужен для автообновления токена.")
                    },
                    visualTransformation = transformation,
                    maxLines = 4,
                    modifier = Modifier.fillMaxWidth(),
                )
                Button(
                    onClick = { onSave(token, refreshToken) },
                    enabled = token.isNotBlank() && !state.tokenSaving,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    if (state.tokenSaving) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(16.dp),
                            strokeWidth = 2.dp,
                            color = LocalContentColor.current,
                        )
                    } else {
                        Text("Сохранить")
                    }
                }
            }
        }

        Text(
            text = "Токен хранится только на этом устройстве. Ссылка для " +
                "получения cookie открывается в браузере: войди в МЭШ и " +
                "скопируй aupd_token.",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

@Suppress("unused")
private fun TokenStatus.statusText(): String = label
