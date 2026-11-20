"""Адаптер Java: компиляция javac, функции вызываются через рефлексию (Gson)."""

import json
from pathlib import Path

from .base import LanguageAdapter, compile_or_raise, load_template, require_function_name, run_case

GSON_CP = "/usr/share/java/gson.jar"
FUNCTION_NAME_RE = r"[A-Za-z_$][A-Za-z0-9_$]*"


class JavaAdapter(LanguageAdapter):
    name = "java"

    def build(self, payload, root):
        root = Path(root)
        if payload["execution_mode"] == "program":
            source = payload["code"]
            filename = root / "Main.java"
            runner_class = "Main"
        else:
            require_function_name(payload, "Java", FUNCTION_NAME_RE)
            source = (
                "import com.google.gson.*;\nimport java.lang.reflect.*\n"
                + payload["code"]
                + load_template("java_runner_body.java")
            )
            filename = root / "Solution.java"
            runner_class = "__Runner"
        filename.write_text(source, encoding="utf-8")
        compile_or_raise(["javac", "-encoding", "UTF-8", "-cp", GSON_CP, str(filename)], root, "Java")
        return {"kind": "java", "root": str(root), "runner": runner_class}

    def run_program(self, compiled, input_data, test_dir):
        command = ["java", "-cp", f"{compiled['root']}:{GSON_CP}", compiled["runner"]]
        return run_case(command, input_data=input_data, cwd=test_dir)

    def run_function(self, compiled, payload, args, test_dir):
        env = {
            "ARGS_JSON": json.dumps(args, ensure_ascii=False),
            "FUNCTION_NAME": payload["function_name"],
        }
        command = ["java", "-cp", f"{compiled['root']}:{GSON_CP}", "__Runner"]
        return run_case(command, cwd=test_dir, env=env, json_output=True)
