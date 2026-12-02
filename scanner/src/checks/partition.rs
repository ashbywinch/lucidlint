//! `partition`: a class whose methods fall into field-disjoint groups — two
//! classes and a shared data object trying to be one.

use std::collections::{BTreeSet, HashMap, HashSet};

use ruff_python_ast::{AnyNodeRef, Expr, Stmt, StmtClassDef};
use ruff_text_size::Ranged;

use crate::finding::Finding;
use crate::skeleton::{skel_children, Q};
use crate::source::Source;

use super::class_facts::has_decorator;
use super::middle_man::MiddleManClass;

/// The method count and span that make a class a field-disjoint partition in
/// waiting.
const PARTITION_METHODS_MIN: usize = 6;
const PARTITION_SPAN_MIN: usize = 150;

/// One method's `self.<x>` use: the state it names and the methods it calls.
/// A call is behaviour, not a field — the old evidence joined groups by method
/// names (`self.get` counted as the field `get`), which made a cohesive class
/// look split (#154).
#[derive(Clone)]
struct PartitionMethod {
    /// The method's name, mangled for `__m` — the key call expansion resolves.
    key: String,
    /// The name the source writes (what the reader sees).
    display: String,
    /// Every `self.<x>` name the body names, mangled names qualified.
    accessed: BTreeSet<String>,
    /// `self.<m>(...)` call targets, mangled names qualified.
    calls: BTreeSet<String>,
}

/// One class's shape for the partition pass: the state it binds, how its
/// methods use that state, and the bases it names. Collected per file; the
/// verdict needs the repo, because a base's state is the subclass's state
/// (Python's subclass API) and the base usually lives in another file.
#[derive(Clone)]
pub struct PartitionClass {
    name: String,
    line: usize,
    span: usize,
    /// Names bound on `self` in this class (or declared as class-body fields),
    /// plus its property names — mangled names qualified.
    fields: BTreeSet<String>,
    methods: Vec<PartitionMethod>,
    bases: Vec<String>,
}

impl PartitionClass {
    /// The verdict for this class: its own fields plus its direct bases'
    /// fields, its own methods plus its direct bases' methods. One level only —
    /// deeper chains are the fragile-base pattern, not a contract the rule can
    /// read.
    fn verdict(&self, rel: &str, index: &HashMap<String, PartitionClass>) -> Option<Finding> {
        if self.methods.len() < PARTITION_METHODS_MIN || self.span < PARTITION_SPAN_MIN {
            return None;
        }
        let mut fields = self.fields.clone();
        let mut methods: HashMap<String, PartitionMethod> = HashMap::new();
        for m in &self.methods {
            methods.insert(m.key.clone(), m.clone());
        }
        for base in &self.bases {
            let Some(base) = index.get(base) else { continue };
            fields.extend(base.fields.iter().cloned());
            for m in &base.methods {
                methods.entry(m.key.clone()).or_insert_with(|| m.clone());
            }
        }
        let mf: Vec<(String, HashSet<String>)> = self
            .methods
            .iter()
            .map(|m| {
                (
                    m.display.clone(),
                    Partition::effective_fields(&m.key, &methods, &fields),
                )
            })
            .collect();
        let (connectors, groups) = Partition::partition(mf)?;
        let groups_text = groups
            .iter()
            .map(|g| format!("{{{}}}", g.join(",")))
            .collect::<Vec<_>>()
            .join("/");
        let conn_text = if connectors.is_empty() {
            "none".to_string()
        } else {
            format!("{{{}}}", connectors.join(","))
        };
        Some(Finding {
            logical_start: None,
            seam_members: groups.iter().flatten().cloned().collect(),
            col: 0,
            file: rel.to_string(),
            line: self.line,
            function: self.name.clone(),
            kind: "partition".into(),
            severity: "fail".into(),
            message: format!(
                "methods split into {count} field-disjoint groups ({groups_text}), connectors removed: {conn_text} — each group touches only its own fields, so the class is really {count} independent classes. Split it into {count} classes. — fix: extract-class",
                count = groups.len()
            ),
        })
    }
}

pub struct Partition;

impl Partition {
    /// Python mangles `__name` (two leading underscores, no trailing pair) to
    /// `_Class__name`: a subclass's `self.__name` is a different attribute, and
    /// a base's is reachable only through the base's own methods. Qualifying the
    /// name models that exactly.
    fn qualify(class: &str, name: &str) -> String {
        if name.starts_with("__") && !name.ends_with("__") {
            format!("_{}__{}", class.trim_start_matches('_'), &name[2..])
        } else {
            name.to_string()
        }
    }

    fn self_attr(e: &Expr) -> Option<&str> {
        let Expr::Attribute(a) = e else { return None };
        match a.value.as_ref() {
            Expr::Name(n) if n.id.as_str() == "self" => Some(a.attr.as_str()),
            _ => None,
        }
    }

    /// Every `self.<x>` name an assignment target binds (`self.x`, and the
    /// elements of `self.x, self.y = …`).
    fn bound_names(e: &Expr, class: &str, out: &mut BTreeSet<String>) {
        if let Some(name) = Self::self_attr(e) {
            out.insert(Self::qualify(class, name));
            return;
        }
        match e {
            Expr::Tuple(t) => t.elts.iter().for_each(|x| Self::bound_names(x, class, out)),
            Expr::List(l) => l.elts.iter().for_each(|x| Self::bound_names(x, class, out)),
            Expr::Starred(s) => Self::bound_names(s.value.as_ref(), class, out),
            _ => {}
        }
    }

    /// The classes a file declares, for the repo-wide pass.
    pub fn collect(body: &[Stmt], source: &str) -> Vec<PartitionClass> {
        body.iter()
            .filter_map(|s| match s {
                Stmt::ClassDef(c) => Some(Self::read_class(c, source)),
                _ => None,
            })
            .collect()
    }

    fn read_class(cls: &StmtClassDef, source: &str) -> PartitionClass {
        let class = cls.name.as_str();
        let mut fields: BTreeSet<String> = BTreeSet::new();
        // class-body annotations are the record's fields (a dataclass)
        for s in &cls.body {
            if let Stmt::AnnAssign(a) = s {
                if let Expr::Name(n) = a.target.as_ref() {
                    fields.insert(Self::qualify(class, n.id.as_str()));
                }
            }
        }
        let mut methods = Vec::new();
        for s in &cls.body {
            let Stmt::FunctionDef(f) = s else { continue };
            if has_decorator(f, "property") {
                // a property is the attribute a subclass reads; its storage
                // name is an implementation detail (PEP 8)
                fields.insert(Self::qualify(class, f.name.as_str()));
            }
            let mut accessed = BTreeSet::new();
            let mut calls = BTreeSet::new();
            let mut queue: Vec<Q> = f.body.iter().map(|s| Q::N(AnyNodeRef::from(s))).collect();
            let mut qi = 0usize;
            while qi < queue.len() {
                if let Q::N(n) = queue[qi] {
                    match n {
                        AnyNodeRef::StmtAssign(a) => {
                            for t in &a.targets {
                                Self::bound_names(t, class, &mut fields);
                            }
                        }
                        AnyNodeRef::StmtAnnAssign(a) => Self::bound_names(a.target.as_ref(), class, &mut fields),
                        AnyNodeRef::StmtAugAssign(a) => Self::bound_names(a.target.as_ref(), class, &mut fields),
                        AnyNodeRef::ExprAttribute(a) => {
                            if matches!(a.value.as_ref(), Expr::Name(n) if n.id.as_str() == "self") {
                                accessed.insert(Self::qualify(class, a.attr.as_str()));
                            }
                        }
                        AnyNodeRef::ExprCall(c) => {
                            if let Expr::Attribute(a) = c.func.as_ref() {
                                if matches!(a.value.as_ref(), Expr::Name(n) if n.id.as_str() == "self") {
                                    calls.insert(Self::qualify(class, a.attr.as_str()));
                                }
                            }
                        }
                        _ => {}
                    }
                    skel_children(n, &mut queue);
                }
                qi += 1;
            }
            methods.push(PartitionMethod {
                key: Self::qualify(class, f.name.as_str()),
                display: f.name.to_string(),
                accessed,
                calls,
            });
        }
        PartitionClass {
            name: cls.name.to_string(),
            line: Source::line_of(source, cls.name.range().start()),
            span: Source::line_of(source, cls.range().end()) - Source::line_of(source, cls.name.range().start()),
            fields,
            methods,
            bases: MiddleManClass::base_names(cls),
        }
    }

    /// The state a method reaches: the `self.<x>` names it reads that are state,
    /// plus the state of every method it calls (own or inherited), with a cycle
    /// guard. A base's state is the subclass's state — Python's subclass API —
    /// so a member of a base is a field of the derived class.
    fn effective_fields(
        start: &str,
        methods: &HashMap<String, PartitionMethod>,
        fields: &BTreeSet<String>,
    ) -> HashSet<String> {
        let mut out: HashSet<String> = HashSet::new();
        let mut seen: HashSet<&str> = HashSet::new();
        let mut stack: Vec<&str> = vec![start];
        while let Some(key) = stack.pop() {
            if !seen.insert(key) {
                continue;
            }
            let Some(m) = methods.get(key) else { continue };
            for name in &m.accessed {
                if fields.contains(name) {
                    out.insert(name.clone());
                }
            }
            for call in &m.calls {
                if fields.contains(call) {
                    out.insert(call.clone()); // callable state, not a method
                } else {
                    stack.push(call.as_str());
                }
            }
        }
        out
    }

    /// The repo-wide pass: every file's classes, resolved against the classes
    /// every other file declares (a base is usually one class per file).
    pub fn findings(classes: &[(String, Vec<PartitionClass>)]) -> Vec<Finding> {
        let mut index: HashMap<String, PartitionClass> = HashMap::new();
        for (_, per_file) in classes {
            for class in per_file {
                index
                    .entry(class.name.clone())
                    .and_modify(|merged| {
                        merged.fields.extend(class.fields.iter().cloned());
                        merged.methods.extend(class.methods.iter().cloned());
                        merged.bases.extend(class.bases.iter().cloned());
                    })
                    .or_insert_with(|| class.clone());
            }
        }
        let mut out = Vec::new();
        for (rel, per_file) in classes {
            for class in per_file {
                if let Some(finding) = class.verdict(rel, &index) {
                    out.push(finding);
                }
            }
        }
        out
    }

    /// A class whose methods split into >= 2 field-disjoint groups after
    /// removing at most 2 connectors.
    fn partition(mf: Vec<(String, HashSet<String>)>) -> Option<(Vec<String>, Vec<Vec<String>>)> {
        let names: Vec<String> = mf.iter().map(|(n, _)| n.clone()).collect();
        // a constructor is the class's wiring, not a connector between two
        // behaviours: it binds every field, so removing it would split any
        // class whose state is built in __init__ (#154's CommuteSelectorNode)
        let removable: Vec<String> = names.iter().filter(|n| n.as_str() != "__init__").cloned().collect();
        // smallest connector removal exposing >= 2 disjoint groups
        for removal in 0..3usize {
            for removed in Self::combinations(&removable, removal) {
                let kept: Vec<String> = names.iter().filter(|n| !removed.contains(n)).cloned().collect();
                let groups = Self::connected_groups(&kept, &mf);
                let big: Vec<Vec<String>> = groups
                    .into_iter()
                    .filter(|g| {
                        let fields: HashSet<&String> = g
                            .iter()
                            .flat_map(|m| {
                                mf.iter()
                                    .find(|(n, _)| n == m)
                                    .map(|(_, f)| f.iter())
                                    .unwrap_or_default()
                            })
                            .collect();
                        g.len() >= 2 && fields.len() >= 2
                    })
                    .collect();
                if big.len() >= 2 {
                    return Some((removed, big));
                }
            }
        }
        None
    }

    /// [`Self::combinations`] of `names` taken `k` at a time (k <= 2, so O(n^2) max).
    fn combinations(names: &[String], k: usize) -> Vec<Vec<String>> {
        let mut out = Vec::new();
        if k == 0 {
            out.push(Vec::new());
            return out;
        }
        if k == 1 {
            out.extend(names.iter().map(|n| vec![n.clone()]));
            return out;
        }
        for i in 0..names.len() {
            out.extend(((i + 1)..names.len()).map(|j| vec![names[i].clone(), names[j].clone()]));
        }
        out
    }

    /// Methods connected by sharing at least one field — `_connected_groups`.
    fn connected_groups(kept: &[String], mf: &[(String, HashSet<String>)]) -> Vec<Vec<String>> {
        let mut groups: Vec<Vec<String>> = Vec::new();
        let mut seen: HashSet<&str> = HashSet::new();
        for start in kept {
            if seen.contains(start.as_str()) {
                continue;
            }
            let mut group: Vec<String> = Vec::new();
            let mut stack: Vec<&str> = vec![start];
            while let Some(m) = stack.pop() {
                if !seen.insert(m) {
                    continue;
                }
                group.push(m.to_string());
                let fields = mf
                    .iter()
                    .find(|(n, _)| n == m)
                    .map(|(_, f)| f)
                    .cloned()
                    .unwrap_or_default();
                for other in kept {
                    if seen.contains(other.as_str()) {
                        continue;
                    }
                    let other_fields = mf
                        .iter()
                        .find(|(n, _)| n == other)
                        .map(|(_, f)| f)
                        .cloned()
                        .unwrap_or_default();
                    if !fields.is_disjoint(&other_fields) {
                        stack.push(other);
                    }
                }
            }
            groups.push(group);
        }
        groups
    }
}
