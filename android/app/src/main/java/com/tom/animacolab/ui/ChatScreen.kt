@file:OptIn(androidx.compose.material3.ExperimentalMaterial3ExpressiveApi::class)

package com.tom.animacolab.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.outlined.ChatBubbleOutline
import androidx.compose.material.icons.outlined.DeleteSweep
import androidx.compose.material.icons.outlined.Refresh
import androidx.compose.material.icons.outlined.RocketLaunch
import androidx.compose.material.icons.outlined.StopCircle
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearWavyProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import com.tom.animacolab.AppViewModel
import com.tom.animacolab.ChatUiState
import com.tom.animacolab.ChatViewModel
import com.tom.animacolab.UiState
import com.tom.animacolab.colab.ColabSessionManager
import com.tom.animacolab.colab.DeploymentTarget
import com.tom.animacolab.data.ChatMessage
import com.tom.animacolab.ui.theme.AnimaShape
import com.tom.animacolab.ui.theme.Spacing

@Composable
fun ChatScreen(
    vm: AppViewModel,
    chatVm: ChatViewModel,
    state: UiState,
    chatState: ChatUiState,
    onOpenSettings: () -> Unit,
) {
    var confirmClear by rememberSaveable { mutableStateOf(false) }
    var confirmT4 by rememberSaveable { mutableStateOf(false) }
    val preset = state.chatPresets.firstOrNull { it.id == state.chatModelId }
        ?: state.chatPresets.firstOrNull { it.recommended }
        ?: state.chatPresets.firstOrNull()
    val listState = rememberLazyListState()
    val send = {
        if (preset != null) chatVm.send(state.config, preset, state.chatReady)
    }
    val startChat = {
        if (!state.googleLoggedIn) {
            onOpenSettings()
        } else if (state.colabAccelerator.isTpu) {
            confirmT4 = true
        } else {
            vm.startDeployment(DeploymentTarget.Chat)
        }
    }

    LaunchedEffect(state.chatReady) {
        if (!state.chatReady && chatState.sending) chatVm.stop()
    }
    LaunchedEffect(chatState.messages.size, chatState.messages.lastOrNull()?.content?.length) {
        if (chatState.messages.isNotEmpty() && !listState.isScrollInProgress) {
            listState.scrollToItem(chatState.messages.lastIndex)
        }
    }

    Column(Modifier.fillMaxSize().imePadding()) {
        ScreenHeader(
            title = "AI 聊天",
            subtitle = when {
                chatState.sending && chatState.thinking -> "Qwen 正在思考…"
                state.chatReady -> "Qwen3.8-27B · 本地多轮对话"
                else -> "独立部署 · 免费 Colab T4"
            },
            actions = {
                IconButton(onClick = vm::connect) {
                    Icon(Icons.Outlined.Refresh, contentDescription = "刷新聊天连接")
                }
                IconButton(
                    onClick = { confirmClear = true },
                    enabled = chatState.messages.isNotEmpty(),
                ) {
                    Icon(Icons.Outlined.DeleteSweep, contentDescription = "清空对话")
                }
            },
        )
        if (!state.chatReady) {
            ChatDeploymentCard(state, onStart = startChat)
        }
        LazyColumn(
            modifier = Modifier.weight(1f).fillMaxWidth(),
            state = listState,
            contentPadding = PaddingValues(horizontal = Spacing.screen, vertical = Spacing.sm),
            verticalArrangement = Arrangement.spacedBy(Spacing.md),
        ) {
            if (chatState.messages.isEmpty()) {
                item {
                    ChatEmptyState(onSuggestion = chatVm::setInput)
                }
            }
            items(chatState.messages, key = { it.id }) { message ->
                ChatBubble(message, thinking = chatState.sending && chatState.thinking)
            }
            if (chatState.error != null) {
                item {
                    ChatError(
                        message = chatState.error,
                        onRetry = {
                            if (preset != null) chatVm.retry(state.config, preset, state.chatReady)
                        },
                        enabled = state.chatReady && !chatState.sending,
                    )
                }
            }
        }
        Row(
            modifier = Modifier.fillMaxWidth().padding(
                start = Spacing.screen,
                end = Spacing.sm,
                top = Spacing.xs,
                bottom = Spacing.sm,
            ),
            verticalAlignment = Alignment.Bottom,
        ) {
            AnimaTextField(
                value = chatState.input,
                onValueChange = chatVm::setInput,
                modifier = Modifier.weight(1f),
                placeholder = if (state.chatReady) "给 Qwen 发消息…" else "部署聊天服务后即可发消息",
                minLines = 1,
                maxLines = 5,
                enabled = state.chatReady,
            )
            Spacer(Modifier.width(Spacing.xs))
            if (chatState.sending) {
                IconButton(
                    onClick = chatVm::stop,
                    modifier = Modifier.size(52.dp).clip(CircleShape)
                        .background(MaterialTheme.colorScheme.errorContainer),
                ) {
                    Icon(
                        Icons.Outlined.StopCircle,
                        contentDescription = "停止回答",
                        tint = MaterialTheme.colorScheme.onErrorContainer,
                    )
                }
            } else {
                IconButton(
                    onClick = send,
                    enabled = state.chatReady && chatState.input.isNotBlank(),
                    modifier = Modifier.size(52.dp).clip(CircleShape)
                        .background(
                            if (state.chatReady && chatState.input.isNotBlank()) {
                                MaterialTheme.colorScheme.primary
                            } else {
                                MaterialTheme.colorScheme.surfaceContainerHigh
                            }
                        ),
                ) {
                    Icon(
                        Icons.AutoMirrored.Filled.Send,
                        contentDescription = "发送",
                        tint = if (state.chatReady && chatState.input.isNotBlank()) {
                            MaterialTheme.colorScheme.onPrimary
                        } else {
                            MaterialTheme.colorScheme.onSurfaceVariant
                        },
                    )
                }
            }
        }
    }

    if (confirmClear) {
        ConfirmDialog(
            title = "清空当前对话？",
            text = "本机保存的聊天记录将被删除。",
            confirmLabel = "清空",
            onConfirm = {
                confirmClear = false
                chatVm.clear()
            },
            onDismiss = { confirmClear = false },
        )
    }
    if (confirmT4) {
        ConfirmDialog(
            title = "改用 T4 部署 AI 聊天？",
            text = "将停止当前 TPU 会话，创建 T4 会话并自动部署 Qwen3.8-27B。",
            confirmLabel = "切换并部署",
            onConfirm = {
                confirmT4 = false
                vm.confirmChatT4()
            },
            onDismiss = { confirmT4 = false },
        )
    }
}

@Composable
private fun ChatDeploymentCard(state: UiState, onStart: () -> Unit) {
    val deploying = state.session is ColabSessionManager.State.Starting ||
        state.session is ColabSessionManager.State.Deploying
    val targetChat = state.deployTarget == DeploymentTarget.Chat
    ExpressiveCard(
        modifier = Modifier.fillMaxWidth().padding(horizontal = Spacing.screen),
        containerColor = MaterialTheme.colorScheme.primaryContainer,
    ) {
        Text(
            when {
                deploying && targetChat -> "正在部署 Qwen 聊天"
                state.imageReady -> "当前是生图模式"
                else -> "启动你的 Qwen 聊天助手"
            },
            style = MaterialTheme.typography.titleMediumEmphasized,
            color = MaterialTheme.colorScheme.onPrimaryContainer,
        )
        Spacer(Modifier.height(Spacing.xs))
        Text(
            when {
                deploying && targetChat -> state.deployLogs.lastOrNull().orEmpty()
                state.imageReady -> "切换后会保留生图模型，之后可随时切回"
                else -> "Qwen3.8-27B 量化版 · 约 13.1GB · 支持多轮中文对话"
            },
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onPrimaryContainer.copy(alpha = 0.78f),
            maxLines = 2,
        )
        if (deploying && targetChat) {
            Spacer(Modifier.height(Spacing.sm))
            LinearWavyProgressIndicator(modifier = Modifier.fillMaxWidth())
        } else {
            Spacer(Modifier.height(Spacing.sm))
            PrimaryActionButton(
                text = if (state.googleLoggedIn) "一键部署 AI 聊天" else "去设置登录 Google",
                onClick = onStart,
                modifier = Modifier.fillMaxWidth(),
                icon = Icons.Outlined.RocketLaunch,
            )
        }
    }
}

@Composable
private fun ChatEmptyState(onSuggestion: (String) -> Unit) {
    Column(
        modifier = Modifier.fillMaxWidth().padding(vertical = Spacing.xxl),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Surface(
            shape = CircleShape,
            color = MaterialTheme.colorScheme.tertiaryContainer,
            modifier = Modifier.size(64.dp),
        ) {
            Box(contentAlignment = Alignment.Center) {
                Icon(
                    Icons.Outlined.ChatBubbleOutline,
                    contentDescription = null,
                    modifier = Modifier.size(30.dp),
                    tint = MaterialTheme.colorScheme.onTertiaryContainer,
                )
            }
        }
        Spacer(Modifier.height(Spacing.md))
        Text(
            "和 Qwen 聊聊",
            style = MaterialTheme.typography.titleLargeEmphasized,
            color = MaterialTheme.colorScheme.onSurface,
        )
        Spacer(Modifier.height(Spacing.xs))
        Text(
            "文案、学习、编程或日常问题，都可以从这里开始",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            textAlign = TextAlign.Center,
        )
        Spacer(Modifier.height(Spacing.lg))
        listOf("帮我润色一段中文文案", "用简单的话解释一个概念", "帮我制定一周学习计划").forEach { text ->
            SuggestionChip(text = text, onClick = { onSuggestion("$text：") })
            Spacer(Modifier.height(Spacing.xs))
        }
    }
}

@Composable
private fun SuggestionChip(text: String, onClick: () -> Unit) {
    Surface(
        onClick = onClick,
        shape = AnimaShape.pill,
        color = MaterialTheme.colorScheme.surfaceContainerHigh,
    ) {
        Text(
            text,
            modifier = Modifier.padding(horizontal = Spacing.lg, vertical = Spacing.sm),
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

@Composable
private fun ChatBubble(message: ChatMessage, thinking: Boolean) {
    val user = message.role == "user"
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = if (user) Arrangement.End else Arrangement.Start,
    ) {
        Surface(
            modifier = Modifier.widthIn(max = 320.dp),
            shape = if (user) {
                RoundedCornerShape(20.dp, 20.dp, 4.dp, 20.dp)
            } else {
                RoundedCornerShape(20.dp, 20.dp, 20.dp, 4.dp)
            },
            color = if (user) {
                MaterialTheme.colorScheme.primaryContainer
            } else {
                MaterialTheme.colorScheme.surfaceContainerHigh
            },
        ) {
            Column(Modifier.padding(horizontal = Spacing.lg, vertical = Spacing.md)) {
                Text(
                    if (user) "你" else "Qwen",
                    style = MaterialTheme.typography.labelSmall,
                    color = if (user) {
                        MaterialTheme.colorScheme.onPrimaryContainer.copy(alpha = 0.72f)
                    } else {
                        MaterialTheme.colorScheme.primary
                    },
                    fontWeight = FontWeight.SemiBold,
                )
                Spacer(Modifier.height(Spacing.xxs))
                if (!user && message.content.isEmpty() && thinking) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        CircularProgressIndicator(modifier = Modifier.size(16.dp), strokeWidth = 2.dp)
                        Spacer(Modifier.width(Spacing.sm))
                        Text(
                            "正在思考…",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                } else if (message.content.isNotEmpty()) {
                    SelectionContainer {
                        Text(
                            message.content,
                            style = MaterialTheme.typography.bodyLarge,
                            color = if (user) {
                                MaterialTheme.colorScheme.onPrimaryContainer
                            } else {
                                MaterialTheme.colorScheme.onSurface
                            },
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun ChatError(message: String, onRetry: () -> Unit, enabled: Boolean) {
    Surface(
        shape = AnimaShape.cardSmall,
        color = MaterialTheme.colorScheme.errorContainer,
        modifier = Modifier.fillMaxWidth(),
    ) {
        Row(
            modifier = Modifier.padding(Spacing.md),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                message,
                modifier = Modifier.weight(1f),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onErrorContainer,
            )
            TextButton(onClick = onRetry, enabled = enabled) {
                Text("重试")
            }
        }
    }
}
