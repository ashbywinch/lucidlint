//! The graph contract and its edge record.

use std::collections::HashMap;

use serde::Deserialize;

use super::node::GNode;

#[derive(Deserialize)]
pub struct GEdge {
    pub kind: String,
    pub source: String,
    pub target: String,
    pub file_path: String,
}

#[derive(Deserialize)]
pub struct GraphContract {
    pub contract_version: i64,
    pub nodes: Vec<GNode>,
    pub edges: Vec<GEdge>,
    #[serde(default)]
    pub communities: HashMap<String, String>,
}
