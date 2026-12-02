fn reads_target(xs: &[u32]) -> Vec<u32> {
    let mut out = Vec::new();
    for _ in xs {
        out.push(out.len() as u32);
    }
    out
}
