"""Адаптер JavaScript (Node.js): интерпретируемый, функции — в изолированном vm-контексте."""

from pathlib import Path

from .base import LanguageAdapter, b64_payload, load_template, run_case


class JavaScriptAdapter(LanguageAdapter):
    name = "javascript"

    def build(self, payload, root):
        path = Path(root) / "solution.js"
        path.write_text(payload["code"], encoding="utf-8")
        return {"kind": "interpreted", "path": str(path)}

    def run_program(self, compiled, input_data, test_dir):
        return run_case(["node", compiled["path"]], input_data=input_data, cwd=test_dir)

    def run_function(self, compiled, payload, args, test_dir):
        wrapper_path = Path(test_dir) / "invoke.js"
        wrapper_path.write_text(load_template("javascript_invoke.js"), encoding="utf-8")
        env = {
            "PAYLOAD_B64": b64_payload(
                {
                    "code": payload["code"],
                    "function_name": payload["function_name"],
                    "input_data": args,
                }
            )
        }
        return run_case(["node", "--max-old-space-size=64", str(wrapper_path)], cwd=test_dir, env=env, json_output=True)
