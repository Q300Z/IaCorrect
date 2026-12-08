"""Graceful shutdown: Ctrl+C (SIGINT) and system kill (SIGTERM) exit cleanly."""

from __future__ import annotations

import io
import signal
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest import mock

from iacorrect import cli


def _run_main(argv: list[str]) -> tuple[int, str]:
    err = io.StringIO()
    with (
        mock.patch.object(sys, "argv", ["iacorrect", *argv]),
        redirect_stderr(err),
    ):
        try:
            cli.main()
        except SystemExit as exc:
            return (exc.code if isinstance(exc.code, int) else 1), err.getvalue()
    return 0, err.getvalue()


class TestGracefulShutdown(unittest.TestCase):
    def test_keyboard_interrupt_clean_exit_130(self) -> None:
        with (
            tempfile.TemporaryDirectory() as td,
            mock.patch.object(cli, "_dispatch", side_effect=KeyboardInterrupt),
        ):
            code, err = _run_main(["stats", "--repo", td])
        self.assertEqual(code, 130)
        self.assertIn("Ctrl+C", err)
        self.assertNotIn("Traceback", err)

    def test_sigterm_clean_exit_143(self) -> None:
        with (
            tempfile.TemporaryDirectory() as td,
            mock.patch.object(
                cli,
                "_dispatch",
                side_effect=cli.ShutdownRequested("SIGTERM reçu — arrêt demandé"),
            ),
        ):
            code, err = _run_main(["stats", "--repo", td])
        self.assertEqual(code, 143)
        self.assertIn("SIGTERM", err)
        self.assertNotIn("Traceback", err)

    def test_index_interrupt_mentions_resume(self) -> None:
        hint = cli._interrupt_hint("index")
        self.assertIn("reprendre", hint)
        self.assertEqual(cli._interrupt_hint("search"), "")

    def test_sigterm_handler_raises_shutdown_requested(self) -> None:
        cli._install_signal_handlers()
        previous = signal.getsignal(signal.SIGTERM)
        try:
            with self.assertRaises(cli.ShutdownRequested):
                signal.raise_signal(signal.SIGTERM)
        finally:
            signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    unittest.main()
