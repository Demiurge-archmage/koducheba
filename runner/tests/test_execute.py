import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runner import execute
from runner.languages import get_adapter

ALL_LANGUAGES = ("python", "javascript", "java", "csharp", "cpp", "rust")
COMPILED_LANGUAGES = ("java", "csharp", "cpp", "rust")
TOOLCHAINS = {"java": "javac", "csharp": "dotnet", "cpp": "g++", "rust": "rustc"}
RUN_COMMANDS = {"python": sys.executable, "javascript": "node", "java": "java", "csharp": "dotnet"}


def program_payload(language):
    return {"language": language, "execution_mode": "program", "code": "solution-source"}


def function_payload(language):
    return {
        "language": language,
        "execution_mode": "function",
        "code": "fn add(a, b) { return a + b; }",
        "function_name": "add",
        "return_type": "number",
        "tests": [{"input_data": [2, 3], "expected_value": 5}],
    }


class ProcessTests(unittest.TestCase):
    def test_run_process_captures_stdout(self):
        ok, output, timed_out = execute.run_process([sys.executable, "-c", "print('ok')"])
        self.assertTrue(ok)
        self.assertEqual(output, "ok\n")
        self.assertFalse(timed_out)


class SubmissionExecutionTests(unittest.TestCase):
    def test_python_submission_is_written_without_compilation(self):
        with tempfile.TemporaryDirectory() as root:
            compiled = execute.compile_submission(
                {
                    "language": "python",
                    "execution_mode": "program",
                    "code": "print('ok')",
                },
                root,
            )
            self.assertEqual(compiled["kind"], "interpreted")
            self.assertEqual(Path(compiled["path"]).read_text(encoding="utf-8"), "print('ok')")

    @patch("runner.languages.base.run_process", return_value=(True, "5\n", False))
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

    @patch("runner.languages.base.run_process", return_value=(True, "not-json", False))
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


class LanguageAdapterMatrixTests(unittest.TestCase):
    """Каждый язык: успех, ошибка компиляции, таймаут, неверный результат."""

    def test_build_writes_source_and_uses_toolchain(self):
        for language in ALL_LANGUAGES:
            with self.subTest(language=language), tempfile.TemporaryDirectory() as root:
                with patch("runner.languages.base.run_process", return_value=(True, "", False)) as run_process:
                    compiled = get_adapter(language).build(program_payload(language), root)
                if language in COMPILED_LANGUAGES:
                    self.assertEqual(run_process.call_args.args[0][0], TOOLCHAINS[language])
                else:
                    self.assertEqual(compiled["kind"], "interpreted")

    def test_compile_error_is_reported_with_compiler_output(self):
        for language in COMPILED_LANGUAGES:
            with self.subTest(language=language), tempfile.TemporaryDirectory() as root:
                with (
                    patch("runner.languages.base.run_process", return_value=(False, "boom", False)),
                    self.assertRaises(RuntimeError) as ctx,
                ):
                    get_adapter(language).build(program_payload(language), root)
                self.assertIn("Ошибка компиляции", str(ctx.exception))
                self.assertIn("boom", str(ctx.exception))

    def test_compile_timeout_is_reported(self):
        for language in COMPILED_LANGUAGES:
            with self.subTest(language=language), tempfile.TemporaryDirectory() as root:
                with (
                    patch("runner.languages.base.run_process", return_value=(False, "", True)),
                    self.assertRaises(RuntimeError) as ctx,
                ):
                    get_adapter(language).build(program_payload(language), root)
                self.assertIn("превысила лимит времени", str(ctx.exception))

    def test_program_run_success(self):
        for language in ALL_LANGUAGES:
            with self.subTest(language=language), tempfile.TemporaryDirectory() as root:
                with patch("runner.languages.base.run_process", return_value=(True, "", False)):
                    compiled = get_adapter(language).build(program_payload(language), root)
                with patch("runner.languages.base.run_process", return_value=(True, "5\n", False)) as run_process:
                    result = get_adapter(language).run_program(compiled, "2 3", root)
                self.assertEqual(result, {"output": "5", "runtime_error": False})
                command = run_process.call_args.args[0]
                if language in RUN_COMMANDS:
                    self.assertEqual(command[0], RUN_COMMANDS[language])

    def test_program_run_timeout(self):
        for language in ALL_LANGUAGES:
            with self.subTest(language=language), tempfile.TemporaryDirectory() as root:
                with patch("runner.languages.base.run_process", return_value=(True, "", False)):
                    compiled = get_adapter(language).build(program_payload(language), root)
                timeout_result = (False, "Превышено время выполнения теста (2 секунды).", True)
                with patch("runner.languages.base.run_process", return_value=timeout_result):
                    result = get_adapter(language).run_program(compiled, "", root)
                self.assertTrue(result["runtime_error"])
                self.assertTrue(result["timed_out"])

    def test_function_run_success_parses_json(self):
        for language in ALL_LANGUAGES:
            with self.subTest(language=language), tempfile.TemporaryDirectory() as root:
                with patch("runner.languages.base.run_process", return_value=(True, "", False)):
                    compiled = get_adapter(language).build(function_payload(language), root)
                with patch("runner.languages.base.run_process", return_value=(True, "5", False)):
                    result = get_adapter(language).run_function(compiled, function_payload(language), [2, 3], root)
                self.assertEqual(result, {"output": 5, "runtime_error": False})

    def test_function_run_timeout(self):
        for language in ALL_LANGUAGES:
            with self.subTest(language=language), tempfile.TemporaryDirectory() as root:
                with patch("runner.languages.base.run_process", return_value=(True, "", False)):
                    compiled = get_adapter(language).build(function_payload(language), root)
                timeout_result = (False, "Превышено время выполнения теста (2 секунды).", True)
                with patch("runner.languages.base.run_process", return_value=timeout_result):
                    result = get_adapter(language).run_function(compiled, function_payload(language), [2, 3], root)
                self.assertTrue(result["runtime_error"])
                self.assertTrue(result["timed_out"])

    def test_wrong_function_result_is_returned_for_comparison(self):
        # Язык выполнился, но вернул не то значение: адаптер отдаёт его как есть,
        # а решение о прохождении принимает runner_service.check_passed.
        for language in ALL_LANGUAGES:
            with self.subTest(language=language), tempfile.TemporaryDirectory() as root:
                with patch("runner.languages.base.run_process", return_value=(True, "", False)):
                    compiled = get_adapter(language).build(function_payload(language), root)
                with patch("runner.languages.base.run_process", return_value=(True, "42", False)):
                    result = get_adapter(language).run_function(compiled, function_payload(language), [2, 3], root)
                self.assertFalse(result["runtime_error"])
                self.assertEqual(result["output"], 42)

    def test_function_run_non_json_output_is_a_runtime_error(self):
        for language in ALL_LANGUAGES:
            with self.subTest(language=language), tempfile.TemporaryDirectory() as root:
                with patch("runner.languages.base.run_process", return_value=(True, "", False)):
                    compiled = get_adapter(language).build(function_payload(language), root)
                with patch("runner.languages.base.run_process", return_value=(True, "not-json", False)):
                    result = get_adapter(language).run_function(compiled, function_payload(language), [2, 3], root)
                self.assertTrue(result["runtime_error"])
                self.assertIn("JSON", result["output"])


if __name__ == "__main__":
    unittest.main()
