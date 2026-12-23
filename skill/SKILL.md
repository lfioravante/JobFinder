---
name: job-scout
description: Screen discovered vacancies and deliver selected matches.
version: 1.1.0
metadata:
  hermes:
    tags: [jobs, linkedin, indeed, sqlite, telegram]
    category: job-automation
    requires_toolsets: [terminal, file, code_execution]
    config:
      - key: job-scout.repo_dir
        description: "Absolute path to the JobFinder repository root"
        default: "/home/lucas/Documents/Agentes/JobFinder"
      - key: job-scout.db_path
        description: "Absolute path to jobs_pipeline.db"
        default: "/home/lucas/Documents/Agentes/JobFinder/data/jobs_pipeline.db"
      - key: job-scout.min_score
        description: "Minimum semantic score (0-100) to select a vacancy"
        default: "75"
      - key: job-scout.max_telegram_items
        description: "Maximum vacancies delivered per Telegram message"
        default: "15"
---

# Job Scout Multiagent Protocol

## When to Use
Use this skill in scheduled or manual runs to evaluate `DISCOVERED` vacancies in parallel via `model_map` subagents and deliver curated matches to Telegram.

## Reference Files
- Candidate criteria and scoring rules: `skill_view("job-scout", "references/candidate-profile.yaml")`

## Procedure
1. **Pre-Flight Check**: Inspect the precheck script output. If it states `NO_WORK`, reply strictly `[SILENT]` and stop immediately.
2. **Atomic Batch Claim**: Run `<repo_dir>/.venv/bin/python <repo_dir>/scripts/db_ops.py claim-batch --db <db_path> --limit 18 --worker orchestrator` via `execute_code` or `terminal`.
   - Split claimed records into bounded waves of up to 3 listings per task (maximum 6 concurrent tasks, matching `max_concurrent_children`).
3. **Parallel Semantic Triage (Multiagent)**: Dispatch tasks in a single parallel batch using `delegate_task(option="fast", tasks=[{"goal": ..., "context": ...}, ...])`.
   - Each task `context` must pass the assigned listing JSON objects and instruct the subagent to read `references/candidate-profile.yaml`, returning strictly a valid JSON array: `[{"job_id": int, "selected": bool, "match_score": int, "match_reason": str}]`.
4. **Persist Decisions**: Merge all returned arrays into `<repo_dir>/data/runs/triage_results.json` and run `<repo_dir>/.venv/bin/python <repo_dir>/scripts/db_ops.py save-triage --db <db_path> --min-score <min_score> --json-file <repo_dir>/data/runs/triage_results.json`.
5. **Select and Format Telegram Digest**:
   - Run `<repo_dir>/.venv/bin/python <repo_dir>/scripts/db_ops.py get-selected --db <db_path> --limit <max_telegram_items>`.
   - If the list is empty and there are no critical warnings, output strictly `[SILENT]` and stop.
   - If one or more vacancies are returned, run `<repo_dir>/.venv/bin/python <repo_dir>/scripts/db_ops.py mark-notified --db <db_path> --ids <comma_separated_ids>` before generating the final text.

## Output Rules (Strict)
- Output ONLY critical warnings (if any occurred, such as CAPTCHA, auth failure, or DB/script error) followed by the selected vacancies.
- NEVER include execution summaries, greetings, "Pre-flight", "Batch claim", "Persistência", "Banco verificado", "O que mudou", "O que resta", or any internal status text.
- Preserve the exact `canonical_apply_url` returned by `get-selected`, including query parameters such as `?jk=...`.
- Use strictly this format per vacancy (separated by a blank line):

**Título da Vaga** — Empresa (`Score/100`)
Local: <localidade ou Remoto> | Fonte: <source>
Motivo: <1 frase curta e objetiva>
Link: <canonical_apply_url exata>

## Pitfalls
- Subagents cannot invoke `send_message` or `memory`; the parent orchestrator consolidates all JSON payloads and produces the final Telegram message.
- Never hardcode `/tmp`; use `<repo_dir>/data/runs/`.
- Never fabricate requirements, salaries, or benefits absent from the listing description.
