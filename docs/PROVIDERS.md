# Model providers

ALVIONTA Core v0.3 supports a small, typed text adapter interface. The bundled adapters implement a single direct request each; none makes a network request on construction or import. The scheduler remains standard-library-only.

| Adapter | Protocol | Credential |
| --- | --- | --- |
| `OpenAIAdapter` | [OpenAI Responses API](https://developers.openai.com/api/docs/guides/text) | `OPENAI_API_KEY` |
| `ClaudeAdapter` | [Anthropic Messages API](https://platform.claude.com/docs/en/api/messages/create), API version 2026-10-21 | `ANTHROPIC_API_KEY` |
| `ChatAdapter("deepseek")` | [DeepSeek Chat Completions](https://api-docs.deepseek.com/api/create-chat-completion/) | `DEEPSEEK_API_KEY` |
| `ChatAdapter("ollama")` | [Local Ollama OpenAI-compatible endpoint](https://docs.ollama.com/api/openai-chat-completions) at 127.0.0.1 | None |
| `MockAdapter` | Local fixture | None |

The OpenAI, Claude, DeepSeek, and Ollama protocol shapes have offline fixture tests; the localhost HTTP transport and non-following of redirects are tested against a synthetic server. Live provider responses and real model availability have **not** been verified. Set the exact model ID supported by your own provider account. Do not use these adapters to claim billing savings or a production SLA.

## Free demonstration

```sh
python -m examples.model_workflow
```

To explicitly permit **one** real, potentially billable synthetic prompt, supply a persistent database (to retain uncertain outcomes), a model ID, budget and positive reservation. Export the corresponding key privately before running; never commit your key. Choose reservation units based on your own conservative cost estimate. A one-unit reservation does not mean one token, one cent or a maximum bill.

```sh
python -m examples.model_workflow --provider openai --model YOUR_MODEL_ID --live --database openai-demo.sqlite --reserve 100 --budget 100
python -m examples.model_workflow --provider claude --model YOUR_CLAUDE_MODEL_ID --live --database claude-demo.sqlite --reserve 100 --budget 100
python -m examples.model_workflow --provider deepseek --model YOUR_MODEL_ID --live --database deepseek-demo.sqlite --reserve 100 --budget 100
python -m examples.model_workflow --provider ollama --model YOUR_LOCAL_MODEL_ID --live --database ollama-demo.sqlite --reserve 100 --budget 100
```

These are opt-in examples, not tests to run automatically. The example records the run ID before the call. Use a trusted local Ollama instance with a downloaded model if choosing Ollama. The adapter does not pull models. All four live variants may use resources; remote APIs may charge your account. An error is not proof that the request was never processed.

## Python integration

```python
from alvionta_core import Queue, TaskSpec
from alvionta_core.providers import ModelRoute, MockAdapter, dispatch_model

q = Queue("workflow.sqlite")
run_id = q.create_run([
    TaskSpec("review", payload={"route": "reviewer", "prompt": "Review a synthetic example."},
             reserve=5, requires_approval=True)
], budget=5)

routes = {"reviewer": ModelRoute(MockAdapter(), "mock", max_output_tokens=128)}
# Your real application authenticates the human and displays the approved input.
assert q.approval_context(run_id, "review") is not None
q.decide_approval(run_id, "review", approved=True)  # mock approval only
claim = q.claim(run_id, lease_seconds=300)
if claim:
    outcome = dispatch_model(q, claim, routes)
    print(outcome.state)
```

A route maps a fixed, trusted model and adapter to a name. A task selects a configured route and supplies a text prompt; it cannot specify a custom host or credentials. Dependency results are never sent implicitly. Route selection is explicit, not automatic cost-based routing; no fallback occurs after a loss of response.

## Safety contract

- Use positive reservations for all dispatched model tasks, including local models. Before a provider call, an atomic one-shot dispatch marker verifies the live lease, token, stored reservation and payload, pause and review state; concurrent attempts using the same claim are rejected. This is local admission, not a remote exactly-once guarantee.
- The basic transport uses direct HTTPS for remote providers and HTTP only for loopback Ollama. No HTTP redirects, built-in retry loop, background request, tools or streaming. No proxy environment is used. An I/O timeout is not a hard end-to-end deadline.
- A complete supported text result may record response ID and returned usage in task results. Malformed, incomplete, refused, non-success or uncertain outcomes do not replay; the scheduler conservatively enters review or waits for lease recovery. If storage fails after dispatch, the marker remains and the outcome is uncertain.
- Provide appropriate lease duration and coordinate workers. Do not launch a stale worker after approval or dispatch admission. No lease can stop a remote service. Review requires independent evidence and confirmation that the old worker can no longer act.
- No raw provider exception body or secret is returned. Prompts and generated text are stored in the local queue; remote prompts are transmitted to the configured provider only during explicit live execution. The OpenAI request sets `store=false`, which is not a guarantee about all provider-side retention. Consult provider terms for your data.
- Use provider-side quotas and limits where available. Token limits and local reservations are not hard currency limits. Route mappings, worker callers, local model server and transport injection must be trusted. This layer does not authenticate users or prevent a caller from bypassing it.
