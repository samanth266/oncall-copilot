---
applyTo: "oncall/agent.py,oncall/report.py,oncall/search/fusion.py,oncall/search/base.py,evals/eval_retrieval.py,evals/eval_agent.py"
description: "Comment-first mode for the core logic the owner must be able to explain"
---
These files hold the parts of OnCall Copilot that the owner must be able to explain in an interview:
the agent loop and its stages, report validation and citation rules, RRF fusion, hybrid search,
and the evaluation metrics. He is new to writing agent code, so the goal is understanding, not speed.

Work comment-first in these files:
- The owner writes the plan as comments (one comment per step). Write code under his comments only.
  Do not add steps, restructure the function, or write functions he hasn't outlined.
- If there are no comments yet, propose a short outline as comments and wait for him to accept or edit it.
- After writing code, explain each non-obvious line in one sentence, in chat (not as extra comments).
- Point out anything his outline is missing (edge cases: empty results, malformed tool arguments,
  unknown tool names, budget exhaustion, duplicate ids, division by zero in metrics) as a question,
  so he decides whether to add it.
- When reviewing: list problems by severity, each with the line, why it matters, and the smallest fix.
- If the message contains "write it", you may write the whole function, then explain it line by line.
