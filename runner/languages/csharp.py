"""Адаптер C#: компиляция dotnet build, функции вызываются через рефлексию."""

import json
from pathlib import Path

from .base import LanguageAdapter, compile_or_raise, load_template, require_function_name, run_case


class CSharpAdapter(LanguageAdapter):
    name = "csharp"

    def build(self, payload, root):
        root = Path(root)
        if payload["execution_mode"] == "program":
            source = payload["code"]
        else:
            require_function_name(payload, "C#")
            source = (
                "using System;\nusing System.Linq;\nusing System.Reflection;\nusing System.Text.Json;\n"
                + payload["code"]
                + load_template("csharp_runner_body.cs")
            )
        (root / "Program.cs").write_text(source, encoding="utf-8")
        (root / "Solution.csproj").write_text(load_template("solution.csproj"), encoding="utf-8")
        (root / "NuGet.Config").write_text(load_template("nuget.config"), encoding="utf-8")
        compile_or_raise(
            ["dotnet", "build", "Solution.csproj", "--configfile", "NuGet.Config", "--nologo", "--verbosity", "quiet"],
            root,
            "C#",
        )
        return {"kind": "csharp", "dll": str(root / "bin/Debug/net8.0/Solution.dll"), "root": str(root)}

    def run_program(self, compiled, input_data, test_dir):
        return run_case(["dotnet", compiled["dll"]], input_data=input_data, cwd=test_dir)

    def run_function(self, compiled, payload, args, test_dir):
        env = {
            "ARGS_JSON": json.dumps(args, ensure_ascii=False),
            "FUNCTION_NAME": payload["function_name"],
        }
        return run_case(["dotnet", compiled["dll"]], cwd=test_dir, env=env, json_output=True)
