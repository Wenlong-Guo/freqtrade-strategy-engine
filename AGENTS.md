# Maintaining Freqtrade Strategy Engine

Keep this repository reusable. Store deployment locations, strategy names, objective thresholds, grants and evidence in the host project. Never distribute secrets, workspace data or private job fixtures.

* Treat a frozen task and its receipts as immutable. Add optional fields without changing a legacy manifest digest. Test replay, concurrency, timeouts, interruption and recovery whenever a boundary changes.
* Source the comparison target from the project's frozen policy. A parent identifies lineage. Never substitute one for the other. Keep search, fixed controls and independent release review separate.
* Keep the CLI, the read-only MCP surface, the five skills and their references in sync. Update the skill integrity manifest with `python tools/skill_manifest.py`. Review the diff and run the integrity test.
* Run `python -m unittest discover -s tests`. Test a clean source distribution, rebuild its wheel and check installed skill hashes. Review package contents and run the container smoke test before publication.
* For each recovery or migration keep an old, verified reader and a reversible upgrade path. Exercise failures without dispatching a host's research jobs.
