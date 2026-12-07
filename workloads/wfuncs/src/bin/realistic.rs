//! WasmBox entrypoint for `realistic`: parameter on stdin, result on stdout.
use std::io::Read;
fn main() {
    let mut s = String::new();
    let _ = std::io::stdin().read_to_string(&mut s);
    println!("{}", wfuncs::dispatch("realistic", s.trim()).expect("known kind"));
}
