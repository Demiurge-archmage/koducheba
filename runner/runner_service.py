"""Private HTTP service that runs one restricted Docker sandbox per submission."""
import base64
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import docker
from docker.errors import DockerException

# execute.py — единый источник списка языков; в контейнере сервис запускается
# скриптом из того же каталога (/app), в тестах импортируется как пакет runner.
if __package__:
    from .execute import SUPPORTED as SUPPORTED_LANGUAGES
else:
    from execute import SUPPORTED as SUPPORTED_LANGUAGES

HOST = "0.0.0.0"
PORT = int(os.environ.get("RUNNER_PORT", "8081"))
TOKEN = os.environ.get("RUNNER_TOKEN", "")
IMAGE = os.environ.get("SANDBOX_IMAGE", "code-runner:latest")
MAX_BODY = 128 * 1024
MAX_CODE = 50_000
MAX_TESTS = 50
client = docker.from_env(timeout=8)


def strict_equal(actual, expected):
    if isinstance(actual, bool) or isinstance(expected, bool):
        return type(actual) is type(expected) and actual == expected
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        return actual == expected
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(strict_equal(a, b) for a, b in zip(actual, expected))
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(strict_equal(actual[key], expected[key]) for key in actual)
    return type(actual) is type(expected) and actual == expected


def matches_return_type(value, expected_type):
    if expected_type == "any": return True
    if expected_type == "number": return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected_type == "string": return isinstance(value, str)
    if expected_type == "boolean": return isinstance(value, bool)
    if expected_type == "array": return isinstance(value, list)
    if expected_type == "object": return isinstance(value, dict)
    if expected_type == "null": return value is None
    return False


def execute_submission(data):
    """Run each test in a fresh container; never let one test affect another."""
    results = []
    tests = data["tests"]
    for index, test in enumerate(tests):
        payload = {
            "code": data["code"],
            "language": data["language"],
            "execution_mode": data["execution_mode"],
            "function_name": data.get("function_name", ""),
            "return_type": data.get("return_type", "any"),
            "tests": [{
                "input_data": test.get("input_data", "" if data["execution_mode"] == "program" else []),
                "expected_value": test.get("expected_value"),
            }],
        }
        container = None
        try:
            container = client.containers.create(
                image=IMAGE,
                command=["python", "/app/execute.py"],
                stdin_open=False,
                tty=False,
                detach=True,
                environment={"PAYLOAD_B64": base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")},
                network_disabled=True,
                read_only=True,
                user="10001:10001",
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                mem_limit="768m",
                memswap_limit="768m",
                nano_cpus=1_000_000_000,
                pids_limit=64,
                ulimits=[docker.types.Ulimit(name="nofile", soft=128, hard=128)],
                tmpfs={"/tmp": "rw,exec,nosuid,nodev,size=256m,mode=1777"},
                labels={"app": "learning-code-sandbox"},
            )
            container.start()
            exit_info = container.wait(timeout=20)
            logs = container.logs(stdout=True, stderr=True, tail=1).decode("utf-8", "replace")
            if exit_info.get("StatusCode", 1) != 0:
                result = {"passed": False, "expected": test.get("expected_value"), "output": logs[-MAX_BODY:] or "Sandbox failed", "runtime_error": True}
            else:
                try:
                    parsed = json.loads(logs.strip().splitlines()[-1])
                    raw = parsed.get("results", [])[0]
                    actual = raw.get("output")
                    expected = test.get("expected_value")
                    if data["execution_mode"] == "program":
                        passed = not raw.get("runtime_error") and isinstance(actual, str) and actual.strip() == str(expected).strip()
                    else:
                        passed = not raw.get("runtime_error") and matches_return_type(actual, data.get("return_type", "any")) and strict_equal(actual, expected)
                    result = dict(raw)
                    result.update({"expected": expected, "passed": passed})
                except (ValueError, IndexError, AttributeError, TypeError):
                    result = {"passed": False, "expected": test.get("expected_value"), "output": "Не удалось разобрать результат выполнения.", "runtime_error": True}
            results.append(result)
            # Compilation errors are deterministic for this submission; avoid compiling
            # the same invalid source for every remaining test.
            output = str(result.get("output", ""))
            if "Ошибка компиляции" in output or "Компиляция " in output and "превысила лимит" in output:
                for remaining in tests[index + 1:]:
                    results.append({"passed": False, "expected": remaining.get("expected_value"), "output": output, "runtime_error": True})
                break
        except Exception as exc:
            results.append({"passed": False, "expected": test.get("expected_value"), "output": f"Ошибка песочницы: {str(exc)[:500]}", "runtime_error": True})
        finally:
            if container is not None:
                try:
                    container.remove(force=True, v=True)
                except DockerException:
                    pass
    return results


class Handler(BaseHTTPRequestHandler):
    server_version = "LearningRunner/2.0"

    def log_message(self, fmt, *args):
        print("runner: " + (fmt % args))

    def send_json(self, status, payload):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/health":
            try:
                client.ping()
                self.send_json(200, {"status": "ok"})
            except Exception:
                self.send_json(503, {"status": "unavailable"})
            return
        self.send_json(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/execute":
            self.send_json(404, {"error": "not found"})
            return
        if not TOKEN or self.headers.get("Authorization") != f"Bearer {TOKEN}":
            self.send_json(401, {"error": "unauthorized"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if size < 1 or size > MAX_BODY:
                self.send_json(413, {"error": "request too large"})
                return
            data = json.loads(self.rfile.read(size))
            code, language, tests = data.get("code"), data.get("language"), data.get("tests")
            if not isinstance(code, str) or len(code) > MAX_CODE:
                self.send_json(400, {"error": "invalid code"})
                return
            if language not in SUPPORTED_LANGUAGES or not isinstance(tests, list) or not 1 <= len(tests) <= MAX_TESTS:
                self.send_json(400, {"error": "invalid language or tests"})
                return
            if data.get("execution_mode") not in ("program", "function"):
                self.send_json(400, {"error": "invalid execution mode"})
                return
            if data["execution_mode"] == "function" and not (isinstance(data.get("function_name"), str) and re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", data["function_name"])):
                self.send_json(400, {"error": "invalid function name"})
                return
            if not all(isinstance(test, dict) and "expected_value" in test for test in tests):
                self.send_json(400, {"error": "invalid tests"})
                return
            results = execute_submission(data)
            self.send_json(200, {"results": results})
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError, TypeError) as exc:
            self.send_json(400, {"error": str(exc)[:300]})
        except Exception:
            self.send_json(500, {"error": "runner internal error"})


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("RUNNER_TOKEN must be configured")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
