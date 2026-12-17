use necli::{bootstrap::terminal_entry::NativeComposition, runtime};

fn main() {
    let code = runtime::main(&NativeComposition);
    necli::infrastructure::configuration::paths::cleanup_packaged_resources();
    std::process::exit(code);
}
