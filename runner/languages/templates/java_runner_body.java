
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
