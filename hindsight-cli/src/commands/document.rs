use crate::api::{ApiClient, PageTagFilter, TagChange};
use crate::output::{self, OutputFormat};
use crate::ui;
use anyhow::{Context, Result};
use chrono::{Duration as ChronoDuration, NaiveDate, Utc};
use std::collections::BTreeMap;

pub fn list(
    client: &ApiClient,
    agent_id: &str,
    query: Option<String>,
    date: Option<String>,
    limit: i32,
    offset: i32,
    filter: &PageTagFilter,
    verbose: bool,
    output_format: OutputFormat,
) -> Result<()> {
    // If date filter is provided, use the date-aware listing
    if date.is_some() {
        return list_with_date(
            client,
            agent_id,
            date.as_deref(),
            filter,
            verbose,
            output_format,
        );
    }

    let spinner = if output_format == OutputFormat::Pretty {
        Some(ui::create_spinner("Fetching documents..."))
    } else {
        None
    };

    let response = client.list_documents(
        agent_id,
        query.as_deref(),
        Some(limit),
        Some(offset),
        None,
        filter,
        verbose,
    );

    if let Some(mut sp) = spinner {
        sp.finish();
    }

    match response {
        Ok(docs_response) => {
            if output_format == OutputFormat::Pretty {
                ui::print_info(&format!(
                    "Documents for bank '{}' (total: {})",
                    agent_id, docs_response.total
                ));
                for doc in &docs_response.items {
                    println!("\n  Document ID: {}", doc.id);
                    println!("    Created: {}", doc.created_at);
                    println!("    Updated: {}", doc.updated_at);
                    println!("    Text Length: {}", doc.text_length);
                    println!("    Memory Units: {}", doc.memory_unit_count);
                }
            } else {
                output::print_output(&docs_response, output_format)?;
            }
            Ok(())
        }
        Err(e) => Err(e),
    }
}

/// List documents with date filtering
fn list_with_date(
    client: &ApiClient,
    bank_id: &str,
    date_filter: Option<&str>,
    filter: &PageTagFilter,
    verbose: bool,
    output_format: OutputFormat,
) -> Result<()> {
    let spinner = if output_format == OutputFormat::Pretty {
        Some(ui::create_spinner("Fetching all documents..."))
    } else {
        None
    };

    // Fetch all documents with pagination
    let all_docs = fetch_all_documents(client, bank_id, filter, verbose)?;

    if let Some(mut sp) = spinner {
        sp.finish();
    }

    // Parse the date filter
    let target_date = parse_date_filter(date_filter)?;

    // Filter and group documents by date
    let mut by_date: BTreeMap<String, Vec<serde_json::Value>> = BTreeMap::new();
    let mut filtered_count = 0;

    for doc in all_docs {
        let created_at = doc.get("created_at").and_then(|v| v.as_str()).unwrap_or("");

        // Parse the date part (YYYY-MM-DD) from created_at
        let doc_date = created_at.split('T').next().unwrap_or("");

        // Apply date filter if specified
        if let Some(ref target) = target_date {
            let target_str = target.format("%Y-%m-%d").to_string();
            if doc_date != target_str {
                continue;
            }
        }

        filtered_count += 1;
        by_date.entry(doc_date.to_string()).or_default().push(doc);
    }

    // Output
    if output_format == OutputFormat::Pretty {
        let filter_desc = match date_filter {
            None | Some("yesterday") => "yesterday".to_string(),
            Some("today") => "today".to_string(),
            Some("all") => "all dates".to_string(),
            Some(d) => d.to_string(),
        };

        ui::print_info(&format!(
            "Documents for bank '{}' (filter: {}, showing: {})",
            bank_id, filter_desc, filtered_count
        ));
        println!();

        // Show documents grouped by date (reverse order - newest first)
        for (date_str, docs) in by_date.iter().rev() {
            println!("  {} ({} documents)", date_str, docs.len());
            for doc in docs {
                let id = doc.get("id").and_then(|v| v.as_str()).unwrap_or("unknown");
                let mem_count = doc
                    .get("memory_unit_count")
                    .and_then(|v| v.as_i64())
                    .unwrap_or(0);
                println!("    - {} ({} memories)", id, mem_count);
            }
            println!();
        }
    } else {
        // JSON/YAML output - convert to a list structure
        let output: Vec<serde_json::Value> = by_date.values().flatten().cloned().collect();
        output::print_output(&output, output_format)?;
    }

    Ok(())
}

/// Fetch all documents, following `next_cursor` page to page.
///
/// It used to step `offset` by 500 only, which made the server re-sort every document before
/// each page and re-count the bank on every request (#7184). A server older than the cursor
/// sends no `next_cursor`, so the walk falls back to `offset` there.
fn fetch_all_documents(
    client: &ApiClient,
    bank_id: &str,
    filter: &PageTagFilter,
    verbose: bool,
) -> Result<Vec<serde_json::Value>> {
    const LIMIT: i32 = 500;
    let mut all_docs = Vec::new();
    let mut cursor: Option<String> = None;
    let mut offset = 0;

    loop {
        let (page_offset, page_cursor) = match &cursor {
            Some(c) => (None, Some(c.as_str())),
            None => (Some(offset), None),
        };
        let response = client.list_documents(
            bank_id,
            None,
            Some(LIMIT),
            page_offset,
            page_cursor,
            filter,
            verbose,
        )?;

        for item in &response.items {
            all_docs.push(serde_json::to_value(item)?);
        }

        if let Some(next) = response.next_cursor {
            cursor = Some(next);
            continue;
        }
        if response.items.len() < LIMIT as usize || all_docs.len() >= response.total as usize {
            break;
        }
        offset += LIMIT;
    }

    Ok(all_docs)
}

/// Parse date filter string into a NaiveDate
fn parse_date_filter(filter: Option<&str>) -> Result<Option<NaiveDate>> {
    match filter {
        None | Some("yesterday") => {
            // Default to yesterday
            Ok(Some(Utc::now().date_naive() - ChronoDuration::days(1)))
        }
        Some("today") => Ok(Some(Utc::now().date_naive())),
        Some("all") => Ok(None), // No filtering
        Some(date_str) => {
            // Try to parse as YYYY-MM-DD
            NaiveDate::parse_from_str(date_str, "%Y-%m-%d")
                .map(Some)
                .map_err(|e| anyhow::anyhow!("Invalid date format '{}': {}. Use YYYY-MM-DD, 'yesterday', 'today', or 'all'", date_str, e))
        }
    }
}

pub fn get(
    client: &ApiClient,
    agent_id: &str,
    document_id: &str,
    verbose: bool,
    output_format: OutputFormat,
) -> Result<()> {
    let spinner = if output_format == OutputFormat::Pretty {
        Some(ui::create_spinner("Fetching document..."))
    } else {
        None
    };

    let response = client.get_document(agent_id, document_id, verbose);

    if let Some(mut sp) = spinner {
        sp.finish();
    }

    match response {
        Ok(doc) => {
            if output_format == OutputFormat::Pretty {
                ui::print_info(&format!("Document: {}", doc.id));
                println!("  Bank ID: {}", doc.bank_id);
                println!("  Created: {}", doc.created_at);
                println!("  Updated: {}", doc.updated_at);
                println!("  Memory Units: {}", doc.memory_unit_count);
                println!(
                    "\n  Text:\n{}",
                    doc.original_text.as_deref().unwrap_or("(not stored)")
                );
            } else {
                output::print_output(&doc, output_format)?;
            }
            Ok(())
        }
        Err(e) => Err(e),
    }
}

pub fn history(
    client: &ApiClient,
    agent_id: &str,
    document_id: &str,
    limit: i32,
    offset: i32,
    output_format: OutputFormat,
) -> Result<()> {
    let history = client.get_document_history(agent_id, document_id, limit, offset)?;
    if output_format != OutputFormat::Pretty {
        return output::print_output(&history, output_format);
    }
    ui::print_info(&format!(
        "History of {} ({} operations, newest first)",
        history.document_id, history.total
    ));
    // Optional in the schema (they default to empty), so absent reads as zero.
    let count = |s: &Option<hindsight_client::types::ObservationIdSample>| {
        s.as_ref().map_or(0, |s| s.count)
    };
    for e in &history.items {
        let removed_ids = e
            .observations_removed
            .as_ref()
            .map(|s| s.ids.join(", "))
            .unwrap_or_default();
        println!(
            "  {}  {:<17} facts +{}/-{}  observations +{} ~{} -{}{}",
            e.created_at.map(|t| t.to_rfc3339()).unwrap_or_default(),
            e.kind.to_string(),
            e.facts_added,
            e.facts_removed,
            count(&e.observations_created),
            count(&e.observations_updated),
            count(&e.observations_removed),
            if removed_ids.is_empty() {
                String::new()
            } else {
                format!("  removed: {removed_ids}")
            }
        );
    }
    Ok(())
}

pub fn delete(
    client: &ApiClient,
    agent_id: &str,
    document_id: &str,
    verbose: bool,
    output_format: OutputFormat,
) -> Result<()> {
    let spinner = if output_format == OutputFormat::Pretty {
        Some(ui::create_spinner("Deleting document..."))
    } else {
        None
    };

    let response = client.delete_document(agent_id, document_id, verbose);

    if let Some(mut sp) = spinner {
        sp.finish();
    }

    match response {
        Ok(result) => {
            if output_format == OutputFormat::Pretty {
                if result.success {
                    ui::print_success("Document deleted successfully");
                } else {
                    ui::print_error("Failed to delete document");
                }
            } else {
                output::print_output(&result, output_format)?;
            }
            Ok(())
        }
        Err(e) => Err(e),
    }
}

/// The selector flags of `document delete-many`.
pub struct DeleteManyArgs {
    pub document_ids: Vec<String>,
    pub id_prefix: Option<String>,
    pub tags: Vec<String>,
    pub tags_match: Option<String>,
    pub metadata: Vec<String>,
    pub dry_run: bool,
}

/// Build the bulk-delete request body from the flags. Empty repeatable flags are left out,
/// so they do not filter (an empty `document_ids` list would select nothing).
fn delete_many_request(args: DeleteManyArgs) -> Result<serde_json::Value> {
    let mut metadata = serde_json::Map::new();
    for pair in &args.metadata {
        let (key, value) = pair
            .split_once('=')
            .with_context(|| format!("--metadata '{pair}' is not KEY=VALUE"))?;
        metadata.insert(
            key.to_string(),
            serde_json::Value::String(value.to_string()),
        );
    }
    let mut body = serde_json::json!({ "dry_run": args.dry_run });
    if !args.document_ids.is_empty() {
        body["document_ids"] = serde_json::json!(args.document_ids);
    }
    if let Some(prefix) = args.id_prefix {
        body["id_prefix"] = serde_json::json!(prefix);
    }
    if !args.tags.is_empty() {
        body["tags"] = serde_json::json!(args.tags);
    }
    if let Some(mode) = args.tags_match {
        body["tags_match"] = serde_json::json!(mode);
    }
    if !metadata.is_empty() {
        body["metadata"] = serde_json::Value::Object(metadata);
    }
    if body.as_object().map_or(0, |o| o.len()) == 1 {
        anyhow::bail!("Select documents with --document-id, --id-prefix, --tag or --metadata");
    }
    Ok(body)
}

pub fn delete_many(
    client: &ApiClient,
    bank_id: &str,
    args: DeleteManyArgs,
    output_format: OutputFormat,
) -> Result<()> {
    // Through serde so the CLI does not depend on the generated types' field wrappers.
    let request: crate::api::types::DeleteDocumentsRequest =
        serde_json::from_value(delete_many_request(args)?)?;
    let response = client.delete_documents(bank_id, &request)?;
    if output_format != OutputFormat::Pretty {
        return output::print_output(&response, output_format);
    }
    if let Some(counts) = &response.counts {
        println!(
            "Would delete {} documents, {} memory units and {} observations; {} facts from other documents would be re-consolidated.",
            counts.documents, counts.memory_units, counts.observations, counts.sources_requeued
        );
    }
    if let Some(operation_id) = &response.operation_id {
        ui::print_success(&format!(
            "Delete queued as operation {operation_id} (follow it with `hindsight operation get {bank_id} {operation_id}`)"
        ));
    }
    Ok(())
}

/// Parse `--observation-scopes`: a mode name, or a JSON list of tag lists.
fn parse_observation_scopes(raw: &str) -> Result<serde_json::Value> {
    match raw {
        "per_tag" | "combined" | "all_combinations" | "shared" => Ok(serde_json::json!(raw)),
        _ => serde_json::from_str::<Vec<Vec<String>>>(raw)
            .map(|scopes| serde_json::json!(scopes))
            .map_err(|_| {
                anyhow::anyhow!(
                    "--observation-scopes must be per_tag, combined, all_combinations, shared, \
                     or a JSON list of tag lists like '[[\"user:alice\"]]'"
                )
            }),
    }
}

/// Update a document's tags or observation scopes
pub fn update(
    client: &ApiClient,
    bank_id: &str,
    document_id: &str,
    tag_change: TagChange,
    observation_scopes: Option<String>,
    verbose: bool,
    output_format: OutputFormat,
) -> Result<()> {
    if tag_change.tags.is_none()
        && tag_change.add_tags.is_none()
        && tag_change.remove_tags.is_none()
        && observation_scopes.is_none()
    {
        anyhow::bail!(
            "At least one of --tags, --add-tags, --remove-tags or --observation-scopes must be provided"
        );
    }
    let observation_scopes = observation_scopes
        .as_deref()
        .map(parse_observation_scopes)
        .transpose()?;

    let spinner = if output_format == OutputFormat::Pretty {
        Some(ui::create_spinner("Updating document..."))
    } else {
        None
    };

    let response = client.update_document(
        bank_id,
        document_id,
        tag_change,
        observation_scopes,
        verbose,
    );

    if let Some(mut sp) = spinner {
        sp.finish();
    }

    let result = response?;
    if output_format == OutputFormat::Pretty {
        ui::print_success(&format!("Document '{}' updated", document_id));
        let json = serde_json::to_value(&result)?;
        println!(
            "  {}",
            serde_json::to_string_pretty(&json).unwrap_or_default()
        );
    } else {
        output::print_output(&result, output_format)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::{delete_many_request, parse_observation_scopes, DeleteManyArgs};

    fn args() -> DeleteManyArgs {
        DeleteManyArgs {
            document_ids: vec![],
            id_prefix: None,
            tags: vec![],
            tags_match: None,
            metadata: vec![],
            dry_run: false,
        }
    }

    #[test]
    fn delete_many_maps_every_flag_into_the_body() {
        let body = delete_many_request(DeleteManyArgs {
            document_ids: vec!["a".into()],
            id_prefix: Some("git:".into()),
            tags: vec!["repo".into()],
            tags_match: Some("all".into()),
            metadata: vec!["source=git-diff".into()],
            dry_run: true,
        })
        .unwrap();
        assert_eq!(
            body,
            serde_json::json!({
                "document_ids": ["a"],
                "id_prefix": "git:",
                "tags": ["repo"],
                "tags_match": "all",
                "metadata": {"source": "git-diff"},
                "dry_run": true,
            })
        );
        // The body parses as the generated request type.
        let _: crate::api::types::DeleteDocumentsRequest = serde_json::from_value(body).unwrap();
    }

    #[test]
    fn delete_many_refuses_no_filter_and_bad_metadata() {
        assert!(delete_many_request(args()).is_err());
        assert!(delete_many_request(DeleteManyArgs {
            metadata: vec!["novalue".into()],
            ..args()
        })
        .is_err());
    }

    #[test]
    fn parses_modes_and_scope_lists() {
        assert_eq!(
            parse_observation_scopes("shared").unwrap(),
            serde_json::json!("shared")
        );
        assert_eq!(
            parse_observation_scopes(r#"[["user:alice"],[]]"#).unwrap(),
            serde_json::json!([["user:alice"], []])
        );
        assert!(parse_observation_scopes("everything").is_err());
        assert!(parse_observation_scopes(r#"["user:alice"]"#).is_err());
    }

    #[test]
    fn parsed_scopes_fit_the_generated_request() {
        // api.rs builds the request through serde; both shapes must land in the generated union.
        for raw in ["shared", r#"[["user:alice"]]"#] {
            let request: crate::api::types::UpdateDocumentRequest =
                serde_json::from_value(serde_json::json!({
                    "tags": null,
                    "observation_scopes": parse_observation_scopes(raw).unwrap(),
                }))
                .unwrap();
            let round_trip = serde_json::to_value(&request).unwrap();
            assert_eq!(
                round_trip["observation_scopes"],
                parse_observation_scopes(raw).unwrap()
            );
        }
    }
}
