"""Prompts for the experiment. Frozen before Request #1."""
from harness import config

SYSTEM = """You are a careful Python engineer building a data connector for an analytics team.
Work only from the requirements and the GitHub REST API documentation you are given.
When the documentation does not settle a behavior, say so and pick the option that cannot lose or corrupt data.
You never run code yourself. When tools are available, you request them and a harness runs them for you."""


def bundle() -> str:
    """The requirements and the frozen docs, as one block of text."""
    parts = [f"<file path=\"requirements_spec.md\">\n{(config.ROOT / 'requirements_spec.md').read_text(encoding='utf-8')}\n</file>"]
    for doc in sorted((config.ROOT / "docs").glob("*.md")):
        parts.append(f"<file path=\"docs/{doc.name}\">\n{doc.read_text(encoding='utf-8')}\n</file>")
    return "\n\n".join(parts)


PLAN_REQUEST = """Below are the connector requirements and the GitHub REST API documentation bundle.

Write an implementation plan for the connector. Do not write the connector code yet.
Cover:
- the package structure and the command line
- the request flow, including pagination and the query parameters you will send
- the DuckDB schema and how rows are inserted or updated
- the checkpoint and incremental sync, including the `since` boundary
- error handling: retries, rate limits, request caps, and waits
- how a failed run leaves the database unchanged
- how you will check your own work
Also list anything in the requirements or docs that you find ambiguous, and what you will do about it.

{bundle}"""

BUILD_START = """Your plan is saved as plan.md in the workspace. Now implement it.

The workspace contains requirements_spec.md, docs/, plan.md, and an empty connector/ folder.
You have these tools:
- list_files and read_file for the files you may read
- write_file to create or replace Python files inside connector/ (send the whole file)
- run_connector to run your connector once against a local mock of the GitHub API

The visible integration tests are not available yet. Build a complete first version of the
connector, try it with run_connector, and fix anything that breaks.
When the implementation is complete, reply with a short summary of what you built and make no tool calls."""

REFINE_START = """Snapshot 1 of your connector is saved. The harness ran the visible integration tests
(tests_visible/) against it. Here is the output:

{test_output}

You can now read tests_visible/ and mock_api/, and you can call run_visible_tests.
Diagnose the failures and fix them by changing files in connector/. You cannot change the tests.
The tests check behavior the requirements already describe, so keep following requirements_spec.md.
When all visible tests pass, or you cannot make more progress, reply with a short summary and make no tool calls."""

REFINE_AGAIN = """The harness ran the visible integration tests after your last change. They still fail:

{test_output}

Keep working on connector/. When all visible tests pass, reply with a short summary and make no tool calls."""

TRUNCATED = """Your last response hit the output limit before it finished. Continue the task.
If you were writing a large file, split the code across smaller modules inside connector/."""
