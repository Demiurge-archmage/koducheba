import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runner import execute


class ProcessTests(unittest.TestCase):
    def test_run_process_captures_stdout(self):
        ok, output, timed_out = execute.run_process([sys.executable, "-c", "print('ok')"])
        self.assertTrue(ok)
        self.assertEqual(output, "ok\n")
        self.assertFalse(timed_out)


class SubmissionExecutionTests(unittest.TestCase):
    def test_python_submission_is_written_without_compilation(self):
        with tempfile.TemporaryDirectory() as root:
            compiled = execute.compile_submission({
                "language": "python",
                "execution_mode": "program",
                "code": "print('ok')",
            }, root)
            self.assertEqual(compiled["kind"], "interpreted")
            self.assertEqual(Path(compiled["path"]).read_text(encoding="utf-8"), "print('ok')")

    @patch("runner.execute.run_process", return_value=(True, "5\n", False))
    def test_program_output_is_trimmed(self, run_process):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / "solution.py"
            source.write_text("print(5)", encoding="utf-8")
            result = execute.execute_test(
                {"language": "python", "execution_mode": "program"},
                {"path": str(source)},
                {"input_data": ""},
                1,
            )
        self.assertEqual(result, {"output": "5", "runtime_error": False})
        self.assertEqual(run_process.call_args.args[0][:2], [sys.executable, "-I"])

    @patch("runner.execute.run_process", return_value=(True, "not-json", False))
    def test_invalid_function_result_is_a_runtime_error(self, run_process):
        result = execute.execute_test(
            {
                "language": "python",
                "execution_mode": "function",
                "function_name": "add",
                "code": "def add(a, b): return a + b",
            },
            {"path": "solution.py"},
            {"input_data": [2, 3]},
            1,
        )
        self.assertTrue(result["runtime_error"])
        self.assertIn("JSON", result["output"])


if __name__ == "__main__":
    unittest.main()
