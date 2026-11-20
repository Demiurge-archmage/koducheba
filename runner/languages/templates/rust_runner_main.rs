
// ----- проверяющая обвязка -----
fn main() {
    let args_raw = std::env::var("ARGS_JSON").unwrap_or_else(|_| "[]".to_string());
    let args = parse_json(&args_raw);
    let result = __FUNCTION_NAME__(__CALL_ARGS__);
    println!("{}", Json::from(result).dump());
}
