import base64
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app.store import Store, clean_config, normalize_base_url
from app import store as store_module
from app.tools.vision import prepare_image
from app import service


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(self.tmp.name)

    def test_config_persists_all_tools(self):
        config = self.store.get_config()
        self.assertEqual(len(config["enabled_tools"]), 13)
        config["model"] = "Qwen/example-vision"
        config["enabled_tools"]["analyze_image"] = False
        self.store.save_config(config)
        reloaded = Store(self.tmp.name)
        self.assertEqual(reloaded.get_config()["model"], "Qwen/example-vision")
        self.assertFalse(reloaded.get_config()["enabled_tools"]["analyze_image"])

    def test_stats_persist(self):
        self.store.record_call(tokens=23)
        self.store.record_call(failed=True)
        self.assertEqual(Store(self.tmp.name).get_stats(), {"calls": 2, "tokens": 23, "errors": 1})

    def test_url_validation(self):
        self.assertEqual(normalize_base_url("http://host.docker.internal:18011/v1/"), "http://host.docker.internal:18011/v1")
        for value in ("file:///etc/passwd", "http://user:pass@host/v1", "http://host/models", "http://host/v1?x=1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_base_url(value)
        with self.assertRaises(ValueError):
            clean_config({"enabled_tools": {"unknown": True}})

    def test_empty_example_config_uses_environment_default(self):
        with patch.object(store_module, "DEFAULT_URL", "http://host.docker.internal:18000/v1"):
            self.assertEqual(clean_config({"base_url": ""})["base_url"], "http://host.docker.internal:18000/v1")


class VisionTests(unittest.TestCase):
    def test_image_is_validated_and_reencoded(self):
        output = io.BytesIO()
        Image.new("RGB", (40, 30), "red").save(output, format="PNG")
        image = "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")
        result = prepare_image(image)
        self.assertTrue(result.startswith("data:image/png;base64,"))
        self.assertNotEqual(result, image)

    def test_remote_url_and_invalid_bytes_rejected(self):
        for value in ("https://example.com/image.png", "data:image/png;base64,%%%%"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                prepare_image(value)


class DispatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_tool_is_not_called(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            config = store.get_config()
            config["enabled_tools"]["review_code"] = False
            store.save_config(config)
            with patch.object(service, "STORE", store):
                with self.assertRaisesRegex(ValueError, "deaktiviert"):
                    await service.execute_tool("review_code", {"code": "print(1)"})
            self.assertEqual(store.get_stats()["calls"], 0)

    async def test_system_tool_records_call_without_model(self):
        class FakeClient:
            def __init__(self, base_url, api_key):
                self.base_url = base_url

            async def models(self):
                return [{"id": "example/model"}]

        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            with patch.object(service, "STORE", store), patch.object(service, "VllmClient", FakeClient):
                result = await service.execute_tool("test_connection")
            self.assertIn("1 Modell", result)
            self.assertEqual(store.get_stats()["calls"], 1)


if __name__ == "__main__":
    unittest.main()

