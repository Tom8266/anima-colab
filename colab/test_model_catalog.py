import copy
import json
import unittest
from pathlib import Path

from model_catalog import load_catalog, select_artifacts, validate_asset_references, validate_catalog


class ModelCatalogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = load_catalog()

    def test_real_catalog_is_valid_and_base_is_default(self):
        self.assertTrue(validate_catalog(self.catalog))
        self.assertEqual("base", next(m["id"] for m in self.catalog["models"] if m.get("recommended")))
        self.assertEqual(["base"], [m["id"] for m in self.catalog["models"]
                                    if m.get("deployable", True)
                                    and any(a.get("role") == "model" for a in m.get("artifacts", []))
                                    and all(a.get("url") for a in m.get("artifacts", []))])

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
