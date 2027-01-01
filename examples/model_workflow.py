"""Run a synthetic workflow with a mock or an explicitly enabled text provider."""
import argparse
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from alvionta_core import Queue, TaskSpec
from alvionta_core.providers import ChatAdapter, ClaudeAdapter, MockAdapter, ModelRoute, OpenAIAdapter, dispatch_model


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("mock", "openai", "claude", "deepseek", "ollama"), default="mock")
    parser.add_argument("--model", help="model identifier from the provider")
    parser.add_argument("--database", type=Path, help="persistent local SQLite path")
    parser.add_argument("--live", action="store_true", help="explicitly allow an external/local model call")
    parser.add_argument("--reserve", type=int, help="caller-defined estimated reservation units, not currency")
    parser.add_argument("--budget", type=int, help="caller-defined run budget in the same units")
    parser.add_argument("--max-output-tokens", type=int, default=256)
    args = parser.parse_args()
    if args.provider == "mock":
        adapter = MockAdapter()
        model = args.model or "mock"
        reserve = 1 if args.reserve is None else args.reserve
        budget = 1 if args.budget is None else args.budget
    else:
        if not args.live or not args.model or args.reserve is None or args.budget is None or args.database is None:
            parser.error("live provider requires --live, --model, --reserve, --budget and --database")
        model, reserve, budget = args.model, args.reserve, args.budget
        try:
            if args.provider == "openai":
                adapter = OpenAIAdapter(os.environ["OPENAI_API_KEY"])
            elif args.provider == "claude":
                adapter = ClaudeAdapter(os.environ["ANTHROPIC_API_KEY"])
            elif args.provider == "deepseek":
                adapter = ChatAdapter("deepseek", api_key=os.environ["DEEPSEEK_API_KEY"])
            else:
                adapter = ChatAdapter("ollama")
        except (KeyError, ValueError):
            parser.error("provider credentials/configuration are missing or invalid")
    if not 0 < reserve <= budget <= 2**63 - 1:
        parser.error("use positive reserve <= budget <= 2**63-1")
    route = ModelRoute(adapter, model, args.max_output_tokens)
    with TemporaryDirectory() as temp:
        q = Queue(args.database if args.database else Path(temp) / "demo.sqlite")
        run = q.create_run([TaskSpec("example", payload={"route": args.provider, "prompt": "Describe a reliable task queue in one short sentence."},
                                     reserve=reserve, requires_approval=True)], budget=budget)
        print(json.dumps({"run_id": run, "provider": args.provider, "live": args.provider != "mock"}), flush=True)
        # --live is the operator's explicit approval of this one synthetic prompt;
        # never reuse this automatic approval in a general worker.
        if not q.decide_approval(run, "example", approved=True):
            raise RuntimeError("approval not recorded")
        claim = q.claim(run, lease_seconds=300)
        if claim is None:
            raise RuntimeError("task not claimed")
        outcome = dispatch_model(q, claim, {args.provider: route})
        print(json.dumps({"state": outcome.state, "snapshot": q.snapshot(run),
                          "result": outcome.result.as_dict() if outcome.result else None}, indent=2))
        if outcome.state != "completed":
            raise SystemExit(2)


if __name__ == "__main__":
    main()
