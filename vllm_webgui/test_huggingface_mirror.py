import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import server


class HuggingFaceMirrorTests(unittest.TestCase):
    def setUp(self):
        cache = tempfile.TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        patcher = patch.object(server, "HF_CACHE_BASE", Path(cache.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.data = {
            "name": "qwen-test",
            "profile": "xpu",
            "model_format": "hf_mirror",
            "model": "Qwen/Qwen3-0.6B",
            "mirror_endpoint": "NAS.example.lan:49003",
            "hf_token": "hfm_test_token",
        }

    def validate(self, old_item=None, **changes):
        with patch.object(server, "ensure_port_free"):
            return server.validate_container({**self.data, **changes}, old_item=old_item)

    def test_endpoint_and_repo_id_reach_the_vllm_container(self):
        item = self.validate(mirror_ca_path="/volume1/docker/huggingface_mirror/zertifikat/ca.crt")
        self.assertEqual(item["mirror_endpoint"], "https://nas.example.lan:49003")
        args = server.build_run_args(item)
        self.assertIn("HF_ENDPOINT=https://nas.example.lan:49003", args)
        self.assertIn("HF_TOKEN", args)
        self.assertIn("SSL_CERT_FILE=/etc/ssl/certs/huggingface-mirror-ca.pem", args)
        self.assertIn(
            "type=bind,source=/volume1/docker/huggingface_mirror/zertifikat/ca.crt,"
            "target=/etc/ssl/certs/huggingface-mirror-ca.pem,readonly",
            args,
        )
        self.assertEqual(args[-1], "Qwen/Qwen3-0.6B")
        self.assertFalse(any(item["hf_token"] in arg for arg in args))

    def test_saved_token_is_reused_only_for_the_same_mirror(self):
        saved = self.validate()
        reused = self.validate(old_item=saved, mirror_endpoint="https://nas.example.lan:49003/", hf_token="")
        self.assertEqual(reused["hf_token"], saved["hf_token"])
        with self.assertRaisesRegex(ValueError, "Mirror-Token"):
            self.validate(old_item=saved, mirror_endpoint="other.example.lan:49003", hf_token="")
        with self.assertRaisesRegex(ValueError, "Mirror-Token"):
            self.validate(hf_token="hf_upstream")
        public = self.validate(old_item=saved, model_format="hf", hf_token="")
        self.assertEqual(public["hf_token"], "")
        self.assertFalse(any(arg.startswith("HF_ENDPOINT=") for arg in server.build_run_args(public)))

    def test_different_sources_use_distinct_caches(self):
        first = self.validate()
        second = self.validate(mirror_endpoint="nas.example.lan:49004")
        public = self.validate(model_format="hf")
        self.assertNotEqual(server.config_hash(first), server.config_hash(second))
        self.assertNotEqual(server.model_cache_dir(first), server.model_cache_dir(second))
        self.assertNotEqual(server.model_cache_dir(first), server.model_cache_dir(public))
        self.assertEqual(server.hf_repo_refs(first), {"Qwen/Qwen3-0.6B"})
        self.assertTrue(all(path.is_relative_to(server.model_cache_dir(first)) for path in server.model_cache_paths(first)))

    def test_only_https_base_addresses_are_accepted(self):
        self.assertEqual(server.normalize_mirror_endpoint("[::1]:49003"), "https://[::1]:49003")
        for value in ("", "http://nas:49003", "https://nas:49003/api", "https://u@nas",
                      "https://nas:invalid", "https://nas:0", "https://nas?x", "https://[::1]junk"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                server.normalize_mirror_endpoint(value)

    def test_start_passes_token_via_environment(self):
        item = self.validate()
        with (
            patch.object(server, "find_config", return_value=item),
            patch.object(server, "ensure_port_free"),
            patch.object(server, "container_exists", return_value=False),
            patch.object(server, "record_start_attempt"),
            patch.object(server, "stream_command") as stream,
            patch.object(server, "append_job"),
            patch.object(server, "api_base_url", return_value="http://localhost:8000"),
            patch.object(server, "notify_container_start_when_ready"),
        ):
            server.job_start_container("test-job", item["name"])
        args = stream.call_args.args[1]
        self.assertEqual(stream.call_args.kwargs["env"]["HF_TOKEN"], item["hf_token"])
        self.assertFalse(any(item["hf_token"] in arg for arg in args))


if __name__ == "__main__":
    unittest.main()
