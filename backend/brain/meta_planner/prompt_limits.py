"""How much file and dependency content one agent call may carry. Shared by
the engine, which enforces it (`engine.agent_call.build_user_message`), and
the pre-run estimate, which copies it (`estimate.py`)."""

# Per-file cap on approved file content sent to Claude.
MAX_FILE_CHARS = 20_000

# Total cap across dependency results and file content in one prompt: about
# 100,000 tokens. Agents give complete files (Story 6.1), so the last agent
# of a real run needed 222,000 characters.
MAX_EMBEDDED_CHARS = 400_000
