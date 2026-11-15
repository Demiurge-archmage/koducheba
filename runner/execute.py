"""Compile/run a student submission inside one restricted, networkless container."""
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

MAX_OUTPUT = 16_000
TEST_TIMEOUT = 2.0
COMPILE_TIMEOUT = 12.0
SUPPORTED = {"python", "javascript", "csharp", "java", "cpp", "rust"}


def env_for(extra=None):
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "PYTHONIOENCODING": "utf-8",
        "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
        "DOTNET_NOLOGO": "1",
        "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
        "DOTNET_CLI_HOME": "/tmp/dotnet-home",
        "HOME": "/tmp/home",
        "LANG": "C.UTF-8",
    }
    if extra:
        env.update(extra)
    return env


def run_process(command, input_data="", cwd=None, env=None, timeout=TEST_TIMEOUT):
    proc = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=cwd,
        env=env_for(env),
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(
            input=input_data if isinstance(input_data, str) else json.dumps(input_data, ensure_ascii=False),
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        try:
            import signal
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        stdout, stderr = proc.communicate()
        return False, "Превышено время выполнения теста (2 секунды).", True
    output = (stdout or "")[:MAX_OUTPUT]
    if proc.returncode != 0:
        error = (stderr or f"Процесс завершился с кодом {proc.returncode}")[:MAX_OUTPUT]
        return False, output or error, False
    return True, output, False


def b64_payload(value):
    return base64.b64encode(json.dumps(value, ensure_ascii=False).encode("utf-8")).decode("ascii")


def cpp_type(value):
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


def rust_type(value):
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


# Минимальный JSON на чистом Rust: в песочнице отключена сеть, поэтому обвязка
# не может тянуть serde/serde_json — нужен самодостаточный парсер и сериализатор.
RUST_JSON_RUNTIME = r'''
#[derive(Clone, Debug)]
enum Json { Null, B(bool), I(i64), F(f64), S(String), A(Vec<Json>), O(Vec<(String, Json)>) }

impl Json {
    fn as_i64(&self) -> i64 { match self { Json::I(v) => *v, Json::F(v) => *v as i64, _ => 0 } }
    fn as_f64(&self) -> f64 { match self { Json::I(v) => *v as f64, Json::F(v) => *v, _ => 0.0 } }
    fn as_bool(&self) -> bool { matches!(self, Json::B(true)) }
    fn as_string(&self) -> String { match self { Json::S(s) => s.clone(), _ => String::new() } }
    fn array_of<T>(&self, f: impl Fn(&Json) -> T) -> Vec<T> {
        match self { Json::A(items) => items.iter().map(f).collect(), _ => Vec::new() }
    }
    fn dump(&self) -> String {
        match self {
            Json::Null => "null".to_string(),
            Json::B(v) => v.to_string(),
            Json::I(v) => v.to_string(),
            Json::F(v) => format!("{:?}", v),
            Json::S(s) => format!("\"{}\"", s.replace('\\', "\\\\").replace('"', "\\\"")),
            Json::A(items) => {
                let parts: Vec<String> = items.iter().map(|v| v.dump()).collect();
                format!("[{}]", parts.join(","))
            }
            Json::O(entries) => {
                let parts: Vec<String> = entries.iter().map(|(k, v)| format!("\"{}\":{}", k, v.dump())).collect();
                format!("{{{}}}", parts.join(","))
            }
        }
    }
}

impl From<i64> for Json { fn from(v: i64) -> Json { Json::I(v) } }
impl From<i32> for Json { fn from(v: i32) -> Json { Json::I(v as i64) } }
impl From<u32> for Json { fn from(v: u32) -> Json { Json::I(v as i64) } }
impl From<usize> for Json { fn from(v: usize) -> Json { Json::I(v as i64) } }
impl From<f64> for Json { fn from(v: f64) -> Json { Json::F(v) } }
impl From<f32> for Json { fn from(v: f32) -> Json { Json::F(v as f64) } }
impl From<bool> for Json { fn from(v: bool) -> Json { Json::B(v) } }
impl From<String> for Json { fn from(v: String) -> Json { Json::S(v) } }
impl From<&str> for Json { fn from(v: &str) -> Json { Json::S(v.to_string()) } }
impl<T: Into<Json>> From<Vec<T>> for Json { fn from(v: Vec<T>) -> Json { Json::A(v.into_iter().map(Into::into).collect()) } }

fn arg_at(args: &Json, i: usize) -> &Json {
    match args { Json::A(items) => items.get(i).unwrap_or(&Json::Null), _ => &Json::Null }
}

fn skip_ws(b: &[char], pos: &mut usize) { while *pos < b.len() && b[*pos].is_whitespace() { *pos += 1; } }

fn parse_value(b: &[char], pos: &mut usize) -> Json {
    skip_ws(b, pos);
    if *pos >= b.len() { return Json::Null; }
    match b[*pos] {
        'n' => { *pos += 4; Json::Null }
        't' => { *pos += 4; Json::B(true) }
        'f' => { *pos += 5; Json::B(false) }
        '"' => Json::S(parse_string(b, pos)),
        '[' => {
            *pos += 1;
            let mut items = Vec::new();
            skip_ws(b, pos);
            if *pos < b.len() && b[*pos] == ']' { *pos += 1; return Json::A(items); }
            loop {
                items.push(parse_value(b, pos));
                skip_ws(b, pos);
                if *pos < b.len() && b[*pos] == ',' { *pos += 1; continue; }
                if *pos < b.len() && b[*pos] == ']' { *pos += 1; }
                break;
            }
            Json::A(items)
        }
        '{' => {
            *pos += 1;
            let mut entries = Vec::new();
            skip_ws(b, pos);
            if *pos < b.len() && b[*pos] == '}' { *pos += 1; return Json::O(entries); }
            loop {
                skip_ws(b, pos);
                let key = if *pos < b.len() && b[*pos] == '"' { parse_string(b, pos) } else { String::new() };
                skip_ws(b, pos);
                if *pos < b.len() && b[*pos] == ':' { *pos += 1; }
                entries.push((key, parse_value(b, pos)));
                skip_ws(b, pos);
                if *pos < b.len() && b[*pos] == ',' { *pos += 1; continue; }
                if *pos < b.len() && b[*pos] == '}' { *pos += 1; }
                break;
            }
            Json::O(entries)
        }
        _ => parse_number(b, pos),
    }
}

fn parse_json(input: &str) -> Json { parse_value(&input.chars().collect::<Vec<char>>(), &mut 0usize) }

fn parse_string(b: &[char], pos: &mut usize) -> String {
    let mut out = String::new();
    if *pos >= b.len() || b[*pos] != '"' { return out; }
    *pos += 1;
    while *pos < b.len() {
        let c = b[*pos];
        if c == '"' { *pos += 1; break; }
        if c == '\\' && *pos + 1 < b.len() {
            *pos += 1;
            match b[*pos] {
                'n' => out.push('\n'),
                't' => out.push('\t'),
                'r' => out.push('\r'),
                'u' => {
                    let end = (*pos + 5).min(b.len());
                    let hex: String = b[*pos + 1..end].iter().collect();
                    if let Some(ch) = u32::from_str_radix(&hex, 16).ok().and_then(char::from_u32) {
                        out.push(ch);
                        *pos += 4;
                    }
                }
                other => out.push(other),
            }
            *pos += 1;
            continue;
        }
        out.push(c);
        *pos += 1;
    }
    out
}

fn parse_number(b: &[char], pos: &mut usize) -> Json {
    let start = *pos;
    if *pos < b.len() && b[*pos] == '-' { *pos += 1; }
    let mut is_float = false;
    while *pos < b.len() {
        match b[*pos] {
            '0'..='9' => *pos += 1,
            '.' | 'e' | 'E' | '-' | '+' => { is_float = true; *pos += 1; }
            _ => break,
        }
    }
    let text: String = b[start..*pos].iter().collect();
    if is_float {
        text.parse::<f64>().map(Json::F).unwrap_or(Json::Null)
    } else {
        text.parse::<i64>().map(Json::I).or_else(|_| text.parse::<f64>().map(Json::F)).unwrap_or(Json::Null)
    }
}
'''


def compile_submission(payload, root):
    language = payload["language"]
    code = payload["code"]
    mode = payload["execution_mode"]
    root = Path(root)
    if language in ("python", "javascript"):
        suffix = ".py" if language == "python" else ".js"
        path = root / ("solution" + suffix)
        path.write_text(code, encoding="utf-8")
        return {"kind": "interpreted", "path": str(path)}

    if language == "java":
        if mode == "program":
            source = code
            filename = root / "Main.java"
            runner_class = "Main"
        else:
            if not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", payload.get("function_name", "")):
                raise RuntimeError("Имя функции должно быть допустимым идентификатором Java.")
            source = r'''import com.google.gson.*;
import java.lang.reflect.*;
''' + code + r'''

class __Runner {
  public static void main(String[] ignored) throws Exception {
    JsonArray args = JsonParser.parseString(System.getenv("ARGS_JSON")).getAsJsonArray();
    Class<?> target = Class.forName("Solution");
    Method chosen = null;
    for (Method m : target.getDeclaredMethods()) {
      if (m.getName().equals(System.getenv("FUNCTION_NAME")) && m.getParameterCount() == args.size()) { chosen = m; break; }
    }
    if (chosen == null) throw new IllegalArgumentException("Не найдена функция или метод с указанным именем и количеством аргументов.");
    chosen.setAccessible(true);
    Object instance = Modifier.isStatic(chosen.getModifiers()) ? null : target.getDeclaredConstructor().newInstance();
    Gson gson = new Gson(); Object[] values = new Object[args.size()];
    for (int i=0; i<values.length; i++) values[i] = gson.fromJson(args.get(i), chosen.getParameterTypes()[i]);
    Object result;
    try { result = chosen.invoke(instance, values); }
    catch (InvocationTargetException ex) { Throwable cause = ex.getCause(); if (cause instanceof Exception) throw (Exception)cause; throw ex; }
    System.out.print(gson.toJson(result));
  }
}
'''
            filename = root / "Solution.java"
            runner_class = "__Runner"
        filename.write_text(source, encoding="utf-8")
        ok, output, timed_out = run_process(
            ["javac", "-encoding", "UTF-8", "-cp", "/usr/share/java/gson.jar", str(filename)],
            cwd=root, timeout=COMPILE_TIMEOUT,
        )
        if not ok:
            raise RuntimeError(("Компиляция Java превысила лимит времени." if timed_out else "Ошибка компиляции Java:\n" + output)[:MAX_OUTPUT])
        return {"kind": "java", "root": str(root), "runner": runner_class}

    if language == "csharp":
        if mode == "program":
            source = code
        else:
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", payload.get("function_name", "")):
                raise RuntimeError("Имя функции должно быть допустимым идентификатором C#.")
            source = r'''using System;
using System.Linq;
using System.Reflection;
using System.Text.Json;
''' + code + r'''
class __Runner {
  static void Main() {
    using var doc = JsonDocument.Parse(Environment.GetEnvironmentVariable("ARGS_JSON") ?? "[]");
    var args = doc.RootElement.EnumerateArray().ToArray();
    var studentAssembly = typeof(__Runner).Assembly;
    var method = studentAssembly.GetTypes().Where(t => t != typeof(__Runner))
      .SelectMany(t => t.GetMethods(BindingFlags.Public|BindingFlags.NonPublic|BindingFlags.Static|BindingFlags.Instance|BindingFlags.DeclaredOnly).Select(m => new { Type=t, Method=m }))
      .FirstOrDefault(x => x.Method.Name == Environment.GetEnvironmentVariable("FUNCTION_NAME") && x.Method.GetParameters().Length == args.Length);
    if (method == null) throw new InvalidOperationException("Не найдена функция или метод с указанным именем и количеством аргументов.");
    var parameters = method.Method.GetParameters(); var values = new object[args.Length];
    for (int i=0; i<values.Length; i++) values[i] = JsonSerializer.Deserialize(args[i].GetRawText(), parameters[i].ParameterType);
    object instance = method.Method.IsStatic ? null : Activator.CreateInstance(method.Type);
    var result = method.Method.Invoke(instance, values);
    Console.Write(JsonSerializer.Serialize(result));
  }
}
'''
        (root / "Program.cs").write_text(source, encoding="utf-8")
        (root / "Solution.csproj").write_text('''<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><OutputType>Exe</OutputType><TargetFramework>net8.0</TargetFramework><ImplicitUsings>enable</ImplicitUsings><Nullable>disable</Nullable><RestoreIgnoreFailedSources>true</RestoreIgnoreFailedSources></PropertyGroup></Project>''', encoding="utf-8")
        (root / "NuGet.Config").write_text('''<?xml version="1.0" encoding="utf-8"?><configuration><packageSources><clear /></packageSources></configuration>''', encoding="utf-8")
        ok, output, timed_out = run_process(
            ["dotnet", "build", "Solution.csproj", "--configfile", "NuGet.Config", "--nologo", "--verbosity", "quiet"],
            cwd=root, timeout=COMPILE_TIMEOUT,
        )
        if not ok:
            raise RuntimeError(("Компиляция C# превысила лимит времени." if timed_out else "Ошибка компиляции C#:\n" + output)[:MAX_OUTPUT])
        return {"kind": "csharp", "dll": str(root / "bin/Debug/net8.0/Solution.dll"), "root": str(root)}

    if language == "cpp":
        if mode == "program":
            source = code
        else:
            function_name = payload.get("function_name", "")
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", function_name):
                raise RuntimeError("Имя функции должно быть допустимым идентификатором C++.")
            cases = payload.get("tests") or []
            sample_args = cases[0].get("input_data", []) if cases else []
            if not isinstance(sample_args, list):
                raise RuntimeError("Для C++ в режиме функции args должен быть JSON-массив.")
            types = [cpp_type(arg) for arg in sample_args]
            call_args = ", ".join(f"args.at({i}).get<{typ}>()" for i, typ in enumerate(types))
            source = r'''#include <bits/stdc++.h>
#include <nlohmann/json.hpp>
using nlohmann::json;
''' + code + f'''
int main() {{
  try {{
    auto args = json::parse(std::getenv("ARGS_JSON") ? std::getenv("ARGS_JSON") : "[]");
    auto result = {function_name}({call_args});
    std::cout << json(result).dump();
  }} catch (const std::exception& e) {{ std::cerr << e.what(); return 2; }}
}}
'''
        source_path = root / "solution.cpp"
        binary = root / "solution"
        source_path.write_text(source, encoding="utf-8")
        ok, output, timed_out = run_process(
            ["g++", "-std=c++17", "-O2", "-pipe", str(source_path), "-o", str(binary)],
            cwd=root, timeout=COMPILE_TIMEOUT,
        )
        if not ok:
            raise RuntimeError(("Компиляция C++ превысила лимит времени." if timed_out else "Ошибка компиляции C++:\n" + output)[:MAX_OUTPUT])
        return {"kind": "cpp", "binary": str(binary), "root": str(root)}

    if language == "rust":
        if mode == "program":
            source = code
        else:
            function_name = payload.get("function_name", "")
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", function_name):
                raise RuntimeError("Имя функции должно быть допустимым идентификатором Rust.")
            cases = payload.get("tests") or []
            sample_args = cases[0].get("input_data", []) if cases else []
            if not isinstance(sample_args, list):
                raise RuntimeError("Для Rust в режиме функции args должен быть JSON-массив.")
            types = [rust_type(arg) for arg in sample_args]
            call_args = ", ".join(rust_conv(f"arg_at(&args, {i})", typ) for i, typ in enumerate(types))
            source = (
                RUST_JSON_RUNTIME
                + "\n// ----- код ученика -----\n"
                + code
                + "\n// ----- проверяющая обвязка -----\n"
                + "fn main() {\n"
                + '    let args_raw = std::env::var("ARGS_JSON").unwrap_or_else(|_| "[]".to_string());\n'
                + "    let args = parse_json(&args_raw);\n"
                + f"    let result = {function_name}({call_args});\n"
                + '    println!("{}", Json::from(result).dump());\n'
                + "}\n"
            )
        source_path = root / "solution.rs"
        binary = root / "solution"
        source_path.write_text(source, encoding="utf-8")
        ok, output, timed_out = run_process(
            ["rustc", "--edition", "2021", "-O", str(source_path), "-o", str(binary)],
            cwd=root, timeout=COMPILE_TIMEOUT,
        )
        if not ok:
            raise RuntimeError(("Компиляция Rust превысила лимит времени." if timed_out else "Ошибка компиляции Rust:\n" + output)[:MAX_OUTPUT])
        return {"kind": "rust", "binary": str(binary), "root": str(root)}

    raise RuntimeError("Выбран неподдерживаемый язык.")


def execute_test(payload, compiled, test, test_index):
    language = payload["language"]
    mode = payload["execution_mode"]
    input_data = test.get("input_data", "" if mode == "program" else [])
    with tempfile.TemporaryDirectory(prefix=f"test-{test_index}-", dir="/tmp") as test_dir:
        env = {}
        if mode == "program":
            if language == "python":
                command = [sys.executable, "-I", compiled["path"]]
            elif language == "javascript":
                command = ["node", compiled["path"]]
            elif language == "java":
                command = ["java", "-cp", f"{compiled['root']}:/usr/share/java/gson.jar", compiled["runner"]]
            elif language == "csharp":
                command = ["dotnet", compiled["dll"]]
            else:
                command = [compiled["binary"]]
            ok, output, timeout = run_process(command, input_data=input_data, cwd=test_dir, timeout=TEST_TIMEOUT)
            if timeout:
                return {"output": output, "runtime_error": True, "timed_out": True}
            if not ok:
                return {"output": output, "runtime_error": True}
            return {"output": output.strip(), "runtime_error": False}

        args = input_data if isinstance(input_data, list) else [input_data]
        if language in ("python", "javascript"):
            function_payload = {"code": payload["code"], "function_name": payload["function_name"], "input_data": args}
            env["PAYLOAD_B64"] = b64_payload(function_payload)
            if language == "python":
                wrapper = r'''import base64, contextlib, io, json, os
p=json.loads(base64.b64decode(os.environ["PAYLOAD_B64"]).decode("utf-8")); ns={"__name__":"__student_solution__"}
with contextlib.redirect_stdout(io.StringIO()):
 exec(compile(p["code"], "<student-code>", "exec"), ns, ns)
 fn=ns.get(p["function_name"])
 if not callable(fn): raise ValueError("Не найдена функция " + repr(p["function_name"]))
 result=fn(*(p["input_data"] if isinstance(p["input_data"],list) else [p["input_data"]]))
print(json.dumps(result, ensure_ascii=False, separators=(",",":")))
'''
                wrapper_path = Path(test_dir) / "invoke.py"
                wrapper_path.write_text(wrapper, encoding="utf-8")
                command = [sys.executable, "-I", str(wrapper_path)]
            else:
                wrapper = r'''const fs=require("fs"),vm=require("vm");const p=JSON.parse(Buffer.from(process.env.PAYLOAD_B64,"base64").toString("utf8"));
const s={module:{exports:{}},console:{log(){},error(){},warn(){}},JSON,Math,Number,String,Boolean,Array,Object,Map,Set,Date,RegExp};s.exports=s.module.exports;vm.createContext(s,{codeGeneration:{strings:false,wasm:false}});vm.runInContext(p.code,s,{timeout:1000,filename:"solution.js"});let f=s[p.function_name]||s.module.exports[p.function_name]||s.module.exports;if(f&&typeof f==="object"&&typeof f.default==="function")f=f.default;if(typeof f!=="function")throw new Error("Не найдена функция "+p.function_name);const r=f(...(Array.isArray(p.input_data)?p.input_data:[p.input_data]));process.stdout.write(JSON.stringify(r));
'''
                wrapper_path = Path(test_dir) / "invoke.js"
                wrapper_path.write_text(wrapper, encoding="utf-8")
                command = ["node", "--max-old-space-size=64", str(wrapper_path)]
        elif language == "java":
            env.update({"ARGS_JSON": json.dumps(args, ensure_ascii=False), "FUNCTION_NAME": payload["function_name"]})
            command = ["java", "-cp", f"{compiled['root']}:/usr/share/java/gson.jar", "__Runner"]
        elif language == "csharp":
            env.update({"ARGS_JSON": json.dumps(args, ensure_ascii=False), "FUNCTION_NAME": payload["function_name"]})
            command = ["dotnet", compiled["dll"]]
        else:
            env["ARGS_JSON"] = json.dumps(args, ensure_ascii=False, separators=(",", ":"))
            command = [compiled["binary"]]
        ok, output, timeout = run_process(command, cwd=test_dir, env=env, timeout=TEST_TIMEOUT)
        if timeout:
            return {"output": output, "runtime_error": True, "timed_out": True}
        if not ok:
            return {"output": output, "runtime_error": True}
        try:
            return {"output": json.loads(output), "runtime_error": False}
        except json.JSONDecodeError:
            return {"output": "Функция вернула значение, которое не удалось сериализовать в JSON.", "runtime_error": True}


def main():
    payload = json.loads(base64.b64decode(os.environ["PAYLOAD_B64"]).decode("utf-8"))
    tests = payload.get("tests") or []
    started = time.monotonic()
    try:
        if payload.get("language") not in SUPPORTED:
            raise RuntimeError("Выбран неподдерживаемый язык.")
        if not tests:
            raise RuntimeError("Для задачи не настроены тесты.")
        with tempfile.TemporaryDirectory(prefix="submission-", dir="/tmp") as build_dir:
            compiled = compile_submission(payload, build_dir)
            results = []
            for index, test in enumerate(tests, start=1):
                try:
                    result = execute_test(payload, compiled, test, index)
                except BaseException as exc:
                    result = {"output": f"Ошибка выполнения: {str(exc)[:1000]}", "runtime_error": True}
                result["expected"] = test.get("expected_value")
                results.append(result)
        print(json.dumps({"results": results, "duration_ms": round((time.monotonic() - started) * 1000)}, ensure_ascii=False, separators=(",", ":")))
    except subprocess.TimeoutExpired:
        print(json.dumps({"results": [{"output": "Превышено время выполнения теста (2 секунды).", "runtime_error": True, "expected": test.get("expected_value")} for test in tests], "duration_ms": round((time.monotonic() - started) * 1000)}, ensure_ascii=False))
    except BaseException as exc:
        message = str(exc)[:MAX_OUTPUT]
        print(json.dumps({"results": [{"output": message, "runtime_error": True, "expected": test.get("expected_value")} for test in tests], "duration_ms": round((time.monotonic() - started) * 1000)}, ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
