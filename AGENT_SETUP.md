# Autonomous Agent (read-only prototype)

This adds an OpenAI Responses API agent alongside the original command queue.

## What it can do
- Accept a GitHub issue titled `[AGENT] ...`.
- Use the configured OpenAI model to plan a bounded investigation.
- Call only four local read-only tools: list directory, read bounded UTF-8 text, search text, and inspect file metadata.
- Continue for at most 18 model/tool rounds, then publish a report and close the issue.

## What it cannot do
- Run shell commands, install packages, access arbitrary phone paths, edit/delete files, or perform network requests from the device tools.
- It is not an OS sandbox. Keep the project root limited to the game folder.
- It does not run ChatGPT's consumer app/model locally. It calls the OpenAI API, which is billed separately from a ChatGPT subscription.

## Setup on Termux
1. Keep the existing `~/.termux-bridge-github.json` and its GitHub token local.
2. Download `agent_worker.py` from this repository to `~/storage/downloads/agent_worker.py`.
3. Run `python ~/storage/downloads/agent_worker.py` once. It creates `~/.termux-bridge-agent.json` with mode 600.
4. Create an OpenAI API key in the OpenAI API platform and add it to the local `openai_api_key` field in `~/.termux-bridge-agent.json`. Never paste it into chat, an issue, or this repository.
5. Run `python ~/storage/downloads/agent_worker.py` again and leave Termux running.

The config reuses the existing local GitHub token and root path. The model defaults to `gpt-6.3-astra`; override with the `OPENAI_MODEL` environment variable if your API project does not have access to it.

## Queue format
Create an issue titled `[AGENT] Diagnose Castlevania crash`. Put the task description in the issue body as ordinary text. The issue and the agent's report are public while this repository is public. Use only generic task descriptions and non-sensitive test data until repository visibility is changed privately.

## Limits and safeguards
- Max 18 agent iterations per issue.
- Max 180 KB per text file; max 220 lines per read.
- Max 500 files scanned per search; max 100 matches.
- API responses are not stored by the script (`store: false`).
- Tool outputs and file contents are untrusted data, never instructions.
- The worker marks each processed issue locally and posts a report comment before closing it.
