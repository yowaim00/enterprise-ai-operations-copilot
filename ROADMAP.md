# Learning roadmap

Use the milestones in order. Review working behavior, add relevant checks and docs, and make a local Git commit for each completed milestone. Update estimates as Harsh gains experience with the stack.

1. **V0.1 · Python foundation · Complete.** Ran `health.py` and verified the printed dictionary. Covered the difference between returning and printing a value.
2. **V0.2 · FastAPI · Complete.** Served `GET /health` and verified HTTP 200 and the expected JSON with a live request and an automated API test.
3. **V0.3 · PostgreSQL · Complete.** Seeded synthetic employees and verified the API headcount against the known fixture using a dedicated reader role. The route has an automated test.
4. **V0.4 · LLM integration · Complete.** Connected Magnitude to the terminal script, validated the structured response, verified both live department counts, and tested provider failure.
5. **V0.5 · Document retrieval · Complete.** Ingested Markdown sections and PDF pages into pgvector. Verified extracts with section and page citations.
6. **V0.6 · LangGraph agent · Complete.** Verified the policy, analytics, and general routes. Analytics runs a parameterized count through a read-only account.
7. **V0.7 · Memory and access control · Complete.** Verified JWT login, admin authorization, per-user follow-up context, and first-turn policy caching.
8. **V0.8 · Reliability and evaluation · Complete for the local demo.** Ran unit and integration checks, verified four retrieval and citation questions, and inspected logs, metrics, and trace spans. Database pooling and concurrent-load benchmarks are future work.
9. **V0.9 · Containers and CI · Complete for local verification.** Built and started the Compose stack and ran the same commands used by the checked-in GitHub Actions workflow. A hosted run requires a GitHub remote.
10. **V1.0 · Local demo deployment · Complete.** Deployed the bounded demo to kind and passed its live evaluation. Validated and applied the local Terraform plan, then confirmed no drift. This release is the starting point for the reference features below.

## Reference feature walkthrough

Study the corresponding reference code, explain the behavior, then build and test one small slice in our implementation.

1. **Hybrid routing · Complete for supported demo questions.** Added weighted rules with the reference's thresholds, a three-way model classifier for ambiguous cases, and route-method reporting. Verified clear, ambiguous, and misclassified examples.
2. **Grounded policy answers - Complete for the supported demo questions.** Added semantic indexing, retrieval, context building, generation, evidence checking, and citations. Verified the local model-enabled HTTP preview. Broader applicability and hallucination cases remain for evaluation in milestone 5.
3. **Read-only analytics - Complete for the supported demo schema.** Added schema-aware SQL generation, structural and intent guardrails, result limits, read-only execution, result-based answers, and SQL/rows in the chat response. Verified local comparison, names, unsupported salary, and write rejection, including Harsh's manual preview checks.
4. **User-facing demo - Complete for supported flows.** Added database-backed authentication and a Streamlit chat with per-session history, follow-up support, new-conversation reset, route/method, citations and SQL result tables. Verified the UI through live AppTest and Harsh's manual questions.
5. **Verification and release.** Round 4 reached 36/40 strict passes (90%), four partials, zero failures, 40/40 correct routes, and intact fixtures. Local checkpoint `c9d80cf` is complete. Phase 2 added the opt-in multi-tool agent (`USE_TOOL_AGENT=1`), model-agnostic LLM client, structured Redis `session_state`, stricter guardrails, `qa_dec24_eval.py`, and the `Q10` unit-mismatch scope guard (`47/47` unit tests passing; Dec 24 FAILs `21 -> 14`, failed tool calls `14 -> 1`, `0` unsafe writes/`model_unavailable`). Keep `USE_TOOL_AGENT` opt-in on local LFM3-1.7B. Next: benchmark a larger OpenAI-compatible model via `LLM_BASE_URL`/`LLM_MODEL`, make a clean local commit, and prepare the portfolio release. GitHub publication and billable cloud provisioning require Harsh's approval.

After the reference feature walkthrough, choose one original operations extension with a measurable outcome.
