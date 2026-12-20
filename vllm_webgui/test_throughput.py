import unittest
from unittest.mock import patch

import server


class ThroughputTests(unittest.TestCase):
    def test_latest_running_entry_includes_cache_metrics(self):
        log = "\n".join([
            "Avg prompt throughput: 2.0 tokens/s, Avg generation throughput: 3.0 tokens/s, GPU KV cache usage: 1.0%, Prefix cache hit rate: 2.0%",
            "(APIServer pid=1) INFO Engine 000: Avg prompt throughput: 0.0 tokens/s, Avg generation throughput: 128.1 tokens/s, Running: 1 reqs, Waiting: 0 reqs, GPU KV cache usage: 29.4%, Prefix cache hit rate: 98.1%",
        ])
        with patch.object(server, "tail_logs", return_value=log):
            result = server.latest_throughput_for("vllm-test", "running")
        self.assertEqual(result["label"], "Avg pro 0.0 | Avg gen 128.1 | KV cache: 29.4% | hit rate: 98.1%")
        self.assertEqual(result["kv_cache"], "29.4")
        self.assertEqual(result["hit_rate"], "98.1")
        self.assertIn("GPU KV cache usage: 29.4%", result["title"])

    def test_missing_optional_metrics_do_not_reuse_older_values(self):
        log = "\n".join([
            "Avg prompt throughput: 2.0 tokens/s, Avg generation throughput: 3.0 tokens/s, GPU KV cache usage: 40%, Prefix cache hit rate: 50%",
            "Avg prompt throughput: 4.0 tokens/s, Avg generation throughput: 5.0 tokens/s",
        ])
        with patch.object(server, "tail_logs", return_value=log):
            result = server.latest_throughput_for("vllm-test", "running")
        self.assertEqual(result["label"], "Avg pro 4.0 | Avg gen 5.0")
        self.assertIsNone(result["kv_cache"])
        self.assertIsNone(result["hit_rate"])

    def test_stopped_container_does_not_read_old_logs(self):
        with patch.object(server, "tail_logs") as logs:
            self.assertEqual(server.latest_throughput_for("vllm-test", "stopped"), {})
            logs.assert_not_called()


if __name__ == "__main__":
    unittest.main()
