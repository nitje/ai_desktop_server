import os
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

import server


class ModelSizeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cache = self.root / "huggingface-cache" / "vllm-test"
        self.repo = self.cache / "hub" / "models--example--model"
        self.repo.mkdir(parents=True)
        cache_patch = patch.object(server, "HF_CACHE_BASE", self.root / "huggingface-cache")
        cache_patch.start()
        self.addCleanup(cache_patch.stop)
        self.item = {"name": "vllm-test", "model_format": "hf", "model": "example/model"}

    def test_counts_old_regular_blob_once_with_hardlinked_snapshot(self):
        blob = self.repo / "blobs" / "abc"
        blob.parent.mkdir()
        blob.write_bytes(b"a" * 1024)
        snapshot = self.repo / "snapshots" / "revision" / "model.safetensors"
        snapshot.parent.mkdir(parents=True)
        os.link(blob, snapshot)
        self.assertEqual(server.model_size_for(self.item), 1024)

    def test_counts_shared_blob_symlinks_once(self):
        blob = self.cache / "hub" / "blobs" / "ab" / "shared"
        blob.parent.mkdir(parents=True)
        blob.write_bytes(b"b" * 2048)
        repo_blob = self.repo / "blobs" / "abc"
        repo_blob.parent.mkdir()
        snapshot = self.repo / "snapshots" / "revision" / "model.safetensors"
        snapshot.parent.mkdir(parents=True)
        try:
            repo_blob.symlink_to(blob)
            snapshot.symlink_to(repo_blob)
        except OSError as exc:
            self.skipTest(f"Symlinks auf diesem System nicht erlaubt: {exc}")
        self.assertEqual(server.model_size_for(self.item), 2048)

    def test_shared_blob_link_accounting_without_symlink_permissions(self):
        blob = self.cache / "hub" / "blobs" / "ab" / "shared"
        blob.parent.mkdir(parents=True)
        blob.write_bytes(b"b" * 2048)
        virtual_link = self.repo / "blobs" / "abc"
        entry = Mock(path=str(virtual_link))
        entry.is_symlink.return_value = True
        original_resolve = Path.resolve

        def resolve(path, strict=False):
            if path == virtual_link:
                return blob
            return original_resolve(path, strict=strict)

        with patch.object(Path, "resolve", resolve), patch.object(
            server.os, "scandir", return_value=nullcontext([entry, entry])
        ):
            self.assertEqual(server.model_size_for(self.item), 2048)

    def test_does_not_follow_cache_link_outside_container_cache(self):
        outside = self.root / "other-container-model.safetensors"
        outside.write_bytes(b"c" * 4096)
        link = self.repo / "model.safetensors"
        try:
            link.symlink_to(outside)
        except OSError as exc:
            self.skipTest(f"Symlinks auf diesem System nicht erlaubt: {exc}")
        self.assertEqual(server.model_size_for(self.item), 0)

    def test_explicit_local_gguf_file_is_counted(self):
        model = self.root / "local.gguf"
        model.write_bytes(b"g" * 2048)
        item = {"name": "vllm-test", "model_format": "gguf", "gguf_file": str(model)}
        if not model.is_absolute() or not str(model).startswith("/"):
            self.skipTest("Linux-Pfad fuer lokale GGUF-Datei erforderlich")
        self.assertEqual(server.model_size_for(item), 2048)


if __name__ == "__main__":
    unittest.main()
