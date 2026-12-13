//! The contract's keyed lookups: which edges leave a function, and which nodes
//! one qualified name, base name, or file names.

use std::collections::{BTreeMap, HashMap};
use std::path::Path;

use super::contract::{GEdge, GraphContract};
use super::graph_paths::GraphPaths;
use super::node::GNode;

/// The contract read through its keys, built once per family. A real contract
/// is tens of thousands of nodes and hundreds of thousands of edges, so a
/// per-candidate walk over all of them is what made the gate slower than the
/// work it reports.
pub(super) struct ContractIndex<'a> {
    nodes: NodeIndex<'a>,
    calls_by_source: HashMap<&'a str, Vec<&'a GEdge>>,
}

impl<'a> ContractIndex<'a> {
    pub(super) fn build(contract: &'a GraphContract) -> Self {
        Self {
            nodes: NodeIndex::build(&contract.nodes),
            calls_by_source: Self::index_calls(&contract.edges),
        }
    }

    /// The CALLS edges grouped by the function they leave — the only edge kind
    /// the layer split asks about.
    fn index_calls(edges: &'a [GEdge]) -> HashMap<&'a str, Vec<&'a GEdge>> {
        let mut by_source: HashMap<&str, Vec<&GEdge>> = HashMap::new();
        for e in edges {
            if e.kind == "CALLS" {
                by_source.entry(e.source.as_str()).or_default().push(e);
            }
        }
        by_source
    }

    /// The functions and methods a file declares, in contract order.
    pub(super) fn functions_in(&self, file_path: &str) -> Vec<&'a GNode> {
        self.nodes
            .by_file
            .get(file_path)
            .into_iter()
            .flatten()
            .filter(|n| matches!(n.kind.as_str(), "Function" | "Method"))
            .copied()
            .collect()
    }

    /// The most-called external subsystem of a function — `_dominant_callee`.
    pub(super) fn dominant_callee(&self, repo: &Path, qn: &str, own_rel: &str) -> Option<String> {
        let mut counts: BTreeMap<String, usize> = BTreeMap::new();
        let own_mod = GraphPaths::module_key(repo, own_rel);
        for e in self.calls_by_source.get(qn).into_iter().flatten() {
            if let Some(m) = self.resolve_callee_module(repo, &e.target) {
                if m != own_mod {
                    *counts.entry(m).or_default() += 1;
                }
            }
        }
        counts.into_iter().max_by_key(|(_, c)| *c).map(|(m, _)| m)
    }

    /// A callee target's module — the qualified-name map is the boundary;
    /// GNode only ever appears as its value type.
    fn resolve_callee_module(&self, repo: &Path, target: &str) -> Option<String> {
        if let Some(n) = self.nodes.by_qn.get(target) {
            return Some(GraphPaths::module_key(repo, &n.file_path));
        }
        let Some((prefix, _)) = target.split_once("::") else {
            return None; // a bare method name places no call
        };
        // The exporter prefixes an unresolved target with the file it was seen
        // in (`<file>::new`, `<file>::to_string`). A stdlib call is not a layer
        // boundary: it resolves to its own file, which the caller's module
        // check then ignores.
        if Path::new(prefix).is_absolute() {
            return Some(GraphPaths::module_key(repo, prefix));
        }
        // A bare name is evidence only when it names ONE node. `new` and
        // `visit_expr` collide across the tree; picking the first match
        // invents a layer the file does not have (every `Vec::new()` was
        // attributed to whichever file declared a `new` first).
        let named = self.nodes.by_name.get(GraphPaths::base_name(target))?;
        if named.len() != 1 {
            return None;
        }
        Some(GraphPaths::module_key(repo, &named[0].file_path))
    }
}

/// The node joins: by qualified name, by base name, and by file.
struct NodeIndex<'a> {
    by_qn: HashMap<&'a str, &'a GNode>,
    by_name: HashMap<&'a str, Vec<&'a GNode>>,
    by_file: HashMap<&'a str, Vec<&'a GNode>>,
}

impl<'a> NodeIndex<'a> {
    /// One pass over the nodes fills the three joins.
    fn build(nodes: &'a [GNode]) -> Self {
        let mut by_qn: HashMap<&str, &GNode> = HashMap::with_capacity(nodes.len());
        let mut by_name: HashMap<&str, Vec<&GNode>> = HashMap::new();
        let mut by_file: HashMap<&str, Vec<&GNode>> = HashMap::new();
        for n in nodes {
            by_qn.insert(n.qualified_name.as_str(), n);
            by_name.entry(n.name.as_str()).or_default().push(n);
            by_file.entry(n.file_path.as_str()).or_default().push(n);
        }
        Self {
            by_qn,
            by_name,
            by_file,
        }
    }
}
