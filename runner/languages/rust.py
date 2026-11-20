"""Адаптер Rust: компиляция rustc, функции оборачиваются самодостаточным JSON-рантаймом."""
import json
import re
from pathlib import Path

from .base import LanguageAdapter, compile_or_raise, load_template, require_function_name, run_case


def rust_type(value):
    """Возвращает Rust-тип для JSON-значения (для сигнатуры обвязки)."""
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "i64"
    if isinstance(value, float):
        return "f64"
    if isinstance(value, str):
        return "String"
    if isinstance(value, list):
        subtype = rust_type(value[0]) if value else "Json"
        return f"Vec<{subtype}>"
    return "Json"


def rust_conv(expr, typ):
    """Выражение конвертации Json-аргумента в значение типа typ."""
    if typ == "i64":
        return f"{expr}.as_i64()"
    if typ == "f64":
        return f"{expr}.as_f64()"
    if typ == "bool":
        return f"{expr}.as_bool()"
    if typ == "String":
        return f"{expr}.as_string()"
    if typ == "Json":
        return f"{expr}.clone()"
    inner = re.fullmatch(r"Vec<(.+)>", typ)
    if inner:
        return f"{expr}.array_of(|x| {rust_conv('x', inner.group(1))})"
    return f"{expr}.clone()"


class RustAdapter(LanguageAdapter):
    name = "rust"

    def build(self, payload, root):
        root = Path(root)
        if payload["execution_mode"] == "program":
            source = payload["code"]
        else:
            function_name = require_function_name(payload, "Rust")
            cases = payload.get("tests") or []
            sample_args = cases[0].get("input_data", []) if cases else []
            if not isinstance(sample_args, list):
                raise RuntimeError("Для Rust в режиме функции args должен быть JSON-массив.")
            types = [rust_type(arg) for arg in sample_args]
            call_args = ", ".join(rust_conv(f"arg_at(&args, {i})", typ) for i, typ in enumerate(types))
            main_part = (load_template("rust_runner_main.rs")
                         .replace("__FUNCTION_NAME__", function_name)
                         .replace("__CALL_ARGS__", call_args))
            source = (
                load_template("rust_json_runtime.rs")
                + "\n// ----- код ученика -----\n"
                + payload["code"]
                + main_part
            )
        source_path = root / "solution.rs"
        binary = root / "solution"
        source_path.write_text(source, encoding="utf-8")
        compile_or_raise(
            ["rustc", "--edition", "2021", "-O", str(source_path), "-o", str(binary)],
            root,
            "Rust",
        )
        return {"kind": "rust", "binary": str(binary), "root": str(root)}

    def run_program(self, compiled, input_data, test_dir):
        return run_case([compiled["binary"]], input_data=input_data, cwd=test_dir)

    def run_function(self, compiled, payload, args, test_dir):
        env = {"ARGS_JSON": json.dumps(args, ensure_ascii=False, separators=(",", ":"))}
        return run_case([compiled["binary"]], cwd=test_dir, env=env, json_output=True)
