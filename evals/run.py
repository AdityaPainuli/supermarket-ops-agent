"""Eval runner: fresh seeded DB per case, real agent, three check kinds.

    .venv/bin/python -m evals.run                 # all cases
    .venv/bin/python -m evals.run -k khata        # filter by name
    .venv/bin/python -m evals.run --no-judge      # deterministic checks only

Each case boots an isolated store, replays the owner's turns through the real
StoreAgent (same code path as Telegram, minus the transport), then asserts on
DB end-state, reply/artifacts/tool-trace, and — for behavioral criteria — an
LLM judge over the transcript. Results land in evals/results.json.
"""

import argparse
import asyncio
import json
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, TextBlock, query

from src.agent import StoreAgent
from src.store import db as dbmod
from src.store.seed import seed_if_empty
from evals.cases import CASES

CHAT = "eval"


@dataclass
class Ctx:
    replies: list = field(default_factory=list)
    transcript: list = field(default_factory=list)
    tool_calls: list = field(default_factory=list)
    artifacts: list = field(default_factory=list)


def _setup_presell():
    """A couple of finalized sales so reports/invoices have data."""
    from src.tools import billing
    conn = dbmod.get_db()
    pid = lambda n: conn.execute("SELECT id FROM products WHERE name=?", (n,)).fetchone()["id"]
    d = billing.create_bill(CHAT)["bill_id"]
    billing.add_bill_item(d, pid("Loose Sugar"), 2)
    billing.add_bill_item(d, pid("Butter"), 1)
    billing.finalize_bill(d, "upi", payment_ref="UPI-EVAL-1")
    d = billing.create_bill(CHAT)["bill_id"]
    billing.add_bill_item(d, pid("Parle-G Gold Biscuits"), 3)
    billing.finalize_bill(d, "cash")


SETUPS = {"presell": _setup_presell}


async def _judge(transcript: list, criterion: str) -> tuple[bool, str]:
    convo = "\n".join(f"OWNER: {u}\nAGENT: {a}" for u, a in transcript)
    prompt = (
        "You are grading a kirana-store agent's behavior in the conversation below.\n\n"
        f"{convo}\n\nCriterion: {criterion}\n\n"
        "Reply with exactly PASS or FAIL: <one-line reason>."
    )
    text = ""
    async for msg in query(prompt=prompt, options=ClaudeAgentOptions(
        model="claude-haiku-4-5-20251001", max_turns=1, setting_sources=[],
        allowed_tools=[], system_prompt="You are a strict, terse evaluator.",
    )):
        if isinstance(msg, AssistantMessage):
            text = "".join(b.text for b in msg.content if isinstance(b, TextBlock))
    verdict = text.strip()
    return verdict.upper().startswith("PASS"), verdict


async def run_case(case: dict, use_judge: bool) -> dict:
    started = time.time()
    failures: list[str] = []
    tmp = tempfile.mkdtemp(prefix=f"eval-{case['name']}-")
    dbmod.configure(f"{tmp}/store.db")
    import os
    os.environ["ARTIFACTS_DIR"] = f"{tmp}/artifacts"
    seed_if_empty(dbmod.get_db())
    if case.get("setup"):
        SETUPS[case["setup"]]()

    agent = StoreAgent()
    ctx = Ctx()
    try:
        for turn in case["turns"]:
            if turn == "/new":
                await agent.reset(CHAT)
                continue
            reply, files = await agent.turn(CHAT, turn)
            ctx.replies.append(reply)
            ctx.transcript.append((turn, reply))
            ctx.tool_calls.extend(agent.last_tool_calls)
            ctx.artifacts.extend(files)

        conn = dbmod.get_db()
        if case.get("db"):
            for i, ok in enumerate(case["db"](conn)):
                if not ok:
                    failures.append(f"db check #{i + 1} failed")
        if case.get("reply") and not case["reply"](ctx):
            failures.append("reply check failed")
        for name in case.get("tools_used", []):
            if name not in ctx.tool_calls:
                failures.append(f"expected tool call: {name}")
        if case.get("judge") and use_judge:
            passed, verdict = await _judge(ctx.transcript, case["judge"])
            if not passed:
                failures.append(f"judge: {verdict}")
    except Exception as e:  # noqa: BLE001 — a crashed case is a failed case
        failures.append(f"exception: {type(e).__name__}: {e}")
    finally:
        await agent.shutdown()
        dbmod.configure(None)

    return {
        "name": case["name"],
        "passed": not failures,
        "failures": failures,
        "seconds": round(time.time() - started, 1),
        "transcript": ctx.transcript,
        "tool_calls": ctx.tool_calls,
    }


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("-k", "--filter", default="", help="substring filter on case name")
    ap.add_argument("--no-judge", action="store_true", help="skip LLM-judge checks")
    args = ap.parse_args()

    cases = [c for c in CASES if args.filter in c["name"]]
    print(f"running {len(cases)} eval case(s)\n")
    results = []
    for case in cases:
        result = await run_case(case, use_judge=not args.no_judge)
        results.append(result)
        mark = "PASS" if result["passed"] else "FAIL"
        print(f"  {mark}  {result['name']} ({result['seconds']}s)")
        for f in result["failures"]:
            print(f"        - {f}")

    passed = sum(r["passed"] for r in results)
    print(f"\n{passed}/{len(results)} passed")
    out = Path("evals/results.json")
    if args.filter and out.exists():
        # A filtered rerun updates its cases in place instead of clobbering
        # the full suite's results.
        merged = {r["name"]: r for r in json.loads(out.read_text())}
        merged.update({r["name"]: r for r in results})
        payload = [merged[c["name"]] for c in CASES if c["name"] in merged]
    else:
        payload = results
    out.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    print("details: evals/results.json")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
