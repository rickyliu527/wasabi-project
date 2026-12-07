//! Shared workload implementations. The SAME source is compiled to
//! wasm32-wasip1 (W/S/F groups, run by WasmBox) and to native x86_64
//! (N group, linked into native-server). Every function returns one
//! deterministic output line containing a checksum so that the client
//! can verify correctness against `workloads/golden.json`.
//!
//! Parameter format (stdin for Wasm, JSON "parameter" for both):
//!   whitespace separated `key=value` pairs, e.g. `n=200000 seed=7`.

use std::collections::BTreeMap;
use std::hint::black_box;

pub fn parse_params(s: &str) -> BTreeMap<String, String> {
    s.split_whitespace()
        .filter_map(|kv| kv.split_once('='))
        .map(|(k, v)| (k.to_string(), v.to_string()))
        .collect()
}

fn p_u64(m: &BTreeMap<String, String>, k: &str, d: u64) -> u64 {
    m.get(k).and_then(|v| v.parse().ok()).unwrap_or(d)
}

/// xorshift64* — tiny deterministic PRNG, identical on every target.
pub struct Rng(u64);
impl Rng {
    pub fn new(seed: u64) -> Self {
        Rng(seed.wrapping_mul(0x9E3779B97F4A7C15) | 1)
    }
    pub fn next(&mut self) -> u64 {
        let mut x = self.0;
        x ^= x >> 12;
        x ^= x << 25;
        x ^= x >> 27;
        self.0 = x;
        x.wrapping_mul(0x2545F4914F6CDD1D)
    }
}

/// FNV-1a 64 over bytes (checksum of outputs).
pub fn fnv1a(bytes: &[u8]) -> u64 {
    let mut h: u64 = 0xcbf29ce484222325;
    for b in bytes {
        h ^= *b as u64;
        h = h.wrapping_mul(0x100000001b3);
    }
    h
}

pub fn hello(_p: &BTreeMap<String, String>) -> String {
    "app=hello result=hello-wasabi".to_string()
}

/// CPU: count primes <= n by trial division (memory-light, CPU-bound).
pub fn prime(p: &BTreeMap<String, String>) -> String {
    let n = p_u64(p, "n", 100_000);
    let mut count: u64 = 0;
    let mut sum: u64 = 0;
    let mut i: u64 = 2;
    while i <= n {
        let mut is_p = true;
        let mut d: u64 = 2;
        while d * d <= i {
            if i % d == 0 {
                is_p = false;
                break;
            }
            d += 1;
        }
        if is_p {
            count += 1;
            sum = sum.wrapping_add(i);
        }
        i += 1;
    }
    format!("app=prime n={} count={} checksum={}", n, black_box(count), black_box(sum))
}

/// Memory: allocate `mib` MiB, write every 4 KiB page (so RSS really grows),
/// keep it for `hold_ms`, then read it back. `rounds` repeats the write pass.
pub fn memory(p: &BTreeMap<String, String>) -> String {
    let mib = p_u64(p, "mib", 32) as usize;
    let hold_ms = p_u64(p, "hold_ms", 0);
    let rounds = p_u64(p, "rounds", 1).max(1);
    let seed = p_u64(p, "seed", 1);
    let len = mib * 1024 * 1024;
    let mut buf: Vec<u8> = vec![0u8; len];
    let mut rng = Rng::new(seed);
    for _ in 0..rounds {
        let mut off = 0usize;
        while off < len {
            buf[off] = (rng.next() & 0xff) as u8;
            off += 4096;
        }
    }
    if hold_ms > 0 {
        std::thread::sleep(std::time::Duration::from_millis(hold_ms));
    }
    let mut sum: u64 = 0;
    let mut off = 0usize;
    while off < len {
        sum = sum.wrapping_mul(31).wrapping_add(black_box(buf[off]) as u64);
        off += 4096;
    }
    format!("app=memory mib={} rounds={} checksum={}", mib, rounds, sum)
}

/// Mixed: n x n u32 matrix multiply with wrapping arithmetic.
pub fn matrix(p: &BTreeMap<String, String>) -> String {
    let n = p_u64(p, "n", 64) as usize;
    let seed = p_u64(p, "seed", 1);
    let mut rng = Rng::new(seed);
    let a: Vec<u32> = (0..n * n).map(|_| (rng.next() & 0xffff) as u32).collect();
    let b: Vec<u32> = (0..n * n).map(|_| (rng.next() & 0xffff) as u32).collect();
    let mut c = vec![0u32; n * n];
    for i in 0..n {
        for k in 0..n {
            let aik = a[i * n + k];
            for j in 0..n {
                c[i * n + j] = c[i * n + j].wrapping_add(aik.wrapping_mul(b[k * n + j]));
            }
        }
    }
    let mut sum: u64 = 0;
    for v in &c {
        sum = sum.wrapping_mul(1_000_003).wrapping_add(*v as u64);
    }
    format!("app=matrix n={} checksum={}", n, black_box(sum))
}

#[derive(serde::Serialize, serde::Deserialize)]
struct Rec {
    id: u64,
    user: String,
    category: u32,
    amount: u64,
    tags: Vec<String>,
}

/// Realistic: build `records` JSON records, serialize, parse back, aggregate.
pub fn realistic(p: &BTreeMap<String, String>) -> String {
    let n = p_u64(p, "records", 1000);
    let seed = p_u64(p, "seed", 1);
    let mut rng = Rng::new(seed);
    let recs: Vec<Rec> = (0..n)
        .map(|i| Rec {
            id: i,
            user: format!("user-{:08x}", rng.next() & 0xffff_ffff),
            category: (rng.next() % 16) as u32,
            amount: rng.next() % 100_000,
            tags: (0..(rng.next() % 4)).map(|t| format!("t{}", t)).collect(),
        })
        .collect();
    let text = serde_json::to_string(&recs).expect("serialize");
    let parsed: Vec<Rec> = serde_json::from_str(&text).expect("parse");
    let mut per_cat = [0u64; 16];
    for r in &parsed {
        per_cat[r.category as usize] = per_cat[r.category as usize].wrapping_add(r.amount);
    }
    let total: u64 = per_cat.iter().fold(0u64, |a, b| a.wrapping_add(*b));
    format!(
        "app=realistic records={} bytes={} total={} checksum={}",
        n,
        text.len(),
        total,
        fnv1a(text.as_bytes())
    )
}

pub fn dispatch(kind: &str, param: &str) -> Option<String> {
    let p = parse_params(param);
    Some(match kind {
        "hello" => hello(&p),
        "prime" => prime(&p),
        "memory" => memory(&p),
        "matrix" => matrix(&p),
        "realistic" => realistic(&p),
        _ => return None,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn prime_small() {
        let p = parse_params("n=30");
        assert_eq!(prime(&p), "app=prime n=30 count=10 checksum=129");
    }
    #[test]
    fn deterministic() {
        for k in ["hello", "prime", "memory", "matrix", "realistic"] {
            let a = dispatch(k, "n=500 mib=1 records=50 seed=3").unwrap();
            let b = dispatch(k, "n=500 mib=1 records=50 seed=3").unwrap();
            assert_eq!(a, b);
        }
    }
}
