use super::changes::changed_block;
use crate::core::models::subagents::{SubagentResult, SubagentTask};
use std::collections::{BTreeSet, HashMap, HashSet};

pub const MIN_SUBAGENT_NETWORK_TIMEOUT: i64 = 180;

pub fn subagent_budgets(task_count: i64) -> (i64, f64) {
    if task_count <= 1 {
        (500_000, 3600.0)
    } else {
        (1_000_000, 7200.0)
    }
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct TaskGraph {
    pub dependencies: Vec<HashSet<usize>>,
    pub phases: Vec<i64>,
}
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct TaskWave {
    pub task_indexes: Vec<usize>,
}

#[derive(Default)]
pub struct SubagentScheduler;

impl SubagentScheduler {
    pub fn waves(&self, graph: &TaskGraph) -> Result<Vec<TaskWave>, String> {
        let mut completed = HashSet::new();
        let mut remaining: BTreeSet<_> = (0..graph.dependencies.len()).collect();
        let mut waves = vec![];
        while !remaining.is_empty() {
            let earliest_phase = remaining.iter().filter_map(|&i| graph.phases.get(i)).min();
            let ready: Vec<_> = remaining
                .iter()
                .copied()
                .filter(|&i| {
                    graph.dependencies[i].is_subset(&completed)
                        && (graph.phases.is_empty() || graph.phases.get(i) == earliest_phase)
                })
                .collect();
            if ready.is_empty() {
                let nodes = remaining
                    .iter()
                    .map(|i| (i + 1).to_string())
                    .collect::<Vec<_>>()
                    .join(", ");
                return Err(format!("dependency cycle among task(s): {nodes}"));
            }
            for &i in &ready {
                completed.insert(i);
                remaining.remove(&i);
            }
            waves.push(TaskWave {
                task_indexes: ready,
            });
        }
        Ok(waves)
    }

    pub fn build_graph(&self, tasks: &[SubagentTask]) -> Result<TaskGraph, String> {
        let mut dependencies = vec![];
        let mut errors = vec![];
        for (index, task) in tasks.iter().enumerate() {
            let mut valid = HashSet::new();
            for &number in &task.depends_on {
                // Invalid raw values are rejected when materializing the typed SubagentTask.
                if number == index as i64 + 1 {
                    errors.push(format!("task {}: depends_on references itself", index + 1));
                } else if !(1..=tasks.len() as i64).contains(&number) {
                    errors.push(format!(
                        "task {}: depends_on references missing task {number}",
                        index + 1
                    ));
                } else {
                    valid.insert(number as usize - 1);
                }
            }
            dependencies.push(valid);
        }
        if !errors.is_empty() {
            return Err(errors.join("; "));
        }
        let graph = TaskGraph {
            dependencies,
            phases: tasks.iter().map(|t| t.phase_index).collect(),
        };
        self.waves(&graph)?;
        Ok(graph)
    }

    pub fn dependency_context(
        &self,
        task: &SubagentTask,
        results: &HashMap<usize, SubagentResult>,
        tasks: Option<&[SubagentTask]>,
    ) -> String {
        let mut parts = vec![];
        for &number in &task.depends_on {
            let Some(index) = usize::try_from(number).ok().and_then(|n| n.checked_sub(1)) else {
                continue;
            };
            let Some(result) = results.get(&index) else {
                continue;
            };
            let source = tasks.and_then(|ts| ts.get(index));
            let body = if result.response.is_empty() {
                result.error.as_deref().unwrap_or("")
            } else {
                &result.response
            }
            .trim();
            let header = if let Some(t) = source {
                format!(
                    "--- Subagent {number} ({}) status: {} ---",
                    t.role, result.status
                )
            } else {
                format!("--- Subagent {number} result ---")
            };
            let mut segments = vec![
                header,
                if body.is_empty() {
                    "No final response.".into()
                } else {
                    body.into()
                },
            ];
            if let Some(t) = source.filter(|t| !t.acceptance.is_empty()) {
                segments.push(format!(
                    "Acceptance criteria:\n- {}",
                    t.acceptance.join("\n- ")
                ));
            }
            if !result.changed_ranges.is_empty() {
                segments.push(changed_block(&result.changed_ranges));
            } else if !result.files_changed.is_empty() {
                segments.push(format!(
                    "Changed files: {}",
                    result.files_changed.join(", ")
                ));
            }
            parts.push(segments.join("\n"));
        }
        parts.join("\n\n")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn phase_order_and_dependency_cycles_are_enforced() {
        let task = |phase_index, depends_on| SubagentTask {
            phase_index,
            depends_on,
            ..Default::default()
        };
        let graph = SubagentScheduler
            .build_graph(&[
                task(1, vec![]),
                task(0, vec![]),
                task(0, vec![2]),
                task(1, vec![3]),
            ])
            .unwrap();
        let waves: Vec<_> = SubagentScheduler
            .waves(&graph)
            .unwrap()
            .into_iter()
            .map(|w| w.task_indexes)
            .collect();
        assert_eq!(waves, [vec![1], vec![2], vec![0, 3]]);
        let err = SubagentScheduler
            .build_graph(&[task(0, vec![2]), task(1, vec![1])])
            .unwrap_err();
        assert_eq!(err, "dependency cycle among task(s): 1, 2");
    }
}
