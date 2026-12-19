import unittest

from gateway import _history_item, _history_params


def graph(ids=("1", "2", "3", "4", "5", "6", "7", "8", "9", "10")):
    clip, vae, positive, negative, unet, latent, sampler, decode, save, lora = ids
    return {
        clip: {"class_type": "CLIPLoader", "inputs": {"clip_name": "te.safetensors"}},
        vae: {"class_type": "VAELoader", "inputs": {"vae_name": "vae.safetensors"}},
        positive: {"class_type": "CLIPTextEncode", "inputs": {"text": "safe, 1girl", "clip": [clip, 0]}},
        negative: {"class_type": "CLIPTextEncode", "inputs": {"text": "blurry", "clip": [clip, 0]}},
        unet: {"class_type": "UNETLoader", "inputs": {"unet_name": "graph.safetensors"}},
        latent: {"class_type": "EmptyLatentImage", "inputs": {"width": 832, "height": 1216, "batch_size": 2}},
        sampler: {"class_type": "KSampler", "inputs": {
            "seed": 42, "steps": 12, "cfg": 1.0, "sampler_name": "euler", "scheduler": "simple",
            "model": [lora, 0], "positive": [positive, 0], "negative": [negative, 0],
            "latent_image": [latent, 0],
        }},
        lora: {"class_type": "LoraLoaderModelOnly", "inputs": {
            "lora_name": "style.safetensors", "strength_model": 0.75, "model": [unet, 0],
        }},
        decode: {"class_type": "VAEDecode", "inputs": {"samples": [sampler, 0], "vae": [vae, 0]}},
        save: {"class_type": "SaveImage", "inputs": {"filename_prefix": "test", "images": [decode, 0]}},
    }


class GatewayHistoryTest(unittest.TestCase):
    def assert_graph_params(self, params):
        self.assertEqual("graph.safetensors", params["model"])
        self.assertEqual("safe, 1girl", params["positive"])
        self.assertEqual("blurry", params["negative"])
        self.assertEqual(42, params["seed"])
        self.assertEqual(12, params["steps"])
        self.assertEqual(1.0, params["cfg"])
        self.assertEqual("euler", params["sampler"])
        self.assertEqual("simple", params["scheduler"])
        self.assertEqual(832, params["width"])
        self.assertEqual(1216, params["height"])
        self.assertEqual(2, params["batch"])
        self.assertEqual("te.safetensors", params["textEncoder"])
        self.assertEqual("vae.safetensors", params["vae"])
        self.assertEqual("style.safetensors", params["lora"])
        self.assertEqual(0.75, params["loraStrength"])

    def test_legacy_fixed_graph_still_parses(self):
        self.assert_graph_params(_history_params(graph()))

    def test_arbitrary_node_ids_parse_by_type_and_links(self):
        nodes = graph(("clip", "vae", "positive", "negative", "unet", "latent", "sampler", "decode", "save", "lora"))
        self.assert_graph_params(_history_params(nodes))

    def test_metadata_preserves_exact_model_identity(self):
        metadata = {"anima": {
            "profileId": "custom", "workflowId": "anima-qwen-v1", "artifact": "exact.safetensors",
            "textEncoder": "custom-te.safetensors", "vae": "custom-vae.safetensors",
            "lora": "metadata-lora.safetensors", "loraStrength": 0.6,
        }}
        params = _history_params(graph(), metadata)
        self.assertEqual("custom", params["profileId"])
        self.assertEqual("anima-qwen-v1", params["workflowId"])
        self.assertEqual("exact.safetensors", params["artifact"])
        self.assertEqual("exact.safetensors", params["model"])
        self.assertEqual("custom-te.safetensors", params["textEncoder"])
        self.assertEqual("custom-vae.safetensors", params["vae"])
        self.assertEqual("metadata-lora.safetensors", params["lora"])
        self.assertEqual(0.6, params["loraStrength"])

    def test_history_item_reads_comfy_extra_data(self):
        nodes = graph(("a", "b", "c", "d", "e", "f", "g", "h", "i", "j"))
        record = {
            "prompt": [1, "pid", nodes, {"anima": {"profileId": "base", "artifact": "graph.safetensors"}}, []],
            "outputs": {"i": {"images": [{"filename": "out.png", "subfolder": "", "type": "output"}]}},
            "status": {"completed": True, "status_str": "success", "messages": []},
        }
        item = _history_item("pid", record)
        self.assertEqual("base", item["params"]["profileId"])
        self.assertEqual("out.png", item["images"][0]["filename"])

    def test_moss_graph_parses_flux_latent_and_skip_layer_model(self):
        nodes = graph()
        nodes["6"]["class_type"] = "EmptyFlux2LatentImage"
        nodes["10"] = {"class_type": "SkipLayerGuidanceDiTSimple", "inputs": {
            "single_layers": "22", "double_layers": "", "start_percent": 0, "end_percent": 0.5,
            "model": ["5", 0],
        }}
        params = _history_params(nodes)
        self.assertEqual("graph.safetensors", params["model"])
        self.assertEqual(832, params["width"])
        self.assertEqual(1216, params["height"])
        self.assertEqual(2, params["batch"])
        self.assertIsNone(params["lora"])

    def test_invalid_graph_returns_safe_defaults(self):
        params = _history_params(None)
        self.assertEqual("", params["model"])
        self.assertIsNone(params["seed"])


if __name__ == "__main__":
    unittest.main()
