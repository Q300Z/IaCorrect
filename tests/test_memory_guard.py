"""Unit & E2E tests for MemoryGuard RAM watchdog and streaming batch indexing."""

from __future__ import annotations

import hashlib
import tempfile
import threading
import unittest
from pathlib import Path

from iacorrect.config import Settings, WorkspaceConfig
from iacorrect.db import connect
from iacorrect.indexer import index_repository
from iacorrect.memory_guard import (
    MemoryGuard,
    MemoryLimitExceeded,
    get_process_rss_bytes,
    get_system_memory_bytes,
)

_MIB = 1024 * 1024


class _TinyEmbedder:
    dim = 16

    def embed_passages(self, texts: list[str], batch_size: int = 16) -> list[list[float]]:
        out = []
        for t in texts:
            d = hashlib.sha256(t.encode("utf-8")).digest()
            out.append([((d[i] / 127.5) - 1.0) for i in range(16)])
        return out

    def embed_query(self, text: str) -> list[float]:
        return self.embed_passages([text])[0]


class TestMemoryGuard(unittest.TestCase):
    def test_system_and_process_memory_readers(self) -> None:
        total, avail = get_system_memory_bytes()
        rss = get_process_rss_bytes()
        self.assertGreater(total, 0)
        self.assertGreater(avail, 0)
        self.assertLessEqual(avail, total)
        self.assertGreater(rss, 0)

    def test_guard_raises_on_rss_limit_and_percent_limit(self) -> None:
        # 1. Explicit max_ram_mb breached (RSS 600 MiB > 512 MiB)
        guard_abs = MemoryGuard(
            max_ram_mb=512,
            max_ram_percent=90.0,
            min_free_ram_mb=256,
            hard_kill=False,
            _mem_provider=lambda: (16_384 * _MIB, 8_000 * _MIB),
            _rss_provider=lambda: 600 * _MIB,
        )
        with self.assertRaises(MemoryLimitExceeded):
            guard_abs.check_now("test-abs")

        # 2. Percent cap breached (70% of 1000 MiB = 700 MiB; RSS 750 MiB > 700 MiB)
        guard_pct = MemoryGuard(
            max_ram_mb=2048,
            max_ram_percent=70.0,
            min_free_ram_mb=100,
            hard_kill=False,
            _mem_provider=lambda: (1_000 * _MIB, 500 * _MIB),
            _rss_provider=lambda: 750 * _MIB,
        )
        with self.assertRaises(MemoryLimitExceeded):
            guard_pct.check_now("test-pct")

    def test_guard_raises_on_low_system_available_ram(self) -> None:
        guard = MemoryGuard(
            max_ram_mb=8192,
            max_ram_percent=90.0,
            min_free_ram_mb=1024,
            hard_kill=False,
            _mem_provider=lambda: (16_384 * _MIB, 512 * _MIB),
            _rss_provider=lambda: 128 * _MIB,
        )
        with self.assertRaises(MemoryLimitExceeded):
            guard.check_now("low-free")

    def test_watchdog_triggers_hard_kill_callback(self) -> None:
        killed = threading.Event()
        reasons: list[str] = []
        rss_val = 100 * _MIB

        def fake_kill(reason: str) -> None:
            reasons.append(reason)
            killed.set()

        guard = MemoryGuard(
            max_ram_mb=256,
            max_ram_percent=80.0,
            min_free_ram_mb=256,
            check_interval_s=0.03,
            hard_kill=True,
            _mem_provider=lambda: (8_192 * _MIB, 4_000 * _MIB),
            _rss_provider=lambda: rss_val,
            _kill_fn=fake_kill,
        )
        with guard:
            self.assertFalse(killed.is_set())
            rss_val = 512 * _MIB
            self.assertTrue(killed.wait(timeout=1.0))
        self.assertEqual(len(reasons), 1)
        self.assertIn("512 MiB", reasons[0])

    def test_streaming_batch_indexing_and_guard_abort(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for i in range(5):
                (root / f"Mod{i}.java").write_text(
                    f"package com.demo;\npublic class Mod{i} {{ public int f{i}() {{ return {i}; }} }}\n",
                    encoding="utf-8",
                )

            settings = Settings(
                project_root=root,
                repo_dir=root,
                db_path=root / ".iacorrect" / "index.db",
                cache_dir=root / "ext_cache",
                index_batch_files=2,
                embed_batch_size=2,
            )
            res = index_repository(settings, full=True, embedder=_TinyEmbedder())
            self.assertEqual(res["upserted_files"], 5)

            conn = connect(settings.db_path, read_only=True)
            cnt = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            conn.close()
            self.assertEqual(cnt, 5)

            # Now run with a breaching guard -> must abort cleanly with MemoryLimitExceeded
            breaching_guard = MemoryGuard(
                max_ram_mb=64,
                min_free_ram_mb=0,
                hard_kill=False,
                _mem_provider=lambda: (8_192 * _MIB, 4_000 * _MIB),
                _rss_provider=lambda: 128 * _MIB,
            )
            with self.assertRaises(MemoryLimitExceeded):
                index_repository(
                    settings,
                    full=True,
                    embedder=_TinyEmbedder(),
                    memory_guard=breaching_guard,
                )

    def test_workspace_from_toml_parses_memory_section(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            toml_path = root / "iacorrect.toml"
            toml_path.write_text(
                """
[memory]
max_ram_mb = 3072
max_ram_percent = 60.0
min_free_ram_mb = 1536
embed_batch_size = 8
index_batch_files = 40

[projects.demo]
path = "."
""",
                encoding="utf-8",
            )
            ws = WorkspaceConfig.from_toml(toml_path)
            s = ws.settings_for_project("demo")
            self.assertEqual(s.max_ram_mb, 3072)
            self.assertEqual(s.max_ram_percent, 60.0)
            self.assertEqual(s.min_free_ram_mb, 1536)
            self.assertEqual(s.embed_batch_size, 8)
            self.assertEqual(s.index_batch_files, 40)


if __name__ == "__main__":
    unittest.main()
