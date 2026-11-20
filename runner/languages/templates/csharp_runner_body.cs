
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
