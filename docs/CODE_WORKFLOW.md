# Reviewed code changes with Orbit, Proof and Relay

This optional Python CLI and local review dashboard connect repository context, a local model proposal, Proof HTTP verification, Relay review and GitHub draft publication. It does not modify Orbit's existing web application or require merging the separate document-research branch.

Status: coordinator tests and real Proof/Docker/Relay integration passed in [GitHub CI](https://github.com/saicharanteja-vulli/orbit-agent-control-center/actions/runs/46813810635). The integration uses an explicitly imported synthetic patch and a test-only owner decision. It verifies actual container checks, approval gating, exact artifact bytes and restart persistence. It does not call a live model or publish to GitHub. No model-quality or real-issue benchmark result is claimed.

## Local review dashboard

Run `python3 -m code_workflow serve` and open http://127.0.0.1:8130. Select Python source files, enter the pinned target commit and independent HTTP checks, then create a run. The desk displays retrieved context, candidate diff, verification evidence, approval packet and saved history. Execution requires explicit consent; publication requires the matching approved Relay artifact.

This is a separate, single-owner loopback desk, not a multi-user deployment or a page inside Orbit's existing web app. Credentials remain in the server environment. Host/origin checks, a per-process request token, bounded JSON bodies and a restrictive content security policy protect its HTTP boundary. Keep the server running while using the desk.

## Responsibilities

| Component | Responsibility |
|---|---|
| Orbit `code_workflow` | Explicit source snapshots, AST excerpts, BM25 retrieval, structured replacement proposals, durable state and publication coordination |
| Proof | Run reviewed baseline and candidate in separate restricted containers against the same HTTP contracts |
| Relay | Show the exact publication packet; deliver it as a JSON artifact only after owner approval |
| GitHub | Store the candidate on a new branch and create a draft PR; no merge or deployment |

The controller never calls Relay's owner-decision endpoint. Approval of the JSON artifact is explicitly described as authorization for the included draft-PR action. Relay itself does not have a native GitHub tool: this local controller enforces the downstream publication policy using the approved artifact. Its GitHub credential is separate from Relay's scoped key. This is a local trust boundary, not protection against an operating-system administrator or another process holding those credentials.

## Requirements

- Python 3.11+; the coordinator uses only the standard library.
- Ollama on `127.0.0.1:11434`, with an already installed model.
- Proof on `127.0.0.1:8100`, with its Docker runner built and running.
- Relay API and worker on `127.0.0.1:8080`; create a scoped agent with only `save_file` permission in Relay's owner UI.
- For publication, an operator-provided GitHub token limited to the intended repository and required contents/PR permissions. Set `GITHUB_TOKEN` and `RELAY_API_KEY` privately in the process environment; never put them in a specification or commit them.

The fixed loopback destinations prevent repository/model text from choosing a network endpoint. The HTTP client rejects redirects and ignores proxy environment variables. Source is sent to local Ollama and Proof. Exact reviewed changes and the PR description are sent to GitHub only during publication. The private workflow database contains source snapshots, issues, patches and receipts; it does not store tokens.

## Run a workflow

Use your own small FastAPI project. Explicitly list its required Python modules in a spec JSON; no recursive upload, imports, dependency installation or shell command is performed by the coordinator. Include all modules needed by the entrypoint. Proof's existing runner dependency limitations still apply.

Start from `examples/code-workflow/spec.json`. Replace its repository and commit placeholders with a real repository you own and the exact current base commit. The selected source must match that commit. The example is intentionally not publishable unchanged. Review the HTTP expectations yourself; the patch-generating model cannot edit these checks.

From the Orbit repository root:

```sh
python3 -m code_workflow init --root /absolute/path/to/project --spec /absolute/path/to/spec.json
python3 -m code_workflow generate RUN_ID --model qwen3:1.7b
python3 -m code_workflow show RUN_ID --full
```

Review the full source, replacement diff and independent HTTP checks. `generate` makes one bounded model call (48,000-character context, 4,096 generated-token setting); invalid output stops the run. A valid Python syntax tree is not a security or correctness verdict. The baseline and project directory remain unchanged.

Copy the displayed `proof_digest` only after review:

```sh
python3 -m code_workflow verify RUN_ID --confirm EXACT_PROOF_DIGEST
python3 -m code_workflow poll RUN_ID
```

`poll` is one status read, not an endless loop. Repeat when Proof has progressed. A run advances only if every candidate check passes, the sealed input matches, and at least one baseline failure improves. An incomplete run, regression or suite that passes unchanged blocks publication. This is useful evidence for those contracts, not proof the issue is completely solved.

```sh
python3 -m code_workflow approve RUN_ID
```

This **requests** approval; it does not approve anything. Open Relay, read the exact issue, patch, destination branch, checks summary and publication notice, then approve or reject. Wait for Relay's worker to deliver the JSON artifact.

```sh
python3 -m code_workflow publish RUN_ID
```

Publication checks the live Relay status, exact artifact bytes, one-hour expiry, remote base commit and every selected source file. It preserves executable file modes. It uses a new `orbit-code/RUN_ID` branch and always requests a draft PR. A moved base requires a new run and new verification. No existing branch is overwritten. Approval is rechecked before branch creation. There remains a small unavoidable interval between external checks and writes; this is not a cross-service atomic transaction.

Use `--state-dir /absolute/private/directory` before the command to change the dedicated state location. The default `.code-workflow/` is ignored by Git. Do not use a shared directory: the controller sets owner-only permissions on it.

## Recovery and interruption

| State | Recovery |
|---|---|
| `candidate`, `verifying`, `awaiting_approval` | Reopen the CLI with the same state directory and run ID; continue the next explicit step. |
| `generating`, `generation_failed` | Create a new run; no source or external action was executed. Automatic model retry is intentionally absent. |
| `proof_submitting`, `proof_unknown` | Inspect Proof's UI for the matching digest. Attach its ID with `reconcile-proof RUN_ID --proof-id ID`. The controller verifies the input digest and does not resubmit. |
| `relay_submitting`, `relay_unknown` | Use `resume-relay RUN_ID`; Relay receives exactly the original request and idempotency key. |
| `publishing`, `publish_unknown` | Inspect `show RUN_ID --full` for saved tree/commit/branch IDs and check GitHub. Never automatically replay: the PR may already exist. Manual reconciliation is required. |

SQLite transitions serialize concurrent commands. Events preserve intermediate receipts. The payload hash detects accidental alteration but is not a keyed signature or tamper-proof audit against the local owner. No general exactly-once promise is made for GitHub writes.

## Testing and honest scope

```sh
python3 -m unittest discover -s tests -p 'test_code*.py' -v
```

Tests cover the fake-service success path plus stale hashes, source restrictions, syntax failure, duplicate edits, no-op candidates, retrieval, execution consent, failed checks, missing improvement, approval changes/expiry, remote drift, repeat publication, ambiguous responses and restart persistence. Fakes use the inspected Proof and Relay API contracts. They do not prove those services integrate live or that the model fixes issues.

For offline debugging, `generate RUN_ID --proposal /path/proposal.json` accepts an exact proposal under the same validation. Its history explicitly says `imported-proposal`, not AI-generated. The automated tests use this route where model behavior is irrelevant.

Current boundaries:

- Python source only; existing-file replacements only; at most eight edited files and 24 KB of diff. No test rewrites, dependency changes or GitHub workflow edits.
- AST top-level symbols and import inventory, not a resolved cross-file call graph. Retrieval is BM25, not learned semantic search.
- One proposal attempt, not autonomous iterative repair. No model has credentials or command-execution tools.
- Proof checks HTTP contracts in its existing restricted runner. No arbitrary pytest scripts, custom installations or hostile multi-tenant repository support.
- A standalone local review dashboard and CLI are available; the existing Orbit web navigation is unchanged.
- No independent semantic review, real-issue holdout results, pricing measurements or sustained load results yet.

## Evaluation protocol before a portfolio performance claim

1. Select 20 authorized, reproducible issues with pinned base commits and independent acceptance checks. Keep a separate development set; do not tune on held-out tasks.
2. Record the manifest and its hash before runs. Include negative and unfixable cases, multi-file changes, misleading comments and regression traps.
3. Compare identical models and budgets with a simple single-prompt baseline; predeclare any context-selection differences. Repeat runs and record failures rather than selecting the best attempt.
4. Record issue resolution judged independently, candidate regressions, unsafe-action proposals, abstentions, latency, token usage and actual billed cost if applicable. Local tokens alone do not establish monetary cost.
5. Retain raw proposed patches, Proof digests/results, reviewer judgements and exact model/version information. A passed supplied check is a proxy, not automatic semantic correctness.

This protocol is pending work; a synthetic fixture is not evidence of real-repository success.
