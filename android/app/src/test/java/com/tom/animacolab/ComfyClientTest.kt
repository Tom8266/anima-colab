package com.tom.animacolab

import com.tom.animacolab.data.ComfyClient
import com.tom.animacolab.data.LoopbackBypassProxySelector
import com.tom.animacolab.data.ModelPreset
import com.tom.animacolab.data.ResolvedModel
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Test
import java.io.IOException
import java.net.InetSocketAddress
import java.net.Proxy
import java.net.ProxySelector
import java.net.SocketAddress
import java.net.URI

class ComfyClientTest {
    private val client = ComfyClient()

    @Test
    fun onlyLoopbackBypassesSystemProxy() {
        val proxy = Proxy(Proxy.Type.HTTP, InetSocketAddress("192.168.1.5", 7890))
        val fallback = object : ProxySelector() {
            override fun select(uri: URI): List<Proxy> = listOf(proxy)
            override fun connectFailed(uri: URI?, sa: SocketAddress?, ioe: IOException?) = Unit
        }
        val selector = LoopbackBypassProxySelector(fallback)
        listOf("http://127.0.0.1:8091", "http://localhost:8091", "http://[::1]:8091").forEach { url ->
            assertEquals(Proxy.NO_PROXY, selector.select(URI(url)).single())
        }
        assertEquals(proxy, selector.select(URI("https://example.trycloudflare.com")).single())
    }

    @Test
    fun healthParsesIndependentChatReadiness() {
        val health = client.parseHealth(JSONObject("""
            {"ok":true,"comfy":false,"chat":true,"mode":"chat","target":"chat","status":"ready",
             "queue":{"running":0,"pending":0},"device":"Tesla T4"}
        """.trimIndent()))
        assertEquals(true, health.chat)
        assertEquals(false, health.comfy)
        assertEquals("chat", health.mode)
        assertEquals("ready", health.status)
    }

    @Test
    fun infoParsesCheckpointsAndStringOptions() {
        val info = client.parseInfo(JSONObject("""
            {"unets":[{"name":"base.safetensors"}],"checkpoints":[{"name":"model.ckpt"}],
             "vaes":[{"name":"vae.safetensors"}],"text_encoders":[{"name":"te.safetensors"}],
             "loras":[],"samplers":["euler"],"schedulers":["simple"],"defaults":{}}
        """.trimIndent()))
        assertEquals(listOf("model.ckpt"), info.checkpoints)
        assertEquals(listOf("euler"), info.samplers)
        assertEquals(listOf("simple"), info.schedulers)
    }

    @Test
    fun historyParsesModelMetadataAndLora() {
        val item = client.parseHistoryItem(JSONObject("""
            {"prompt_id":"p1","images":[],"created":1,"params":{
             "model":"actual.safetensors","profileId":"custom","workflowId":"custom-v1",
             "artifact":"actual.safetensors","textEncoder":"te.safetensors","vae":"vae.safetensors",
             "lora":"style.safetensors","loraStrength":0.65,"steps":12,"cfg":1.0,
             "sampler":"euler","scheduler":"simple","width":1024,"height":1024,"batch":2}}
        """.trimIndent()))
        val params = item.params!!
        assertEquals("custom", params.profileId)
        assertEquals("actual.safetensors", params.artifact)
        assertEquals("style.safetensors", params.lora)
        assertEquals(0.65f, params.loraStrength, 0.0001f)
        assertEquals(2, params.batch)
    }

    @Test
    fun historyKeepsJsonNullLoraAsNull() {
        val item = client.parseHistoryItem(JSONObject("""
            {"prompt_id":"p1","images":[],"params":{"model":"base.safetensors","lora":null}}
        """.trimIndent()))
        assertNull(item.params?.lora)
    }

    @Test
    fun submissionCarriesExactModelMetadata() {
        val preset = ModelPreset(
            id = "base", match = emptyList(), display = "Base", desc = "",
            steps = 30, cfg = 4.5, sampler = "er_sde", scheduler = "simple",
            qualityPositive = "", negativePreset = "base", sizes = listOf(1024 to 1024),
        )
        val model = ResolvedModel(preset, "exact.safetensors", "unet", "te.safetensors", "vae.safetensors")
        val graph = JSONObject().put("node", JSONObject())
        val body = ComfyClient.submissionBody(graph, "client", model, "lora.safetensors", 0.7f)
        assertSame(graph, body.getJSONObject("prompt"))
        val metadata = body.getJSONObject("extra_data").getJSONObject("anima")
        assertEquals("exact.safetensors", metadata.getString("artifact"))
        assertEquals("te.safetensors", metadata.getString("textEncoder"))
        assertEquals("vae.safetensors", metadata.getString("vae"))
        assertEquals("lora.safetensors", metadata.getString("lora"))
    }
}
