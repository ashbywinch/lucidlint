//! `duplicate`: two functions whose structural skeletons match at or above the
//! similarity bar over the same data — a copy-paste fork that one edit can
//! leave behind, or one algorithm with two declared contracts. A pair
//! that declares different return types is not that fork: the copy already
//! changed what its callers receive (#150).

use rayon::prelude::*;

use crate::finding::Finding;
use crate::skeleton::{BigramInterner, Similarity, SkeletonFn};

/// Cross-file copy-paste findings (`_duplicate_actions`).
///
/// Not O(n²): the tolerance guard (`|len_a - len_b| <= max(2, len/5)`) means
/// only skeletons of similar length can ever match, so candidates are
/// bucketed by skeleton length and each one probes only the lengths within
/// its window — near-linear for real repos, and the all-same-length
/// degenerate case is genuinely pairwise (every candidate is a valid peer).
/// `_first_duplicate` semantics are preserved exactly: the earliest LATER
/// candidate (list order) at >= 90% Dice.
///
/// Dice is computed for every pair: a content hash of the unique bigram SET
/// cannot shortcut the decision — equal unique sets with different
/// multiplicities (a repeated bigram) score Dice < 0.9 while hashing equal,
/// and differing sets can still score >= 0.9. The set hash is neither
/// necessary nor sufficient, so it is not a valid collision test
/// (2026-08-17 review-log: set-vs-multiset 100%-similar false positive).
/// The length bucket size for pair comparison, and the Dice similarity at
/// which two skeletons are the same function.
const LENGTH_BUCKET_DIVISOR: usize = 5;
const DICE_MIN: f64 = 0.9;

/// What the two functions share once the shape matches (#150).
#[derive(Clone, Copy)]
enum Shared {
    /// same data, same declared types — one function copied twice
    Copy,
    /// same data, different declared types — one algorithm with two contracts
    Algorithm,
}

/// The data pair: the literals and attribute names the body reads, compared
/// with the same Dice bar as the skeleton. Two readers over different tables
/// share only `execute`/`fetchone`, so their data overlap is far below the bar;
/// a renamed copy keeps its literals and attributes and scores 1.0. Sets are
/// sorted, so the intersection is a binary search.
fn same_data(left: &[String], right: &[String]) -> bool {
    if left.is_empty() && right.is_empty() {
        return true;
    }
    let shared = left.iter().filter(|d| right.binary_search(d).is_ok()).count();
    2.0 * shared as f64 / (left.len() + right.len()) as f64 >= DICE_MIN
}

/// Do the two functions do the same work? Same data is required; the declared
/// types then decide the remedy (#150): one function when they agree, one
/// shared base when they do not. Different data means different work, however
/// alike the statements look — that pair is not a copy.
/// The pair `fr` forms with the later function `later`, when it is a copy or a
/// shared algorithm: containment is not a pair, and different work is not one
/// either. Returns the later index, the shape similarity and the remedy.
fn pair(fr: &SkeletonFn, later: &SkeletonFn, j: usize, sim: f64) -> Option<(usize, f64, Shared)> {
    // a function nested inside another always resembles it: the span contains
    // the other's — containment, not copy-paste (houses: `_fetch` inside
    // `api_fetch`). Line numbers are per file: only a SAME-FILE pair can be
    // nested (two files' copies share the same numbers).
    let one = (fr.line, fr.end_line);
    let two = (later.line, later.end_line);
    let nested = fr.rel == later.rel && ((one.0 <= two.0 && two.1 <= one.1) || (two.0 <= one.0 && one.1 <= two.1));
    if nested {
        return None;
    }
    let shared = shared_work(fr, later)?;
    Some((j, sim, shared))
}

fn shared_work(left: &SkeletonFn, right: &SkeletonFn) -> Option<Shared> {
    if !same_data(&left.data, &right.data) {
        return None;
    }
    if left.returns == right.returns && left.params == right.params {
        Some(Shared::Copy)
    } else {
        Some(Shared::Algorithm)
    }
}

pub fn duplicate_findings(fns: &[SkeletonFn]) -> Vec<Finding> {
    use std::collections::HashMap;
    let mut out = Vec::new();
    let interner = BigramInterner::new(&fns.iter().map(|f| f.skeleton.as_slice()).collect::<Vec<_>>());
    let mut buckets: HashMap<usize, Vec<usize>> = HashMap::new();
    for (i, fr) in fns.iter().enumerate() {
        buckets.entry(fr.skeleton.len()).or_default().push(i);
    }
    let mut len_keys: Vec<usize> = buckets.keys().copied().collect();
    len_keys.sort_unstable();
    let results: Vec<Option<Finding>> = (0..fns.len())
        .into_par_iter()
        .map(|i| {
            let fr = &fns[i];
            let l = fr.skeleton.len();
            let tol = (l / LENGTH_BUCKET_DIVISOR).max(2);
            let lo = l.saturating_sub(tol);
            let hi = l + tol;
            let mut best: Option<(usize, f64, Shared)> = None;
            for &len in len_keys.iter().filter(|&&k| k >= lo && k <= hi) {
                let bucket = &buckets[&len];
                let start = bucket.partition_point(|&j| j <= i);
                for &j in &bucket[start..] {
                    let sim = Similarity::dice_from_bigrams(interner.bigrams_of(i), interner.bigrams_of(j));
                    if sim >= DICE_MIN {
                        let Some(candidate) = pair(fr, &fns[j], j, sim) else {
                            continue;
                        };
                        if best.is_none_or(|(b, _, _)| j < b) {
                            best = Some(candidate);
                        }
                        break; // later members of this bucket are later indices
                    }
                }
            }
            if let Some((j, sim, shared)) = best {
                let dup = &fns[j];
                let message = match shared {
                    Shared::Copy => format!(
                        "function '{}' ({}:{}) is {:.0}% similar to '{}' ({}:{}) — copy-paste; extract the shared logic into one function",
                        dup.name, dup.rel, dup.line, sim * 100.0, fr.name, fr.rel, fr.line
                    ),
                    Shared::Algorithm => format!(
                        "function '{}' ({}:{}) is {:.0}% similar to '{}' ({}:{}) — the same work over the same data, but they declare different types; if one algorithm serves both, move it to one base and let each variant name the type it returns — otherwise reconcile the two contracts",
                        dup.name, dup.rel, dup.line, sim * 100.0, fr.name, fr.rel, fr.line
                    ),
                };
                return Some(Finding {
                    logical_start: None,
                    seam_members: Vec::new(),
                    col: 0,
                    file: dup.rel.clone(),
                    line: dup.line,
                    function: dup.name.clone(),
                    kind: "duplicate".into(),
                    severity: "warn".into(),
                    message,
                });
            }
            None
        })
        .collect();
    out.extend(results.into_iter().flatten());
    out
}
