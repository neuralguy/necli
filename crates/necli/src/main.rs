use necli::{bootstrap::terminal_entry::NativeComposition, runtime};

fn main() {
    let code = runtime::main(&NativeComposition);
    std::process::exit(code);
}
