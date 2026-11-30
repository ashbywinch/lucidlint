//! The value-class record the sibling rule compares: its fields, bases and methods.

use std::collections::{BTreeMap, BTreeSet};

use crate::finding::Finding;

/// One method's shape for the sibling pass: the body's skeleton (compared with
/// the duplicate machinery), the `self.<x>` attributes it reads, the annotation
/// names in its signature (a pair that mentions the other class is composition,
/// not duplication), and the type names it returns (two accessors that return
/// different record types are not the same accessor).
/// The Dice similarity that makes two accessors siblings, and how many the
/// message shows.
const SIBLING_DICE_MIN: f64 = 0.9;
const ACCESSORS_SHOWN: usize = 3;

#[derive(Clone)]
pub struct SiblingMethod {
    pub name: String,
    pub skeleton: Vec<String>,
    pub uses: Vec<String>,
    pub mentions: Vec<String>,
    /// the type names in the return annotation, empty when unannotated
    pub returns: BTreeSet<String>,
}

/// Do two annotations name the same type? A missing entry is the empty set —
/// the field carries no annotations — so this only supplies the empty side and
/// `same_type_names` holds the one rule.
fn same_types(a: Option<&BTreeSet<String>>, b: Option<&BTreeSet<String>>) -> bool {
    let none = BTreeSet::new();
    same_type_names(a.unwrap_or(&none), b.unwrap_or(&none))
}

/// The one type rule. Both sides empty: no evidence either way, so the rule
/// keeps its old reading (unannotated code is not silenced). Both sides typed:
/// the names must agree. One side typed and the other not: the annotation is
/// the only evidence there is, and it is not evidence that the two are the
/// same value — a typed `projection: DocumentProjection` against a bare
/// `self.projection = ...` is exactly the mixed pair that must not count as
/// shared data (#149).
fn same_type_names(a: &BTreeSet<String>, b: &BTreeSet<String>) -> bool {
    match (a.is_empty(), b.is_empty()) {
        (true, true) => true,
        (false, false) => a == b,
        _ => false,
    }
}

/// One class's shape for the sibling pass: the instance fields it holds and
/// what its methods read — enough to compare two value classes without
/// borrowing the file they came from (one class per file is the house
/// convention, so a same-file-only rule would barely fire).
#[derive(Clone)]
pub struct SiblingClass {
    pub name: String,
    pub line: usize,
    /// instance field names: class-body annotations + `self.x =` assignments
    pub fields: Vec<String>,
    /// each field's type names, when the annotation or constructor names them
    pub field_types: BTreeMap<String, BTreeSet<String>>,
    pub bases: Vec<String>,
    pub methods: Vec<SiblingMethod>,
}

impl SiblingClass {
    /// The fields both classes hold as the same data. One generic name is
    /// coincidence; two is the same value seen twice — but only when the types
    /// agree: `projection` over a `BatchProjection` and a `DocumentProjection`
    /// is an injected collaborator, not one shared value (#149).
    fn shared_fields(&self, other: &Self) -> Vec<&str> {
        self.fields
            .iter()
            .filter(|f| other.fields.contains(f))
            .filter(|f| same_types(self.field_types.get(*f), other.field_types.get(*f)))
            .map(|f| f.as_str())
            .collect()
    }

    /// Framework bases that do not make two classes variants of one DOMAIN
    /// abstraction — a shared pydantic/Protocol base still leaves two duplicate
    /// value classes to reconcile.
    const FRAMEWORK_BASES: &'static [&'static str] = &[
        "object",
        "BaseModel",
        "Protocol",
        "ABC",
        "ABCMeta",
        "NamedTuple",
        "TypedDict",
        "Generic",
        "Enum",
        "IntEnum",
        "StrEnum",
        "Flag",
        "Exception",
    ];

    /// Two operators of one formula language, two node kinds of one pipeline:
    /// they share a domain base, so the shared half already has a home — the
    /// base. Reporting them as duplicates invites merging variants into one
    /// class with a flag, which erases the distinction they exist for.
    fn shares_domain_base(&self, other: &Self) -> bool {
        self.bases
            .iter()
            .any(|b| other.bases.contains(b) && !Self::FRAMEWORK_BASES.contains(&b.as_str()))
    }

    /// How the two classes are joined — containment, inheritance, a shared
    /// domain base, or a signature that names the other class. Composition,
    /// not duplication: the containment case belongs to `duplicate-field`.
    fn composed_with(&self, other: &Self) -> bool {
        self.bases.contains(&other.name)
            || other.bases.contains(&self.name)
            || self.shares_domain_base(other)
            || self.field_types.values().any(|t| t.contains(&other.name))
            || other.field_types.values().any(|t| t.contains(&self.name))
            || self.methods.iter().any(|m| m.mentions.contains(&other.name))
            || other.methods.iter().any(|m| m.mentions.contains(&self.name))
    }

    /// The accessors this class derives from `shared`, structurally equal
    /// (dice >= 0.9) to one on `other` that reads the same fields.
    fn matching_accessors<'a>(&'a self, other: &'a Self, shared: &[&str]) -> Vec<&'a str> {
        let shared_set: std::collections::HashSet<&str> = shared.iter().copied().collect();
        let reads_only_shared = |m: &&SiblingMethod| {
            !m.name.starts_with("__") && !m.uses.is_empty() && m.uses.iter().all(|u| shared_set.contains(u.as_str()))
        };
        self.methods
            .iter()
            .filter(reads_only_shared)
            .filter(|m| {
                other.methods.iter().filter(reads_only_shared).any(|n| {
                    same_type_names(&m.returns, &n.returns)
                        && crate::skeleton::Similarity::dice_similarity(&m.skeleton, &n.skeleton) >= SIBLING_DICE_MIN
                })
            })
            .map(|m| m.name.as_str())
            .collect()
    }

    /// The finding when `other` is this class's duplicate — the later class in
    /// scan order is the likely duplicate; the earlier one is what the
    /// codebase already reaches for.
    pub(super) fn duplicate_of(&self, other_rel: &str, other: &Self) -> Option<Finding> {
        let shared = self.shared_fields(other);
        if shared.len() < 2 || self.composed_with(other) {
            return None;
        }
        let accessors = self.matching_accessors(other, &shared);
        if accessors.len() < 2 {
            return None;
        }
        let shown = accessors
            .iter()
            .take(ACCESSORS_SHOWN)
            .copied()
            .collect::<Vec<_>>()
            .join(", ");
        // Name the shared data with its type when the annotation names exactly
        // one (#149): the reader checks whether the two classes really hold one
        // value, rather than two collaborators that happen to share a name. A
        // subscript or union names several, and a joined set would read as a
        // type the code does not write.
        let mut shared_shown = Vec::new();
        for f in &shared {
            match self
                .field_types
                .get(*f)
                .filter(|t| t.len() == 1)
                .and_then(|t| t.iter().next())
            {
                Some(only) => shared_shown.push(format!("{f} ({only})")),
                None => shared_shown.push((*f).to_string()),
            }
        }
        let shared_shown = shared_shown.join(", ");
        // Name the accessors' record type when they all return one (#149): the
        // reader sees what the shared half produces, not just its method names.
        // A tuple or union return names several, and a joined set would read as
        // a type the code does not write.
        let mut returned: BTreeSet<&str> = BTreeSet::new();
        for name in &accessors {
            if let Some(m) = self.methods.iter().find(|m| m.name == *name) {
                returned.extend(m.returns.iter().map(String::as_str));
            }
        }
        let returns_shown = match returned.iter().next() {
            Some(only) if returned.len() == 1 => format!(" (returning {only})"),
            _ => String::new(),
        };
        Some(Finding {
            logical_start: None,
            seam_members: Vec::new(),
            col: 0,
            file: other_rel.to_string(),
            line: other.line,
            function: format!("{}, {}", self.name, other.name),
            kind: "sibling-value-class".into(),
            severity: "warn".into(),
            message: format!(
                "'{}' and '{}' both hold {} and derive {} the same way{}, with no containment — the same data has two homes. If they are variants of one thing, give them the base that owns the shared half; if they are the same value, keep one and move the other's extra accessors onto it. Decide which before editing: merging two variants erases the distinction they exist for.",
                self.name,
                other.name,
                shared_shown,
                shown,
                returns_shown
            ),
        })
    }
}
