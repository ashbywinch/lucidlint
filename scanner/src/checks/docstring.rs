//! `restating-docstring`: a docstring whose words all appear in the body —
//! the prose adds nothing the code does not already say.
//! `displaced-docstring`: the owner has no docstring, and the string that
//! reads like one sits below its first statement, so Python discards it.

use std::collections::HashSet;

use ruff_python_ast::{Expr, Stmt};

use crate::{finding::Finding, source::Source, ScanState};

/// `restating-docstring`: the rule object. Its methods read one docstring; the evidence and the message live together.
/// The word length that counts as content ("the", "and" are not), the word
/// count that makes a docstring worth comparing, and the share of the body
/// tokens it must cover before it merely restates the code.
const WORD_LEN_MIN: usize = 3;
const WORDS_MIN: usize = 5;
const COVERAGE_MIN: f64 = 0.9;

pub struct Docstring;

/// Docstring content words that add nothing the body does not already say
/// (review-log §11.5: "the heaviest comment load restated the body"). A
/// docstring whose content words all appear in the body's own tokens is
/// comment noise — name the concept instead.
const DOCSTRING_STOPWORDS: &[&str] = &[
    "the", "a", "an", "and", "or", "of", "to", "in", "for", "on", "with", "its", "it", "is", "are", "be", "was",
    "were", "this", "that", "these", "those", "from", "as", "at", "by", "into", "over", "under", "when", "while", "if",
    "not", "no", "any", "all", "each", "their", "his", "her", "we", "you", "they",
    // modals are prose structure, never code: "must be consistent with" —
    // the content words are the identifiers the body already names
    "must", "will", "should", "would", "can", "could", "may", "might", "shall",
];

impl Docstring {
    fn docstring_content_words(doc: &str) -> Vec<String> {
        doc.split(|c: char| !c.is_alphanumeric())
            .filter(|w| w.len() >= WORD_LEN_MIN && !DOCSTRING_STOPWORDS.contains(w))
            .map(|w| w.to_lowercase())
            .collect()
    }

    /// The body's identifier/string tokens — what a docstring word must cover to
    /// count as "already said".
    fn body_tokens(body: &[Stmt]) -> HashSet<String> {
        use ruff_python_ast::visitor::source_order::{walk_stmt, SourceOrderVisitor};
        struct Tokens(HashSet<String>);
        impl<'a> SourceOrderVisitor<'a> for Tokens {
            fn visit_expr(&mut self, e: &'a Expr) {
                match e {
                    Expr::Name(n) => {
                        self.0.insert(n.id.to_lowercase());
                    }
                    Expr::Attribute(a) => {
                        self.0.insert(a.attr.to_lowercase());
                    }
                    Expr::StringLiteral(l) => {
                        self.0.insert(l.value.to_str().to_lowercase());
                    }
                    _ => {}
                }
                walk_stmt_tokens(self, e);
            }
            fn visit_keyword(&mut self, k: &'a ruff_python_ast::Keyword) {
                if let Some(arg) = &k.arg {
                    self.0.insert(arg.to_lowercase());
                }
                ruff_python_ast::visitor::source_order::walk_keyword(self, k);
            }
        }
        fn walk_stmt_tokens<'a, V: SourceOrderVisitor<'a>>(v: &mut V, e: &'a Expr) {
            ruff_python_ast::visitor::source_order::walk_expr(v, e);
        }
        let mut t = Tokens(HashSet::new());
        for s in body {
            walk_stmt(&mut t, s);
        }
        t.0
    }

    /// A module-scope def/class whose docstring restates its own body (warn).
    pub fn findings(state: &mut ScanState, module_body: &[Stmt]) {
        for s in module_body {
            let body: &[Stmt] = match s {
                Stmt::FunctionDef(f) => &f.body,
                Stmt::ClassDef(c) => &c.body,
                _ => continue,
            };
            let Some(Stmt::Expr(e)) = body.first() else { continue };
            let Expr::StringLiteral(lit) = e.value.as_ref() else {
                continue;
            };
            let doc = lit.value.to_str();
            let words = Self::docstring_content_words(doc);
            if words.len() < WORDS_MIN {
                continue; // short docstrings carry the name; not noise
            }
            let tokens = Self::body_tokens(&body[1..]);
            let covered = words.iter().filter(|w| tokens.contains(w.as_str())).count();
            if covered as f64 / words.len() as f64 >= COVERAGE_MIN {
                let line = Source::stmt_line(state.source, s);
                state.findings.push(Finding { logical_start: None, seam_members: Vec::new(), col: 0,
                                file: state.file.to_string(),
                                line,
                                function: String::new(),
                                kind: "restating-docstring".into(),
                                severity: "warn".into(),
                                message: format!(
                                    "docstring restates the body — {covered}/{} content words appear in the code; name the concept instead — fix: restating-docstring",
                                    words.len()
                                ), });
            }
        }
    }

    /// `displaced-docstring` (warn): a module, class or function whose body
    /// opens with something other than a string while a bare string sits below
    /// the first statement. Python assigns a docstring only from the FIRST
    /// statement, so the words are discarded and `__doc__` is None — the
    /// source reads as documented while the contract is gone.
    ///
    /// The position has one intended use: Sphinx's attribute docstring, a
    /// string directly after the attribute it documents. At module and class
    /// level the body's own docstring marks that intent (the body is skipped
    /// when it opens with one); in a function the documented attribute is
    /// `self.<name>`, so a string directly after such an assignment is that
    /// form. Everything else is a displaced docstring the reader can move.
    pub fn displaced(state: &mut ScanState, module_body: &[Stmt]) {
        use ruff_python_ast::visitor::source_order::{walk_stmt, SourceOrderVisitor};
        struct Bodies<'a>(Vec<(&'a [Stmt], BodyOwner<'a>)>);
        impl<'a> SourceOrderVisitor<'a> for Bodies<'a> {
            fn visit_stmt(&mut self, s: &'a Stmt) {
                match s {
                    Stmt::ClassDef(c) => self.0.push((&c.body, BodyOwner::Class(c.name.as_str()))),
                    Stmt::FunctionDef(f) => self.0.push((&f.body, BodyOwner::Function(f.name.as_str()))),
                    _ => {}
                }
                walk_stmt(self, s);
            }
        }
        let mut bodies = Bodies(Vec::new());
        for s in module_body {
            // walk_stmt visits DESCENDANTS only — the top-level def/class is
            // invisible to visit_stmt, so collect it explicitly (nested ones
            // fire via the descent)
            match s {
                Stmt::ClassDef(c) => bodies.0.push((&c.body, BodyOwner::Class(c.name.as_str()))),
                Stmt::FunctionDef(f) => bodies.0.push((&f.body, BodyOwner::Function(f.name.as_str()))),
                _ => {}
            }
            walk_stmt(&mut bodies, s);
        }
        Self::displaced_in(state, module_body, BodyOwner::Module);
        for (body, owner) in bodies.0 {
            Self::displaced_in(state, body, owner);
        }
    }

    /// The bare strings a body holds below its first statement, when the body
    /// opens with something other than a string.
    fn displaced_in(state: &mut ScanState, body: &[Stmt], owner: BodyOwner<'_>) {
        let opens_with_string = matches!(
            body.first(),
            Some(Stmt::Expr(e)) if matches!(e.value.as_ref(), Expr::StringLiteral(_))
        );
        if opens_with_string {
            return;
        }
        let (subject, owner_noun, first_line) = match owner {
            BodyOwner::Module => (format!("module '{}'", state.file), "module", "file"),
            BodyOwner::Class(name) => (format!("class '{name}'"), "class", "class body"),
            BodyOwner::Function(name) => (format!("function '{name}'"), "function", "function body"),
        };
        for (index, statement) in body.iter().enumerate().skip(1) {
            let Stmt::Expr(expr) = statement else { continue };
            if !matches!(expr.value.as_ref(), Expr::StringLiteral(_)) {
                continue;
            }
            let previous = &body[index - 1];
            // a constructor's `self.x = ...` followed by a string is Sphinx's
            // attribute docstring — the field's documentation, not a lost
            // function docstring
            if owner.is_function() && Self::assigns_self_attribute(previous) {
                continue;
            }
            let documents_member = owner.is_module_or_class()
                && matches!(previous, Stmt::Assign(_) | Stmt::AnnAssign(_) | Stmt::TypeAlias(_));
            let decision = if documents_member {
                format!(
                    "If the string states what the {owner_noun} is, move it to the first line of the {first_line}. \
                     If it documents the member above it, add the {owner_noun}'s own docstring above that member."
                )
            } else {
                format!(
                    "Move the string to the first line of the {first_line}, or delete it if it is not the {owner_noun}'s contract."
                )
            };
            let message = format!(
                "{subject} has no docstring; the string below the first statement is not one, \
                 so Python discards it. {decision}"
            );
            let line = Source::stmt_line(state.source, statement);
            state.findings.push(Finding {
                logical_start: None,
                seam_members: Vec::new(),
                col: 0,
                file: state.file.to_string(),
                line,
                function: owner.name().to_string(),
                kind: "displaced-docstring".into(),
                severity: "warn".into(),
                message,
            });
        }
    }

    /// Whether a statement binds `self.<attribute>` — the field a following
    /// string documents in Sphinx's attribute-docstring form.
    fn assigns_self_attribute(statement: &Stmt) -> bool {
        let targets: Vec<&Expr> = match statement {
            Stmt::Assign(assign) => assign.targets.iter().collect(),
            Stmt::AnnAssign(assign) => vec![assign.target.as_ref()],
            _ => Vec::new(),
        };
        targets.into_iter().any(|target| {
            matches!(
                target,
                Expr::Attribute(attribute)
                    if matches!(attribute.value.as_ref(), Expr::Name(name) if name.id == "self")
            )
        })
    }
}

/// The body a string belongs to, for the message's referent and its noun.
enum BodyOwner<'a> {
    Module,
    Class(&'a str),
    Function(&'a str),
}

impl BodyOwner<'_> {
    /// The name consumers filter on: the class or function, empty at module
    /// scope (the file is the location then).
    fn name(&self) -> &str {
        match self {
            BodyOwner::Module => "",
            BodyOwner::Class(name) | BodyOwner::Function(name) => name,
        }
    }

    fn is_function(&self) -> bool {
        matches!(self, BodyOwner::Function(_))
    }

    fn is_module_or_class(&self) -> bool {
        !self.is_function()
    }
}
