# AGENTS.md

1. Follow the S01 First strategy.
2. Complete and verify P0 before implementing P1 or P2.
3. Never hardcode expected OEE or production results into application logic.
4. Use participant datasets only. Do not inspect or use jury materials.
5. Perform all numerical calculations using deterministic application code.
6. AI must classify textual evidence, not calculate production metrics.
7. Never invent missing production data.
8. Preserve original source records and timestamps.
9. Keep AI suggestions separate from human decisions.
10. Never count overlapping descriptions of the same downtime twice.
11. Use Test-Driven Development for critical business logic.
12. Run relevant tests before marking a task complete.
13. Never expose API keys, passwords, or confidential information.
14. Do not introduce paid services without explicit project owner approval.
15. Keep README and project documentation up to date.
16. Follow docs/CHECKLIST.md as the project acceptance checklist.
17. Do not expand the project scope without approval.
18. Prefer simple, maintainable and reproducible solutions.
19. Do not fabricate AI results or claim unverified functionality.
20. Apply Superpowers workflows for planning, testing, debugging and code review.

## Maintainer guidance

- Add short comments where the source or meaning of a business metric is not evident. Reference the backend calculation, API field and database source. Keep presentation code free of duplicate business calculations.
- Update relevant documentation and examples when changing metrics, API contracts, schemas or operating instructions.
