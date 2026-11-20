// Минимальный JSON на чистом Rust: в песочнице отключена сеть, поэтому обвязка
// не может тянуть serde/serde_json — нужен самодостаточный парсер и сериализатор.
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
