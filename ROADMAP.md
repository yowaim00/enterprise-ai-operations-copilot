# Learning roadmap

Use the milestones in order. Review working behavior, add relevant checks and docs, and make a local Git commit for each completed milestone. Update estimates as Harsh gains experience with the stack.

1. **V0.1 · Python foundation · Complete.** Ran `health.py` and verified the printed dictionary. Covered the difference between returning and printing a value.
2. **V0.2 · FastAPI · Complete.** Served `GET /health` and verified HTTP 200 and the expected JSON with a live request and an automated API test.
3. **V0.3 · PostgreSQL · Complete.** Seeded synthetic employees and verified the API headcount against the known fixture using a dedicated reader role. The route has an automated test.
4. **V0.4 · LLM integration · Complete.** Connected Magnitude to the terminal script, validated the structured response, verified both live department counts, and tested provider failure.
5. **V0.5 · Document RAG · Next.** Ingest a test document into pgvector, retrieve the relevant page, and answer a policy question with a verifiable citation.
6. **V0.6 · LangGraph agent · Planned.** Route policy, analytics, and general questions to the intended path and verify each route with fixtures. Review defensive SQL validation.
7. **V0.7 · Memory and access control · Planned.** Verify follow-up context, first-turn cache behavior, JWT handling, and an admin-only API operation.
8. **V0.8 · Reliability and evaluation · Planned.** Run unit and integration tests, record retrieval and answer quality, then trace a request through logs, metrics, and spans. Revisit database pooling and transaction behavior when testing concurrent requests.
9. **V0.9 · Containers and CI · Planned.** Start the required services with Compose and have CI build and test the project.
10. **V1.0 · Deployment · Planned.** Deploy to a local Kubernetes cluster and validate a Terraform plan. Cloud provisioning requires a separate decision from Harsh.

After the core works, choose one operations extension with a measurable outcome, such as synthetic CRM ingestion and KPI reporting. MCP, n8n, approval flows, and other integrations can follow when a concrete use case needs them.
