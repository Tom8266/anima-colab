package com.tom.animacolab

import com.sun.net.httpserver.HttpServer
import com.tom.animacolab.data.ApiException
import com.tom.animacolab.data.ChatClient
import com.tom.animacolab.data.ChatMessage
import com.tom.animacolab.data.ChatModelPreset
import com.tom.animacolab.data.Config
import com.tom.animacolab.data.SseDecoder
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.async
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.net.InetAddress
import java.net.InetSocketAddress
import java.nio.charset.StandardCharsets

class ChatClientTest {
    private val preset = ChatModelPreset(
        id = "qwen3.8-27b",
        display = "Qwen",
        desc = "",
        runtime = "llama_cpp",
        modelFile = "model.gguf",
        artifacts = emptyList(),
        context = 4096,
        maxOutput = 1024,
        temperature = 1.0,
        topP = 0.95,
        topK = 20,
        minP = 0.0,
    )

    @Test
    fun sseDecoderHandlesSplitLinesAndMultilineData() {
        val decoder = SseDecoder()
        assertEquals(emptyList<String>(), decoder.feed("data: {\"value\":"))
        assertEquals(emptyList<String>(), decoder.feed("1}\r"))
        assertEquals(listOf("{\"value\":1}"), decoder.feed("\n\n"))
        assertEquals(listOf("first\nsecond"), decoder.feed("data: first\ndata: second\n\n"))
        assertEquals(listOf("[DONE]"), decoder.feed("data: [DONE]\n") + decoder.finish())
    }

    @Test
    fun clientStreamsUtf8AndReasoningAcrossPacketBoundaries() = runBlocking {
        val server = HttpServer.create(InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0)
        server.createContext("/anima/v1/chat/completions") { exchange ->
            val chunks = listOf(
                "data: {\"choices\":[{\"delta\":{\"reasoning_content\":\"think\"}}]}\n\n",
                "data: {\"choices\":[{\"delta\":{\"content\":\"你好，世界\"}}]}\n\n",
                "data: [DONE]\n\n",
            )
            val body = chunks.joinToString("").toByteArray(StandardCharsets.UTF_8)
            exchange.responseHeaders.set("Content-Type", "text/event-stream")
            exchange.sendResponseHeaders(200, 0)
            exchange.responseBody.use { output ->
                val split = chunks.joinToString("").indexOf("好") + 1
                output.write(body, 0, split)
                output.flush()
                Thread.sleep(5)
                output.write(body, split, body.size - split)
                output.flush()
            }
            exchange.close()
        }
        server.start()
        try {
            val url = "http://${server.address.hostString}:${server.address.port}"
            val deltas = StringBuilder()
            var reasoning = 0
            ChatClient().stream(
                Config(url, "token"),
                listOf(ChatMessage(role = "user", content = "hello")),
                preset,
                onReasoning = { reasoning++ },
                onDelta = { deltas.append(it) },
            )
            assertEquals("你好，世界", deltas.toString())
            assertEquals(1, reasoning)
        } finally {
            server.stop(0)
        }
    }

    @Test
    fun cancellationClosesStreamingCall() = runBlocking {
        val server = HttpServer.create(InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0)
        server.createContext("/anima/v1/chat/completions") { exchange ->
            exchange.sendResponseHeaders(200, 0)
            exchange.responseBody.use { output ->
                output.write("data: {\"choices\":[{\"delta\":{\"content\":\"first\"}}]}\n\n".toByteArray())
                output.flush()
                Thread.sleep(5000)
            }
            exchange.close()
        }
        server.start()
        try {
            val url = "http://${server.address.hostString}:${server.address.port}"
            val first = CompletableDeferred<Unit>()
            val job = async {
                ChatClient().stream(
                    Config(url, "token"),
                    listOf(ChatMessage(role = "user", content = "hello")),
                    preset,
                    onReasoning = {},
                    onDelta = { first.complete(Unit) },
                )
            }
            withTimeout(10_000) { first.await() }
            withTimeout(5000) { job.cancelAndJoin() }
        } finally {
            server.stop(0)
        }
    }

    @Test
    fun historyTrimKeepsRecentTurnsAndLatestUser() {
        val messages = (0 until 4).flatMap { index ->
            listOf(
                ChatMessage(role = "user", content = "question-$index-${"x".repeat(30)}"),
                ChatMessage(role = "assistant", content = "answer-$index-${"y".repeat(30)}"),
            )
        }
        val trimmed = trimChatHistory(messages, 200)
        assertEquals("user", trimmed.first().role)
        assertEquals(messages.last(), trimmed.last())
        assertTrue(trimmed.size < messages.size)
        assertTrue(trimmed.sumOf { it.content.length + 16 } <= 200)
    }

    @Test(expected = ApiException::class)
    fun httpErrorBecomesApiException() = runBlocking {
        val server = HttpServer.create(InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0)
        server.createContext("/anima/v1/chat/completions") { exchange ->
            val body = "{\"error\":\"chat_unavailable\"}".toByteArray()
            exchange.sendResponseHeaders(502, body.size.toLong())
            exchange.responseBody.use { it.write(body) }
            exchange.close()
        }
        server.start()
        try {
            val url = "http://${server.address.hostString}:${server.address.port}"
            ChatClient().stream(
                Config(url, "bad"),
                listOf(ChatMessage(role = "user", content = "hello")),
                preset,
                onReasoning = {},
                onDelta = {},
            )
        } finally {
            server.stop(0)
        }
    }
}
