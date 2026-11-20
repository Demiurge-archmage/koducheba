"""Адаптер C++: компиляция g++, функции оборачиваются main'ом с nlohmann/json."""

import json
from pathlib import Path

from .base import LanguageAdapter, compile_or_raise, load_template, require_function_name, run_case


def cpp_type(value):
    """Возвращает C++-тип для JSON-значения (для сигнатуры обвязки)."""
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int" if -(2**31) <= value < 2**31 else "long long"
    if isinstance(value, float):
        return "double"
    if isinstance(value, str):
        return "std::string"
    if isinstance(value, list):
        subtype = cpp_type(value[0]) if value else "nlohmann::json"
        return f"std::vector<{subtype}>"
    return "nlohmann::json"


class CppAdapter(LanguageAdapter):
    name = "cpp"

    def build(self, payload, root):
        root = Path(root)
        if payload["execution_mode"] == "program":
            source = payload["code"]
        else:
            function_name = require_function_name(payload, "C++")
            cases = payload.get("tests") or []
            sample_args = cases[0].get("input_data", []) if cases else []
            if not isinstance(sample_args, list):
                raise RuntimeError("Для C++ в режиме функции args должен быть JSON-массив.")
            types = [cpp_type(arg) for arg in sample_args]
            call_args = ", ".join(f"args.at({i}).get<{typ}>()" for i, typ in enumerate(types))
            main_part = (
                load_template("cpp_runner_main.cpp")
                .replace("__FUNCTION_NAME__", function_name)
                .replace("__CALL_ARGS__", call_args)
            )
            source = (
                "#include <bits/stdc++.h>\n#include <nlohmann/json.hpp>\nusing nlohmann::json;\n"
                + payload["code"]
                + "\n"
                + main_part
            )
        source_path = root / "solution.cpp"
        binary = root / "solution"
        source_path.write_text(source, encoding="utf-8")
        compile_or_raise(
            ["g++", "-std=c++17", "-O2", "-pipe", str(source_path), "-o", str(binary)],
            root,
            "C++",
        )
        return {"kind": "cpp", "binary": str(binary), "root": str(root)}

    def run_program(self, compiled, input_data, test_dir):
        return run_case([compiled["binary"]], input_data=input_data, cwd=test_dir)

    def run_function(self, compiled, payload, args, test_dir):
        env = {"ARGS_JSON": json.dumps(args, ensure_ascii=False, separators=(",", ":"))}
        return run_case([compiled["binary"]], cwd=test_dir, env=env, json_output=True)
