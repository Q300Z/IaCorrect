"""Shell completion: `iacorrect completion bash` emits a valid, wired-up script."""

from __future__ import annotations

import io
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

from iacorrect import cli
from iacorrect.completion import SHELLS, render_completion


def _run_main(argv: list[str]) -> tuple[int, str]:
    out = io.StringIO()
    with (
        mock.patch.object(sys, "argv", ["iacorrect", *argv]),
        redirect_stdout(out),
    ):
        try:
            cli.main()
        except SystemExit as exc:
            return (exc.code if isinstance(exc.code, int) else 1), out.getvalue()
    return 0, out.getvalue()


class TestCompletion(unittest.TestCase):
    def test_bash_script_is_wired(self) -> None:
        code, out = _run_main(["completion", "bash"])
        self.assertEqual(code, 0)
        self.assertIn("complete -F _iacorrect iacorrect", out)
        # Every subcommand must be completable.
        for cmd in ("index", "stats", "search", "analyze", "benchmark", "compare"):
            self.assertIn(cmd, out)

    def test_unsupported_shell_rejected(self) -> None:
        code, _ = _run_main(["completion", "fish"])
        self.assertEqual(code, 2)  # argparse choices error

    def test_render_completion_rejects_unknown(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            render_completion("powershell")
        self.assertIn("powershell", str(ctx.exception))

    def test_shells_tuple(self) -> None:
        self.assertEqual(SHELLS, ("bash",))


if __name__ == "__main__":
    unittest.main()
