//! WasmBox entrypoint for `memory`: parameter on stdin, result on stdout.
use std::io::Read;
fn main() {
    let mut s = String::new();
    let _ = std::io::stdin().read_to_string(&mut s);
    println!("{}", wfuncs::dispatch("memory", s.trim()).expect("known kind"));
}
