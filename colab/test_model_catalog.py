import copy
import json
import unittest
from pathlib import Path

from model_catalog import load_catalog, model_by_id, select_artifacts, validate_asset_references, validate_catalog


class ModelCatalogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = load_catalog()

    def test_real_catalog_is_valid_and_base_is_default(self):
        self.assertTrue(validate_catalog(self.catalog))
        self.assertEqual("base", next(m["id"] for m in self.catalog["models"] if m.get("recommended")))
        self.assertEqual(["base", "moss-sft"], [m["id"] for m in self.catalog["models"]
                                                if m.get("deployable", True)
                                                and any(a.get("role") == "model" for a in m.get("artifacts", []))
                                                and all(a.get("url") for a in m.get("artifacts", []))])

    def test_moss_profile_uses_official_quantized_artifacts(self):
        model = model_by_id(self.catalog, "moss-sft")
        self.assertEqual("moss-image-v1", model["workflowId"])
        self.assertEqual(["t4"], model["accelerators"])
        artifacts = select_artifacts(self.catalog, ["moss-sft"], "t4")
        self.assertEqual(3, len(artifacts))
        self.assertEqual(5413698958, artifacts[0]["minBytes"])
        self.assertTrue(all("/resolve/2929efe3cdd506c0a430bcfca70a9a8d805cc095/" in a["url"]
                            for a in artifacts))
        with self.assertRaisesRegex(ValueError, "不支持当前加速卡"):
            select_artifacts(self.catalog, ["moss-sft"], "tpu")

    def test_templates_and_negative_presets_exist(self):
        templates = json.loads(Path("android/app/src/main/assets/templates.json").read_text(encoding="utf-8"))
        self.assertTrue(validate_asset_references(self.catalog, templates))
        invalid = copy.deepcopy(self.catalog)
        invalid["models"][0]["promptPolicy"]["negativePreset"] = "missing"
        with self.assertRaisesRegex(ValueError, "未知负向预设"):
            validate_asset_references(invalid, templates)

    def test_base_downloads_existing_three_artifacts(self):
        artifacts = select_artifacts(self.catalog, ["base"], "t4")
        self.assertEqual(3, len(artifacts))
        self.assertEqual("anima-base-v1.0.safetensors", artifacts[0]["filename"])

    def test_chat_profile_selects_gguf_from_content_root(self):
        model = model_by_id(self.catalog, "qwen3.8-27b", "chat")
        self.assertEqual("llama_cpp", model["runtime"])
        self.assertEqual(4096, model["defaults"]["context"])
        artifacts = select_artifacts(self.catalog, ["qwen3.8-27b"], "t4", "chat")
        self.assertEqual(1, len(artifacts))
        self.assertEqual("content", artifacts[0]["root"])
        self.assertEqual("models/llm", artifacts[0]["subdirectory"])
        self.assertEqual(13146393504, artifacts[0]["minBytes"])
        with self.assertRaisesRegex(ValueError, "未知或不可部署"):
            select_artifacts(self.catalog, ["qwen3.8-27b"], "t4")
        with self.assertRaisesRegex(ValueError, "不支持当前加速卡"):
            select_artifacts(self.catalog, ["qwen3.8-27b"], "tpu", "chat")

    def test_shared_dependencies_are_deduplicated(self):
        catalog = copy.deepcopy(self.catalog)
        aesthetic = next(m for m in catalog["models"] if m["id"] == "aesthetic")
        main = next(a for a in aesthetic["artifacts"] if a["role"] == "model")
        main["url"] = "https://example.test/aesthetic.safetensors"
        main["minBytes"] = 3500000000
        artifacts = select_artifacts(catalog, ["base", "aesthetic"], "t4")
        self.assertEqual(4, len(artifacts))
        self.assertEqual(1, sum(a["role"] == "textEncoder" for a in artifacts))
        self.assertEqual(1, sum(a["role"] == "vae" for a in artifacts))

    def test_unknown_manual_and_incompatible_models_fail_before_download(self):
        with self.assertRaisesRegex(ValueError, "未知或不可部署"):
            select_artifacts(self.catalog, ["missing"], "t4")
        with self.assertRaisesRegex(ValueError, "缺少下载地址"):
            select_artifacts(self.catalog, ["aesthetic"], "t4")
        with self.assertRaisesRegex(ValueError, "未知或不可部署"):
            select_artifacts(self.catalog, ["kirazuri"], "t4")
        catalog = copy.deepcopy(self.catalog)
        next(m for m in catalog["models"] if m["id"] == "kirazuri")["deployable"] = True
        with self.assertRaisesRegex(ValueError, "主模型"):
            select_artifacts(catalog, ["kirazuri"], "t4")
        catalog = copy.deepcopy(self.catalog)
        next(m for m in catalog["models"] if m["id"] == "base")["accelerators"] = ["t4"]
        with self.assertRaisesRegex(ValueError, "不支持当前加速卡"):
            select_artifacts(catalog, ["base"], "tpu")


if __name__ == "__main__":
    unittest.main()
