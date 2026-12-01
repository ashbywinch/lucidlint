//! `duplicate-block`: the same three-statement block twice in one function —
//! one copy drifts from the other.

use std::collections::BTreeSet;

use ruff_python_ast::{AnyNodeRef, Stmt};
use ruff_text_size::Ranged;

use crate::{finding::Finding, source::Source, ScanState};

use super::{skel_children, Q};

/// An identical statement block (>= 3 statements) appearing twice in one
/// function body — the edit-mistake signature (a replaced loop header leaves
/// the old body in place; the review-log fingerprint work's transcribe-twice
/// class, where every page would be processed and billed twice). warn:
/// repeated identical blocks are provably duplicated work.
const BLOCK_WINDOW: usize = 3;

/// The lines one copy of a block occupies: the first statement's line through
/// the **end** line of the last statement. A statement split over several lines
/// owns all of them, so the copy's end is the end of its last statement — not
/// the line its last statement starts on.
fn block_lines(source: &str, block: &[&Stmt]) -> (usize, usize) {
    let Some(first) = block.first() else {
        return (0, 0);
    };
    let start = Source::stmt_line(source, first);
    let end = block
        .last()
        .map_or(start, |last| Source::line_of(source, last.range().end()));
    (start, end)
}

fn flatten_stmts<'a>(stmts: &'a [Stmt], out: &mut Vec<&'a Stmt>) {
    for s in stmts {
        out.push(s);
        match s {
            Stmt::FunctionDef(_) | Stmt::ClassDef(_) => {}
            Stmt::If(i) => {
                flatten_stmts(&i.body, out);
                for cl in &i.elif_else_clauses {
                    flatten_stmts(&cl.body, out);
                }
            }
            Stmt::While(w) => {
                flatten_stmts(&w.body, out);
                flatten_stmts(&w.orelse, out);
            }
            Stmt::For(fr) => {
                flatten_stmts(&fr.body, out);
                flatten_stmts(&fr.orelse, out);
            }
            Stmt::With(w) => flatten_stmts(&w.body, out),
            Stmt::Try(t) => {
                flatten_stmts(&t.body, out);
                for h in &t.handlers {
                    let ruff_python_ast::ExceptHandler::ExceptHandler(eh) = h;
                    flatten_stmts(&eh.body, out);
                }
                flatten_stmts(&t.orelse, out);
                flatten_stmts(&t.finalbody, out);
            }
            Stmt::Match(m) => {
                for case in &m.cases {
                    flatten_stmts(&case.body, out);
                }
            }
            _ => {}
        }
    }
}

pub fn duplicate_block_findings(state: &mut ScanState, module_body: &[Stmt]) {
    use ruff_python_ast::visitor::source_order::{walk_stmt, SourceOrderVisitor};
    struct Bodies<'a>(Vec<&'a [Stmt]>);
    impl<'a> SourceOrderVisitor<'a> for Bodies<'a> {
        fn visit_stmt(&mut self, s: &'a Stmt) {
            if let Stmt::FunctionDef(f) = s {
                self.0.push(&f.body);
            }
            walk_stmt(self, s);
        }
    }
    let mut b = Bodies(Vec::new());
    for s in module_body {
        // walk_stmt visits DESCENDANTS only — the top-level def is invisible
        // to visit_stmt, so collect it explicitly (nested defs fire via the
        // descent)
        if let Stmt::FunctionDef(f) = s {
            b.0.push(&f.body);
        }
        walk_stmt(&mut b, s);
    }
    for body in &b.0 {
        let mut flat: Vec<&Stmt> = Vec::new();
        flatten_stmts(body, &mut flat);
        if flat.len() < BLOCK_WINDOW * 2 {
            continue;
        }
        // node-index-free structural keys: Stmt's PartialEq includes the
        // parser's AtomicNodeIndex, so two identical statements are never
        // `==` — the skeleton key is the comparison. First-seen map: a
        // window keyed by its joined statements finds its duplicate in O(1)
        // (the naive i/j scan is O(n^2) and a generated 15k-statement
        // function pays real seconds for it).
        let keys: Vec<Vec<String>> = flat.iter().map(|s| stmt_key(s)).collect();
        let mut first_seen: std::collections::HashMap<String, usize> = std::collections::HashMap::new();

        'outer: for j in 0..=keys.len() - BLOCK_WINDOW {
            let mut window = String::new();
            for k in 0..BLOCK_WINDOW {
                for tok in &keys[j + k] {
                    window.push_str(tok);
                    window.push('\u{1}');
                }
            }
            if let Some(&i) = first_seen.get(&window) {
                if i + BLOCK_WINDOW <= j {
                    // the finding anchors the LATER copy; the message names
                    // where the earlier one is, so the reader does not have
                    // to search the function for the twin (#151)
                    let later_lines = block_lines(state.source, &flat[j..j + BLOCK_WINDOW]);
                    let first_lines = block_lines(state.source, &flat[i..i + BLOCK_WINDOW]);
                    let line = later_lines.0;
                    let (first_start, first_end) = first_lines;
                    // "identical" is the statements' own source text: a
                    // renamed or re-typed repeat is not a paste, so the
                    // delete/fix applies only to true copies (review bot).
                    let exact = (0..BLOCK_WINDOW)
                        .all(|k| stmt_text(state.source, flat[i + k]) == stmt_text(state.source, flat[j + k]));
                    // Equal data keys with different text: only the local
                    // names differ — a renamed copy, so keep one. A different
                    // data key: the same operation over a different type or
                    // value, which is the parameterise case (#152 reports
                    // those copies as noise; they are the parameterise case,
                    // so the words name it).
                    let first_data: Vec<Vec<String>> = (0..BLOCK_WINDOW).map(|k| stmt_data_key(flat[i + k])).collect();
                    let later_data: Vec<Vec<String>> = (0..BLOCK_WINDOW).map(|k| stmt_data_key(flat[j + k])).collect();
                    let renamed = !exact && first_data == later_data;
                    let arm = if exact {
                        Arm::Identical
                    } else if renamed {
                        Arm::Renamed
                    } else {
                        Arm::Varies
                    };
                    let message = duplicate_block_message(arm, (first_start, first_end), &first_data, &later_data);
                    state.findings.push(Finding {
                        logical_start: None,
                        seam_members: Vec::new(),
                        col: 0,
                        file: state.file.to_string(),
                        line,
                        function: String::new(),
                        kind: "duplicate-block".into(),
                        severity: "warn".into(),
                        message,
                    });
                    break 'outer;
                }
            } else {
                first_seen.insert(window, j);
            }
        }
    }
}

/// A node-index-free structural key for ONE statement — the same BFS the
/// duplicate skeleton uses, seeded with the statement. Two statements are
/// "identical" for the duplicate-block rule when their keys are equal.
fn stmt_key(s: &Stmt) -> Vec<String> {
    token_key(s, KeyKind::Shape)
}

/// The statement's data key: the structural key with the **attribute names,
/// literals and keyword names** kept, and only local names abstracted. Two
/// blocks with equal data keys make the same operation over the same data;
/// their only difference is how the locals are spelled — a renamed copy, not a
/// parameterisation. A different data key means a different type, field or
/// value, which is the parameterise case (#152).
fn stmt_data_key(s: &Stmt) -> Vec<String> {
    token_key(s, KeyKind::Data)
}

/// Which names a key keeps: the structural shape (everything abstracted) or
/// the data the shape works on (attributes and literal values kept).
#[derive(Clone, Copy)]
enum KeyKind {
    Shape,
    Data,
}

/// One BFS token walk for both keys. `kind` decides whether the values the
/// skeleton normally abstracts (attributes, literals) stay in the key; local
/// `ExprName`s are always abstracted.
fn token_key(s: &Stmt, kind: KeyKind) -> Vec<String> {
    let mut toks: Vec<String> = Vec::new();
    let mut queue: Vec<Q> = vec![Q::N(AnyNodeRef::from(s))];
    let mut i = 0usize;
    while i < queue.len() {
        let node = match &queue[i] {
            Q::N(n) => *n,
            Q::T(t) => {
                toks.push((*t).to_string());
                i += 1;
                continue;
            }
        };
        i += 1;
        toks.push(node_token(node, kind));
        skel_children(node, &mut queue);
    }
    toks
}

/// The token one node contributes: its data value when the key keeps data,
/// else the structural kind.
fn node_token(node: AnyNodeRef, kind: KeyKind) -> String {
    if matches!(kind, KeyKind::Data) {
        if let Some(data) = data_token(node) {
            return data;
        }
    }
    match node {
        AnyNodeRef::ExprName(_) => "N".to_string(),
        AnyNodeRef::ExprStringLiteral(_)
        | AnyNodeRef::ExprBytesLiteral(_)
        | AnyNodeRef::ExprNumberLiteral(_)
        | AnyNodeRef::ExprBooleanLiteral(_)
        | AnyNodeRef::ExprNoneLiteral(_)
        | AnyNodeRef::ExprEllipsisLiteral(_)
        | AnyNodeRef::InterpolatedStringLiteralElement(_) => "C".to_string(),
        AnyNodeRef::Parameter(_) | AnyNodeRef::ParameterWithDefault(_) => "A".to_string(),
        AnyNodeRef::Parameters(_) => "arguments".to_string(),
        AnyNodeRef::ElifElseClause(_) => "If".to_string(),
        AnyNodeRef::InterpolatedElement(_) => "FormattedValue".to_string(),
        _ => format!("{:?}", node.kind()),
    }
}

/// The data a node the structural key abstracts carries: an attribute name, a
/// literal value, an f-string text. None for a node that carries no data.
fn data_token(node: AnyNodeRef) -> Option<String> {
    Some(match node {
        AnyNodeRef::ExprAttribute(a) => format!("attr:{}", a.attr),
        // only a plain-name callee is a type/function the block names; an
        // attribute callee's method name is already the attribute token, and
        // its receiver is a local the key must abstract
        AnyNodeRef::ExprCall(c) => match c.func.as_ref() {
            ruff_python_ast::Expr::Name(n) => format!("call:{}", n.id),
            _ => return None,
        },
        AnyNodeRef::ExprStringLiteral(s) => format!("str:{}", s.value.to_str()),
        AnyNodeRef::ExprBytesLiteral(b) => format!("bytes:{:?}", b.value),
        AnyNodeRef::ExprNumberLiteral(n) => format!("num:{:?}", n.value),
        AnyNodeRef::ExprBooleanLiteral(b) => format!("bool:{}", b.value),
        AnyNodeRef::ExprNoneLiteral(_) => "None".to_string(),
        AnyNodeRef::ExprEllipsisLiteral(_) => "...".to_string(),
        AnyNodeRef::InterpolatedStringLiteralElement(s) => format!("str:{}", s.value.as_ref()),
        _ => return None,
    })
}

/// Which remedy the finding names.
#[derive(Clone, Copy)]
enum Arm {
    Identical,
    Renamed,
    Varies,
}

/// The finding's message: the anchor, the arm, and — for the parameterise
/// arm — the varying type or value.
fn duplicate_block_message(
    arm: Arm,
    first: (usize, usize),
    first_data: &[Vec<String>],
    later_data: &[Vec<String>],
) -> String {
    let (start, end) = first;
    let lead = format!(
        "a {BLOCK_WINDOW}-statement block appears twice in this function — the first copy is at lines {start}-{end}."
    );
    match arm {
        Arm::Identical => format!("{lead} The two blocks are identical: delete one. — fix: duplicate-block"),
        Arm::Renamed => {
            format!("{lead} The two blocks are the same statements with different local names: keep one.")
        }
        Arm::Varies => {
            let (vary, parts) = varying_parts(first_data, later_data);
            let action = match vary {
                Vary::Type => format!(
                    "the type varies ({parts}); consider parameterising the type — a factory, a generic helper, or a TypeVar — instead of repeating the block"
                ),
                Vary::Value => format!(
                    "the value varies ({parts}); consider a table or a helper that takes the varying value as a parameter instead of repeating the block"
                ),
            };
            format!("{lead} The statements repeat the same operation and {action}. If the two have diverged, reconcile them.")
        }
    }
}

/// What the two copies vary by.
#[derive(Clone, Copy, PartialEq)]
enum Vary {
    /// A class-like callee — the construction type is the parameter.
    Type,
    /// An attribute or literal — the selected value is the parameter.
    Value,
}

/// The varying parts, split by what they are: a class-like callee is a **type**;
/// an attribute name or a literal is a **value**. The type wins when both vary
/// (the type is the parameter; the attribute and argument follow it). The two
/// keys come from the same shape, so their tokens align; local names are not in
/// the data key, so a rename never reaches here.
fn varying_parts(first: &[Vec<String>], later: &[Vec<String>]) -> (Vary, String) {
    let mut types: BTreeSet<(String, String)> = BTreeSet::new();
    let mut values: BTreeSet<(String, String, bool)> = BTreeSet::new();
    for (a, b) in first.iter().zip(later) {
        for (x, y) in a.iter().zip(b) {
            if x == y {
                continue;
            }
            let (Some((xk, xv)), Some((yk, yv))) = (data_parts(x), data_parts(y)) else {
                continue;
            };
            if xv.is_empty() || yv.is_empty() {
                continue;
            }
            if xk == "call" && yk == "call" && starts_upper(xv) && starts_upper(yv) {
                types.insert((xv.to_string(), yv.to_string()));
            } else {
                values.insert((xv.to_string(), yv.to_string(), xk == "str"));
            }
        }
    }
    if !types.is_empty() {
        return (Vary::Type, show_types(&types));
    }
    (Vary::Value, show_values(&values))
}

fn starts_upper(s: &str) -> bool {
    s.chars().next().is_some_and(char::is_uppercase)
}

/// The shortest pairs first: a name or a type is short, a help text or a
/// message is long, and the parameter is the former.
fn shortest_first(pairs: &mut [(String, String)]) {
    pairs.sort_by_key(|(a, b)| a.len() + b.len());
}

fn show_types(pairs: &BTreeSet<(String, String)>) -> String {
    let mut ordered: Vec<(String, String)> = pairs.iter().cloned().collect();
    shortest_first(&mut ordered);
    let mut shown: Vec<String> = Vec::new();
    let mut seen: BTreeSet<(String, String)> = BTreeSet::new();
    for (a, b) in ordered {
        if !seen.insert((a.to_lowercase(), b.to_lowercase())) {
            continue;
        }
        shown.push(format!("`{a}` / `{b}`"));
        if shown.len() == 3 {
            break;
        }
    }
    if shown.is_empty() {
        "the type".to_string()
    } else {
        shown.join(", ")
    }
}

fn show_values(pairs: &BTreeSet<(String, String, bool)>) -> String {
    let mut ordered: Vec<(String, String, bool)> = pairs.iter().cloned().collect();
    ordered.sort_by_key(|(a, b, _)| a.len() + b.len());
    let mut shown: Vec<String> = Vec::new();
    let mut seen: BTreeSet<(String, String)> = BTreeSet::new();
    for (a, b, is_string) in ordered {
        if !seen.insert((a.to_lowercase(), b.to_lowercase())) {
            continue;
        }
        shown.push(if is_string {
            format!("\"{a}\" / \"{b}\"")
        } else {
            format!("`{a}` / `{b}`")
        });
        if shown.len() == 3 {
            break;
        }
    }
    if shown.is_empty() {
        "the varying value".to_string()
    } else {
        shown.join(", ")
    }
}

/// The kind and value of a data token, when the token carries one.
fn data_parts(token: &str) -> Option<(&str, &str)> {
    let (kind, value) = token.split_once(':')?;
    matches!(kind, "attr" | "str" | "num" | "bool" | "call" | "bytes").then_some((kind, value))
}

/// The statement's own source text — the "identical" test for the delete
/// remedy. The structural key abstracts names, attributes and literals (that
/// is how a renamed duplicate is found), so it cannot tell a true paste from
/// the same operation over a different field or value; the source text can.
/// The fix directive (libcst `deep_equals`) must attach only to a true paste.
fn stmt_text<'a>(source: &'a str, s: &Stmt) -> &'a str {
    let range = s.range();
    &source[range.start().to_usize()..range.end().to_usize()]
}
