import base64
import contextlib
import io
import json
import os

p=json.loads(base64.b64decode(os.environ["PAYLOAD_B64"]).decode("utf-8")); ns={"__name__":"__student_solution__"}
with contextlib.redirect_stdout(io.StringIO()):
 exec(compile(p["code"], "<student-code>", "exec"), ns, ns)
 fn=ns.get(p["function_name"])
 if not callable(fn): raise ValueError("Не найдена функция " + repr(p["function_name"]))
 result=fn(*(p["input_data"] if isinstance(p["input_data"],list) else [p["input_data"]]))
print(json.dumps(result, ensure_ascii=False, separators=(",",":")))
