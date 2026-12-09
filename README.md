# Freqtrade Strategy Engine

Freqtrade Strategy Engine is a toolkit for reproducible, iterative Freqtrade research. It is designed to serve strategy repositories through the `fse` CLI, an MCP service, and Agent Skills.

Each research task defines a goal, a baseline, and acceptance criteria. Every iteration records its hypothesis, candidate, parameters, and execution inputs before it runs. A durable store keeps the evidence needed to resume work and explain the outcome. Projects choose a local SQLite database or a PostgreSQL database they manage.

The project is under development.
