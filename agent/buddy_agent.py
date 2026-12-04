"""Buddy agent: talks to Claude and runs the starter tools in a bounded loop.

How it works (one run):
  1. Send Claude the system prompt, the user's task, the selected case, and
     the three tool descriptions (the two supplied tools plus our
     analyze_complexity tool from complexity_tool.py).
  2. Claude replies with either a tool request or a final report.
  3. For a tool request: validate the tool name and case ID, run the real
     tool from tools.py, record the result, and send it back to Claude.
  4. Repeat until Claude writes the report or a limit is reached.

The model never runs anything itself. This file decides what actually runs.

Quick test from the project folder:
    python agent/buddy_agent.py calculator
"""
import json
import os
import sys
import re
from datetime import datetime
from pathlib import Path

import anthropic

# tools.py lives one folder up (the project root), so make it importable.
AGENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = AGENT_DIR.parent
sys.path.insert(0, str(PROJECT_ROOT))
import tools
from tools import TOOL_DESCRIPTIONS, inspect_case, run_checks  # noqa: E402

sys.path.insert(0, str(AGENT_DIR))
from complexity_tool import TOOL_DESCRIPTION as COMPLEXITY_TOOL, analyze_complexity  # noqa: E402

# Our own extra cases live in personal_tests/ so the supplied files stay untouched.
# This tells the supplied tools where to find them.
PERSONAL_CASES_FILE = PROJECT_ROOT / "personal_tests" / "cases.json"
if PERSONAL_CASES_FILE.exists():
    tools.CASES.update(json.loads(PERSONAL_CASES_FILE.read_text(encoding="utf-8")))

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
MODEL = "claude-opus-5-5"
MAX_TOOL_CALLS = 4      # assignment limit: at most 4 tool executions per run
MAX_MODEL_CALLS = 5     # assignment limit: at most 5 model calls per run
MODEL_TIMEOUT_SECONDS = 60  # give up on one model call after this long
SUPPORTED_CASES = ["calculator", "task_counter", "average", "duplicate_finder"]
REQUIRED_TOOLS = {"inspect_case", "run_checks", "analyze_complexity"}  # evidence needed before a report
TOOL_FUNCTIONS = {"inspect_case": inspect_case, "run_checks": run_checks,
                  "analyze_complexity": analyze_complexity}

SYSTEM_PROMPT_FILE = AGENT_DIR / "system_prompt.txt"

# Used only until you write your own system_prompt.txt (Step 2 of the assignment).
PLACEHOLDER_PROMPT = """You are a helpful assistant that investigates a small Python program for a beginner.
Use inspect_case to read the requirements, source, and tests, and run_checks to run the tests.
Base every claim on the tool results. Never invent a bug, and never say a test passed unless run_checks shows it passed.
Finish with a short report: case and relevant requirement, test status with a short output excerpt,
most important finding, suggested next step, and one limitation."""


def load_system_prompt():
    """Read system_prompt.txt, skipping lines that start with # (notes to yourself).

    Falls back to the placeholder if the file is missing or has no real text yet.
    """
    if SYSTEM_PROMPT_FILE.exists():
        lines = SYSTEM_PROMPT_FILE.read_text(encoding="utf-8").splitlines()
        prompt = "\n".join(ln for ln in lines if not ln.lstrip().startswith("#")).strip()
        if prompt:
            return prompt
    return PLACEHOLDER_PROMPT

# ---------------------------------------------------------------------------
# Tool definitions for Claude
# ---------------------------------------------------------------------------
def build_tools():
    """Turn the starter's TOOL_DESCRIPTIONS into Claude's tool format.

    Adds a required "reason" field so every tool request comes with a short,
    checkable explanation for the activity trace. The real tools ignore it.
    """
    tools = []
    case_param = {"type": "object", "properties": {"case_id": {"type": "string"}}, "required": ["case_id"]}
    for desc in TOOL_DESCRIPTIONS + [{**COMPLEXITY_TOOL, "parameters": case_param}]:
        schema = json.loads(json.dumps(desc["parameters"]))  # deep copy
        schema["properties"]["reason"] = {
            "type": "string",
            "description": "One short sentence: why you are calling this tool now.",
        }
        schema["required"] = ["case_id", "reason"]
        schema["properties"]["case_id"]["enum"] = SUPPORTED_CASES
        schema["additionalProperties"] = False
        tools.append({
            "name": desc["name"],
            "description": desc["description"],
            "input_schema": schema,
            "strict": True,
        })
    return tools

# ---------------------------------------------------------------------------
# Reading the real test outcome
# ---------------------------------------------------------------------------
def checks_outcome(result):
    """Classify a run_checks result as passed, not_passed, or did_not_run.

    pytest exit code 0 = all passed; 1 = tests ran and at least one failed.
    Anything else (timeout, pytest missing, collection error) means the tests
    did not really run, which is NOT evidence of a bug in the sample program.
    """
    if result.get("status") == "timeout":
        return "timeout"
    if result.get("exit_code") == 0:
        return "passed"
    if result.get("exit_code") == 1 and " failed" in result.get("output", ""):
        return "not_passed"
    return "did_not_run"


def claimed_outcome(report):
    """What the model wrote after 'TEST STATUS:' in its report, or None."""
    match = re.search(r"^\W*TEST STATUS\W*(.+)$", report or "", flags=re.MULTILINE | re.IGNORECASE)
    if not match:
        return None
    line = match.group(1).lower().replace("_", " ")
    for phrase, outcome in (("not passed", "not_passed"), ("did not run", "did_not_run"),
                            ("timeout", "timeout"), ("passed", "passed")):
        if phrase in line:
            return outcome
    return line.strip()

# ---------------------------------------------------------------------------
# Running one tool safely
# ---------------------------------------------------------------------------
def execute_tool(name, tool_input, selected_case):
    """Validate and run one tool.

    Returns (result_dict, is_error, executed). "executed" is False when the
    request was rejected before anything ran, so it doesn't use up the limit.
    """
    if name not in TOOL_FUNCTIONS:
        return {"error": f"Unknown tool '{name}'. Use one of: {', '.join(TOOL_FUNCTIONS)}."}, True, False

    case_id = tool_input.get("case_id") if isinstance(tool_input, dict) else None
    if case_id not in SUPPORTED_CASES:
        return {"error": f"Unsupported case ID '{case_id}'. Choose one of {SUPPORTED_CASES}."}, True, False
    if case_id != selected_case:
        # Keeps evidence from a different case out of this run's report.
        return {"error": f"This run is about '{selected_case}', not '{case_id}'."}, True, False

    try:
        result = TOOL_FUNCTIONS[name](case_id)
    except Exception as exc:  # the tool itself failed to start
        return {
            "error": f"The {name} tool failed to run: {exc}",
            "note": "This is a tool problem, NOT evidence of a bug in the sample program.",
        }, True, True

    if name == "run_checks":
        result["outcome"] = checks_outcome(result)
        if result["outcome"] == "timeout":
            result["note"] = "The tests started but did not finish in time. This is NOT a pass and NOT a confirmed bug."
        elif result["outcome"] == "did_not_run":
            result["note"] = "The tests could not start. This is a tool problem, NOT evidence about the program."
    return result, False, True


def short_preview(name, result):
    """A one-line summary of a tool result for the activity trace."""
    if "error" in result:
        return result["error"]
    if name == "inspect_case":
        return f"Read {len(result['requirements'])} requirements, the source code, and the tests."
    if name == "run_checks":
        lines = [ln for ln in result.get("output", "").strip().splitlines() if ln.strip()]
        last = lines[-1] if lines else "(no output)"
        return f"outcome={result.get('outcome')}, exit_code={result.get('exit_code')}: {last}"
    if name == "analyze_complexity":
        found = ", ".join(f"{f['function']} {f['big_o']}" for f in result.get("functions", []))
        return f"Big-O estimates: {found or '(no functions found)'}"
    return str(result)[:200]


# ---------------------------------------------------------------------------
# The agent loop
# ---------------------------------------------------------------------------
SECRETS_FILE = PROJECT_ROOT / ".streamlit" / "secrets.toml"


def read_api_key():
    """Find the API key: the ANTHROPIC_API_KEY environment variable first,
    then the ANTHROPIC_API_KEY line in .streamlit/secrets.toml (git-ignored)."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if key:
        return key
    if SECRETS_FILE.exists():
        for line in SECRETS_FILE.read_text(encoding="utf-8").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() == "ANTHROPIC_API_KEY":
                return value.strip().strip('"').strip("'")
    return None


def make_client(api_key=None):
    """Create the Claude client using the given key, or the one from read_api_key()."""
    key = api_key or read_api_key()
    if not key:
        raise anthropic.AnthropicError(
            "No API key found. Add ANTHROPIC_API_KEY to .streamlit/secrets.toml.")
    return anthropic.Anthropic(api_key=key, timeout=MODEL_TIMEOUT_SECONDS, max_retries=0)


def run_buddy(case_id, task, client=None):
    """Run one bounded investigation.

    Returns a dict:
      trace  - list of steps (action, reason, result preview, what happens next)
      report - the final report text, or None
      error  - a friendly error message, or None
      tool_calls / model_calls - counts used
    """
    run = {
        "case_id": case_id,
        "task": task,
        "model": MODEL,
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "trace": [],
        "report": None,
        "warnings": [],
        "error": None,
        "tool_calls": 0,
        "model_calls": 0,
    }

    if case_id not in SUPPORTED_CASES:
        run["error"] = f"Unsupported case '{case_id}'. Choose one of {SUPPORTED_CASES}."
        return run

    try:
        client = client or make_client()
    except anthropic.AnthropicError as exc:
        run["error"] = f"The model service is not configured: {exc}"
        return run

    tools = build_tools()
    system_prompt = load_system_prompt()
    used_tools = set()
    real_outcome = None     # what the last real test run showed
    messages = [{
        "role": "user",
        "content": f"Selected case: {case_id}\n\nTask: {task}",
    }]

    while run["model_calls"] < MAX_MODEL_CALLS:
        # ---- 1. Ask the model what to do next ----
        try:
            response = client.messages.create(
                model=MODEL,
                max_tokens=16000,
                system=system_prompt,
                tools=tools,
                messages=messages,
                output_config={"effort": "medium"},
            )
        except anthropic.AuthenticationError:
            run["error"] = "The model service rejected the API key. Check the key in your settings."
            return run
        except anthropic.RateLimitError:
            run["error"] = "The model service is busy or the usage limit was reached. Try again shortly."
            return run
        except anthropic.APITimeoutError:
            run["error"] = "The model service took too long to answer. Try again shortly."
            return run
        except anthropic.APIConnectionError:
            run["error"] = "Could not reach the model service. Check your internet connection."
            return run
        except anthropic.APIStatusError as exc:
            run["error"] = f"The model service returned an error ({exc.status_code}). Try again later."
            return run
        except Exception as exc:  # anything unexpected: report it, never crash the app
            run["error"] = f"The model service could not answer ({type(exc).__name__}). Try again later."
            return run
        run["model_calls"] += 1

        # Keep the whole reply (including any thinking blocks) in the history.
        messages.append({"role": "assistant", "content": response.content})

        if response.stop_reason == "refusal":
            run["error"] = "The model declined this request."
            return run
        if response.stop_reason == "max_tokens":
            run["error"] = "The model's reply was cut off before it finished."
            return run

        tool_requests = [b for b in response.content if b.type == "tool_use"]

        # ---- 2a. No tool requested: this is the final answer ----
        if not tool_requests:
            text = "\n".join(b.text for b in response.content if b.type == "text").strip()
            missing = REQUIRED_TOOLS - used_tools
            if missing and run["tool_calls"] < MAX_TOOL_CALLS:
                # Don't accept a report without evidence: send the model back.
                run["trace"].append({
                    "action": "final answer (rejected)",
                    "reason": "Tried to conclude before gathering evidence.",
                    "result": f"Missing evidence from: {', '.join(sorted(missing))}",
                    "next": "Asked the model to gather the missing evidence first.",
                })
                messages.append({
                    "role": "user",
                    "content": "Before writing the report, you must call: "
                               + ", ".join(sorted(missing)) + ".",
                })
                continue
            run["report"] = text or "(The model returned an empty report.)"
            if missing:
                run["warnings"].append(
                    "This report was written WITHOUT usable evidence from "
                    + ", ".join(sorted(missing)) + ". Treat it as incomplete: any test status "
                    "or finding in it was not confirmed by a real result.")
            claimed = claimed_outcome(text)
            if real_outcome and claimed != real_outcome:
                # Never let the report's wording override the real test result.
                run["warnings"].append(
                    f"The report's TEST STATUS reads '{claimed}', but the real test run was "
                    f"'{real_outcome}'. Trust the Observed evidence tab.")
            run["trace"].append({
                "action": "final report",
                "reason": "Evidence gathered.",
                "result": "Report written.",
                "next": "Done.",
            })
            return run

        # ---- 2b. Run each requested tool and send the results back ----
        tool_results = []
        for block in tool_requests:
            tool_input = block.input if isinstance(block.input, dict) else {}
            reason = tool_input.get("reason", "(no reason given)")

            if run["tool_calls"] >= MAX_TOOL_CALLS:
                result, is_error = {"error": "Tool limit reached. Write the report now."}, True
            elif block.name in used_tools:
                # Already have good evidence from this tool: refuse the repeat, run nothing.
                result, is_error = {"error": f"You already have a successful {block.name} result. "
                                             "Use it instead of calling the tool again."}, True
            else:
                result, is_error, executed = execute_tool(block.name, tool_input, case_id)
                if executed:
                    run["tool_calls"] += 1
                # A timed-out test run is not real test evidence.
                if not is_error and result.get("outcome") not in ("timeout", "did_not_run"):
                    used_tools.add(block.name)
                if not is_error and block.name == "run_checks":
                    real_outcome = result["outcome"]
            run["trace"].append({
                "action": f"{block.name}({tool_input.get('case_id')})",
                "reason": reason,
                "result": short_preview(block.name, result),
                "raw_result": result,
                "next": "Sent this result back to the model.",
            })
            tool_results.append({
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": json.dumps(result),
                "is_error": is_error,
            })

        # All results go back together in one user message.
        messages.append({"role": "user", "content": tool_results})

    run["error"] = (f"Stopped after {MAX_MODEL_CALLS} model calls without a final report. "
                    "No conclusion was reached.")
    return run


# ---------------------------------------------------------------------------
# Saving runs (for the "Replay a saved run" feature)
# ---------------------------------------------------------------------------
REPLAY_DIR = PROJECT_ROOT / "replays"
def save_run(run, path):
    """Save a finished run to a JSON file so it can be replayed later."""
    Path(path).write_text(json.dumps(run, indent=2), encoding="utf-8")


def load_run(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Command-line test
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    case = sys.argv[1] if len(sys.argv) > 1 else "calculator"
    result = run_buddy(case, "Investigate this program and explain the most important result to a beginner.")
    for i, step in enumerate(result["trace"], 1):
        print(f"{i}. {step['action']}\n   why:    {step['reason']}\n"
              f"   result: {step['result']}\n   next:   {step['next']}")
    print(f"\nModel calls: {result['model_calls']}  Tool calls: {result['tool_calls']}")
    print("\nERROR: " + result["error"] if result["error"] else "\n" + result["report"])
    for warning in result["warnings"]:
        print("WARNING: " + warning)
    if result["report"] and "--save" in sys.argv:
        REPLAY_DIR.mkdir(exist_ok=True)
        save_run(result, REPLAY_DIR / f"{case}.json")
        print(f"\nSaved to replays/{case}.json")
