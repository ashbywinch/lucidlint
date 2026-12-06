//! `long-param-list`: a def with more than five parameters (a leading self/cls
//! excluded) — the signature is doing too much.

use std::collections::HashSet;

use ruff_python_ast::StmtFunctionDef;
use ruff_text_size::Ranged;

use crate::finding::Finding;
use crate::source::Source;
use crate::ScanState;

use super::stub_body::StubBody;

/// The long-parameter-list rule.
/// The parameter count above which a signature is a long-param-list finding.
const LONG_PARAMS_MIN: usize = 5;

/// A decorated signature over the bar. Whether it is a framework entry point
/// (the registrar builds the call, so there is no call site to shorten) or a
/// wrapper the repo calls with its own arguments is the whole repo's answer,
/// not its module's (#174).
#[derive(Clone, Debug)]
pub struct FrameworkSignature {
    pub name: String,
    pub line: usize,
    pub params: usize,
}

pub struct LongParamList;

impl LongParamList {
    /// Report every signature over the bar, and hold the decorated ones for
    /// the repo-wide pass. A trivial stub is exempt: the arity is the
    /// protocol's, and a parameter object would BREAK the override (review:
    /// urllib's redirect_request). An undecorated signature is judged here —
    /// no framework binds it, so its call site is the repo's own and this
    /// file already shows it.
    pub fn collect(state: &mut ScanState, f: &StmtFunctionDef, source: &str) {
        let mut n = f.parameters.posonlyargs.len() + f.parameters.args.len() + f.parameters.kwonlyargs.len();
        if let Some(first) = f.parameters.posonlyargs.first().or_else(|| f.parameters.args.first()) {
            let name = first.parameter.name.as_str();
            if name == "self" || name == "cls" {
                n -= 1;
            }
        }
        if n <= LONG_PARAMS_MIN || StubBody::is_trivial(&f.body) {
            return;
        }
        let name = f.name.to_string();
        let line = Source::line_of(source, f.name.range().start());
        if f.decorator_list.is_empty() {
            let rel = state.file;
            state.findings.push(Self::finding(rel, &name, line, n));
            return;
        }
        state
            .framework_signatures
            .push(FrameworkSignature { name, line, params: n });
    }

    /// The repo-wide arm: a decorated signature no production code references
    /// is a framework entry point — the registrar binds each parameter by name
    /// (a Typer command's `--help` IS the signature), so there is no call site
    /// to shorten. A decorated function the repo calls (`@lru_cache`d
    /// builders, `@classmethod`s) keeps the finding. A production string that
    /// contains the name counts as a reference (`unused`'s rule for the same
    /// pool), so a name reached by dispatch is never called a framework entry
    /// point by absence alone.
    pub fn framework_findings(
        signatures: &[(String, Vec<FrameworkSignature>)],
        referenced: &HashSet<String>,
        strings: &[String],
    ) -> Vec<Finding> {
        let has_call_site = |name: &str| referenced.contains(name) || strings.iter().any(|s| s.contains(name));
        signatures
            .iter()
            .flat_map(|(rel, family)| {
                family
                    .iter()
                    .filter(|signature| has_call_site(&signature.name))
                    .map(move |signature| Self::finding(rel, &signature.name, signature.line, signature.params))
            })
            .collect()
    }

    fn finding(rel: &str, name: &str, line: usize, params: usize) -> Finding {
        Finding {
            logical_start: None,
            seam_members: Vec::new(),
            col: 0,
            file: rel.to_string(),
            line,
            function: name.to_string(),
            kind: "long-param-list".into(),
            severity: "fail".into(),
            message: format!(
                "{params} parameters — the call site cannot see what each value means, and no name says what they are together. Group the parameters that belong together into one object named with a domain noun. — fix: long-param-list --fix-name <Options>"
            ),
        }
    }
}
