
# Repository Instructions

Before implementing any task:

1. Read PROJECT_CONTEXT.md.
2. Inspect existing implementation and relevant tests.
3. Identify the active story and its dependencies.
4. Preserve established naming conventions and architectural decisions.

## Development standards

- Follow existing Ruff and Pyright configurations.
- Use explicit type annotations.
- Prefer guard clauses and early returns.
- Minimize nested conditionals and unnecessary else branches.
- Prefer early returns over break where appropriate.
- Avoid unnecessary continue statements.
- Use small, focused functions.
- Use UTC-aware timestamps.
- Use Decimal for monetary calculations.
- Use explicit database transaction boundaries.
- Enforce critical business invariants at the database level.
- Never share SQLAlchemy sessions across concurrent operations.
- Do not swallow exceptions.
- Avoid premature abstractions and unnecessary dependencies.
- Write tests alongside business logic.
- Do not modify unrelated modules.

## Workflow

- Implement one requested story at a time.
- Create files and directories only when needed.
- Run relevant tests, linting and type checks.
- Report implementation decisions and verification results.
- Do not claim completion when tests have not been executed.
- Do not commit or push changes unless explicitly requested.

If requirements are ambiguous or conflict with the existing API contract,
identify the conflict before making breaking changes.
