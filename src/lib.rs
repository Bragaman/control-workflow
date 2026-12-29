//! Shared native workflow core. CLI and MCP use the same validated commands.
pub mod args;
pub mod casefold;
mod completion_notice;
pub mod config;
pub mod core;
pub mod external;
pub mod freehand;
pub mod git;
pub mod hc;
pub mod lifecycle;
pub mod mcp;
mod memory;
pub mod policy;
pub mod review;
pub mod run_temp;
pub mod shipping;
pub mod store;

pub mod schedule;

pub mod restore;
