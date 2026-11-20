import json
import unittest
from unittest.mock import MagicMock, patch

from runner import runner_service


class ResultComparisonTests(unittest.TestCase):
    def test_strict_equal_does_not_mix_booleans_with_numbers(self):
        self.assertFalse(runner_service.strict_equal(True, 1))
        self.assertFalse(runner_service.strict_equal([True], [1]))
        self.assertTrue(runner_service.strict_equal(1, 1.0))

    def test_strict_equal_compares_nested_values(self):
        self.assertTrue(runner_service.strict_equal({"items": [1, 2]}, {"items": [1, 2]}))
        self.assertFalse(runner_service.strict_equal({"items": [1, 2]}, {"items": [2, 1]}))

    def test_matches_return_type(self):
        self.assertTrue(runner_service.matches_return_type(5, "number"))
        self.assertFalse(runner_service.matches_return_type(True, "number"))
        self.assertTrue(runner_service.matches_return_type([], "array"))
        self.assertFalse(runner_service.matches_return_type({}, "array"))
        self.assertTrue(runner_service.matches_return_type(None, "any"))


class PassedMarkingTests(unittest.TestCase):
    """check_passed: неверный результат не проходит ни в одном режиме."""

    def test_program_passed_only_on_exact_output(self):
        data = {"execution_mode": "program"}
        self.assertTrue(runner_service.check_passed(data, {"output": "5\n"}, "5"))
        self.assertFalse(runner_service.check_passed(data, {"output": "6"}, "5"))
        self.assertFalse(runner_service.check_passed(data, {"output": 5}, "5"))

    def test_function_passed_only_on_matching_value_and_type(self):
        data = {"execution_mode": "function", "return_type": "number"}
        self.assertTrue(runner_service.check_passed(data, {"output": 5}, 5))
        self.assertFalse(runner_service.check_passed(data, {"output": 6}, 5))
        self.assertFalse(runner_service.check_passed(data, {"output": "5"}, 5))

    def test_runtime_error_never_passes(self):
        self.assertFalse(
            runner_service.check_passed({"execution_mode": "program"}, {"output": "5", "runtime_error": True}, "5")
        )
        self.assertFalse(
            runner_service.check_passed({"execution_mode": "function"}, {"output": 5, "runtime_error": True}, 5)
        )


class ContractValidationTests(unittest.TestCase):
    def valid_payload(self):
        return {
            "code": "print(1)",
            "language": "python",
            "execution_mode": "program",
            "tests": [{"input_data": "", "expected_value": "1"}],
        }

    def test_valid_request_passes(self):
        payload = self.valid_payload()
        self.assertIs(runner_service.contract.validate_request(payload), payload)

    def test_language_and_mode_are_whitelisted(self):
        with self.assertRaises(ValueError):
            runner_service.contract.validate_request({**self.valid_payload(), "language": "ruby"})
        with self.assertRaises(ValueError):
            runner_service.contract.validate_request({**self.valid_payload(), "execution_mode": "eval"})

    def test_function_mode_requires_valid_function_name(self):
        payload = {**self.valid_payload(), "execution_mode": "function", "function_name": "add"}
        runner_service.contract.validate_request(payload)
        with self.assertRaises(ValueError):
            runner_service.contract.validate_request({**payload, "function_name": "1bad"})

    def test_limits_are_enforced(self):
        with self.assertRaises(ValueError):
            runner_service.contract.validate_request({**self.valid_payload(), "code": "x" * 51_000})
        with self.assertRaises(ValueError):
            runner_service.contract.validate_request({**self.valid_payload(), "tests": []})
        with self.assertRaises(ValueError):
            runner_service.contract.validate_request({**self.valid_payload(), "tests": [{"input_data": ""}] * 51})
        with self.assertRaises(ValueError):
            runner_service.contract.validate_request({**self.valid_payload(), "tests": [{"input_data": ""}]})


class SandboxExecutionTests(unittest.TestCase):
    @patch.object(runner_service, "client")
    def test_each_test_uses_a_fresh_restricted_container(self, client):
        containers = []
        for output in ("5", "0"):
            container = MagicMock()
            container.wait.return_value = {"StatusCode": 0}
            container.logs.return_value = (
                json.dumps({"results": [{"output": output, "runtime_error": False}]}) + "\n"
            ).encode()
            containers.append(container)
        client.containers.create.side_effect = containers

        results = runner_service.execute_submission(
            {
                "code": "a, b = map(int, input().split()); print(a + b)",
                "language": "python",
                "execution_mode": "program",
                "tests": [
                    {"input_data": "2 3", "expected_value": "5"},
                    {"input_data": "-1 1", "expected_value": "0"},
                ],
            }
        )

        self.assertEqual([result["passed"] for result in results], [True, True])
        self.assertEqual(client.containers.create.call_count, 2)
        options = client.containers.create.call_args_list[0].kwargs
        self.assertTrue(options["network_disabled"])
        self.assertTrue(options["read_only"])
        self.assertEqual(options["cap_drop"], ["ALL"])
        self.assertEqual(options["user"], "10001:10001")
        self.assertEqual(options["security_opt"], ["no-new-privileges:true"])
        for container in containers:
            container.start.assert_called_once_with()
            container.remove.assert_called_once_with(force=True, v=True)

    @patch.object(runner_service, "client")
    def test_compilation_error_skips_remaining_containers(self, client):
        container = MagicMock()
        container.wait.return_value = {"StatusCode": 1}
        container.logs.return_value = b"Sandbox failed\n\xd0\x9e\xd1\x88\xd0\xb8\xd0\xb1\xd0\xba\xd0\xb0 \xd0\xba\xd0\xbe\xd0\xbc\xd0\xbf\xd0\xb8\xd0\xbb\xd1\x8f\xd1\x86\xd0\xb8\xd0\xb8 Java"
        client.containers.create.return_value = container

        results = runner_service.execute_submission(
            {
                "code": "invalid",
                "language": "java",
                "execution_mode": "program",
                "tests": [
                    {"input_data": "", "expected_value": "first"},
                    {"input_data": "", "expected_value": "second"},
                ],
            }
        )

        self.assertEqual(len(results), 2)
        self.assertEqual(client.containers.create.call_count, 1)
        self.assertFalse(results[0]["passed"])
        self.assertEqual(results[1]["expected"], "second")
        container.remove.assert_called_once_with(force=True, v=True)


if __name__ == "__main__":
    unittest.main()
