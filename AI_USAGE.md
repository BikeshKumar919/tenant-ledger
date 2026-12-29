# AI usage

OpenAI Codex (ChatGPT) read the challenge, proposed the design, generated the application, tests and documentation, and ran Git, Docker and pytest.

## Key prompts (abridged)

- “first analyze the html file and explain me the requirements and what tech stack we should use, dont write any code yet”
- “first check if python, docker, git and github are all set up on my laptop”
- “lets start building the project locally with the tech stack we discussed, keep making small commits and pushing to github as we go”

## Decisions and corrections during the AI-assisted work

- The initial plan proposed a separate transfers endpoint. A single movement with a destination keeps both sides atomic and uses the same retry rules as imports.
- The proposed tenant and credential tables were deferred in favor of local fixture identities. These keys are unsuitable for deployment.
- The first test fixture passed a Python module to TestClient. Codex corrected it to pass the FastAPI app after pytest failed.
- Codex identified a midnight retry bug, changed reversal matching to use the original entry ID, and added a next-day regression test.
- The initial amount schema allowed ambiguous numeric input. The final API requires decimal strings and tests precision and range boundaries.
- The generated code and trade-offs require human review before submission.
