int main() {
  try {
    auto args = json::parse(std::getenv("ARGS_JSON") ? std::getenv("ARGS_JSON") : "[]");
    auto result = __FUNCTION_NAME__(__CALL_ARGS__);
    std::cout << json(result).dump();
  } catch (const std::exception& e) { std::cerr << e.what(); return 2; }
}
