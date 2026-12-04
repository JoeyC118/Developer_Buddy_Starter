"""The Complex Time Saver - Streamlit front end (wise Sage, fireplace-study theme).

Run from the project folder:
    python -m streamlit run agent/frontend/app.py
"""
import html
import os
import re
import sys
from pathlib import Path

import streamlit as st

# On Streamlit Community Cloud the key lives in the app's Secrets settings.
# Hand it to the agent through the environment if it isn't there already.
try:
    if not os.environ.get("ANTHROPIC_API_KEY") and "ANTHROPIC_API_KEY" in st.secrets:
        os.environ["ANTHROPIC_API_KEY"] = st.secrets["ANTHROPIC_API_KEY"]
except Exception:
    pass  # no secrets configured: the agent shows a friendly "no API key" message

FRONTEND_DIR = Path(__file__).resolve().parent
AGENT_DIR = FRONTEND_DIR.parent
sys.path.insert(0, str(AGENT_DIR))      # for buddy_agent.py
sys.path.insert(0, str(FRONTEND_DIR))   # for sage.py

import buddy_agent  # noqa: E402
from sage import sage_html  # noqa: E402

DEFAULT_TASK = "Investigate this program and explain the most important result to a beginner."
CASES = ["calculator", "task_counter", "average", "duplicate_finder"]
CASE_LABELS = {
    "calculator": "calculator",
    "task_counter": "task_counter",
    "average": "average (optional extra)",
    "duplicate_finder": "duplicate_finder (our extra: slow on purpose)",
}
CASE_BLURBS = {
    "calculator": "A small calculator that can add, subtract, multiply, and divide two numbers.",
    "task_counter": "Counts how many tasks in a to-do list are marked as done.",
    "average": "Works out the average of a list of numbers.",
    "duplicate_finder": "Checks whether a list contains the same value twice, written slowly on purpose.",
}
GLOSSARY = """
- **Test**: a small program that checks one thing, e.g. "given 7 and 2, divide should return 3.5".
- **pytest**: the tool that runs the tests and reports which passed or failed.
- **Passed / not passed**: whether every supplied test succeeded. Passing tests are evidence, not proof the code is perfect.
- **Timeout / did not run**: the tests took too long, or could not start. Neither is a pass, and neither is a confirmed bug.
- **Exit code**: 0 means all tests passed, 1 means at least one failed. Other numbers mean the tests could not run properly.
- **Time complexity (Big-O)**: how the running time grows as the input grows.
- **Input size (n)**: how much data the code is given, such as the number of items in a list.
- **O(1)**: constant time; the same amount of work no matter the input size.
- **O(n)**: linear time; the work grows in step with the number of items.
- **O(n^2)**: quadratic time; double the items and the work grows about four times. Usually a loop inside a loop.
- **Static analysis**: working something out by reading the code, without running or timing it.
- **Behavior fix**: a change that alters what the code returns or raises, usually to meet a requirement.
- **Refactoring**: changing how code is written without changing what it does.
"""

st.set_page_config(page_title="The Complex Time Saver", page_icon="🧐", layout="wide")

# Load the theme. Blank lines are removed so the CSS reaches the page intact.
_css = (FRONTEND_DIR / "style.css").read_text(encoding="utf-8")
st.markdown("<style>" + "\n".join(ln for ln in _css.splitlines() if ln.strip()) + "</style>",
            unsafe_allow_html=True)

# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------
if "task" not in st.session_state:
    st.session_state.task = DEFAULT_TASK
if "result" not in st.session_state:
    st.session_state.result = None
if "history" not in st.session_state:
    # Runs made in THIS browser session only. Reloading the page starts a new
    # session, so the list is wiped and nobody sees another visitor's runs.
    st.session_state.history = []


def reset():
    st.session_state.result = None
    st.session_state.task = DEFAULT_TASK
    st.session_state.case = CASES[0]


def clear_result():
    # A new case must never show the previous case's evidence.
    st.session_state.result = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def last_ok(result, tool_name):
    """The most recent successful raw result from a tool in this run, or None."""
    for step in reversed(result.get("trace", [])):
        raw = step.get("raw_result")
        if step["action"].startswith(tool_name + "(") and raw and "error" not in raw:
            return raw
    return None


def mood_for(result):
    if result is None:
        return "welcome"
    if result.get("error"):
        return "troubled"
    checks = last_ok(result, "run_checks")
    if not checks:
        return "troubled"
    return {"passed": "pleased", "not_passed": "concerned"}.get(checks.get("outcome"), "troubled")


def output_excerpt(output, max_lines=12):
    lines = [ln for ln in output.strip().splitlines() if ln.strip()]
    return "\n".join(lines[-max_lines:]) or "(no output)"


def md(text):
    """Keep the model's single line breaks when shown as markdown."""
    return text.replace("\n", "  \n")


STATUS_TEXT = {
    "passed": "✅ All supplied tests passed",
    "not_passed": "❌ Some supplied tests did not pass",
    "timeout": "⏳ The tests timed out: this is neither a pass nor a confirmed bug",
    "did_not_run": "⚠️ The tests could not start: this is a tool problem, not a bug in the program",
}
STATUS_CHIP = {
    "passed": ("good", "✅ Tests passed"),
    "not_passed": ("bad", "❌ A test failed"),
    "timeout": ("warn", "⏳ Tests timed out"),
    "did_not_run": ("warn", "⚠️ Tests did not run"),
}
STEP_ICONS = {"inspect_case": "🔍", "run_checks": "🧪", "analyze_complexity": "⏱️", "final": "🕯️"}

# The report headings the Sage is asked to write, with how each card is shown.
REPORT_FIELDS = {
    "CASE": ("📁", "Case"),
    "REQUIREMENT": ("📜", "Requirement checked"),
    "TEST STATUS": ("🧪", "Test status"),
    "EVIDENCE": ("🔎", "Evidence from the tests"),
    "MOST IMPORTANT FINDING": ("⭐", "Most important finding"),
    "TIME COMPLEXITY": ("⏱️", "Time complexity"),
    "SUGGESTED NEXT STEP": ("➡️", "Suggested next step"),
    "LIMITATION": ("⚠️", "Limitation"),
}
CARD_ORDER = ["MOST IMPORTANT FINDING", "TIME COMPLEXITY", "SUGGESTED NEXT STEP",
              "REQUIREMENT", "EVIDENCE", "LIMITATION"]
HEADING_RE = re.compile(r"^[\s*#_]*(" + "|".join(REPORT_FIELDS) + r")[\s*_]*:[\s*_]*(.*)$", re.IGNORECASE)


def split_report(text):
    """Split the report into its opening words and its headed sections."""
    intro, sections, current = [], {}, None
    for line in text.splitlines():
        match = HEADING_RE.match(line)
        if match:
            current = match.group(1).upper()
            sections[current] = [match.group(2)]
        elif current:
            sections[current].append(line)
        else:
            intro.append(line)
    return "\n".join(intro).strip(), {k: "\n".join(v).strip() for k, v in sections.items()}


def chip(kind, text):
    return f'<span class="chip chip-{kind}">{html.escape(text)}</span>'


PANEL_HEIGHT = 640             # px; every panel is the same height so the page lines up
TAB_HEIGHT = PANEL_HEIGHT - 72   # tabs fill the findings panel; long content scrolls inside its tab


def render_waiting():
    with st.container(key="awaiting", height=PANEL_HEIGHT - 30):
        st.markdown(
            "### What you will get\n"
            "After you press **Run my buddy**, the Sage reads the program, runs its real tests, "
            "and uses a complexity tool to estimate its Big-O. Then he writes you a report.\n\n"
            "### How to read the results\n"
            "- **🕯️ The Sage's counsel**: his plain-language advice. Start here.\n"
            "- **🔎 Observed evidence**: the raw facts from the tools (requirements, test output, "
            "complexity). Use this to check that the advice is true.\n"
            "- **📜 The Sage's journal**: every step he took, and why.\n\n"
            "*The Sage only suggests. He never changes your code: you decide.*"
        )


def render_counsel(result, checks, complexity):
    report = result.get("report")
    if not report:
        st.markdown("*The Sage reached no conclusion this time. See the note above.*")
        return
    intro, sections = split_report(report)

    # At a glance: the real test outcome and the tool's Big-O, never the model's wording.
    chips = [chip("case", f"📁 {result['case_id']}")]
    if checks:
        kind, text = STATUS_CHIP.get(checks.get("outcome"), ("warn", "⚠️ Tests: unknown"))
        chips.append(chip(kind, text))
    if complexity and complexity.get("slowest"):
        chips.append(chip("speed", f"⏱️ Slowest part: {complexity['slowest']['big_o']}"))
    st.markdown('<div class="chips">' + "".join(chips) + "</div>", unsafe_allow_html=True)

    if not sections:                    # the model didn't use the headings: show it as written
        st.markdown(md(report))
        return
    if intro:
        with st.container(key="card_intro"):
            st.markdown(md(intro))
    for field in CARD_ORDER:
        if field not in sections:
            continue
        icon, label = REPORT_FIELDS[field]
        key = "card_finding" if field == "MOST IMPORTANT FINDING" else f"card_{field.lower().replace(' ', '_')}"
        with st.container(key=key):
            st.markdown(f'<div class="card-label">{icon} {label}</div>', unsafe_allow_html=True)
            if field == "EVIDENCE":
                st.code(sections[field] or "(none quoted)", language="text")
            else:
                st.markdown(md(sections[field]))


def render_notices(result):
    """Errors, warnings, and whether this is a live run or a replay."""
    if result.get("error"):
        st.error(f"**The Sage could not finish.** {result['error']}")
    for warning in result.get("warnings", []):
        st.warning(warning)
    if result.get("replay"):
         st.warning(f"**REPLAY OF A SAVED RUN, not a fresh run.** Case: `{result.get('case_id', '?')}`. "
                   f"Recorded {result.get('started_at', 'earlier')} with {result.get('model', 'the model')}. "
                   "Nothing was executed just now.")
    elif result.get("started_at"):
        st.caption(f"🟢 Live run · {result['started_at']} · model: {result.get('model', '')}")


def render_result(result):
    if result is None:
        render_waiting()
        return

    inspect = last_ok(result, "inspect_case")
    checks = last_ok(result, "run_checks")
    complexity = last_ok(result, "analyze_complexity")

    tab_counsel, tab_evidence, tab_journal = st.tabs(
        ["🕯️ The Sage's counsel", "🔎 Observed evidence", "📜 The Sage's journal"])

    # 1. The Sage's counsel: the AI's explanation and suggestions
    with tab_counsel, st.container(key="counsel", height=TAB_HEIGHT):
        render_notices(result)
        render_counsel(result, checks, complexity)

    # 2. Observed evidence: straight from the tools, not the AI
    with tab_evidence, st.container(key="evidence", height=TAB_HEIGHT):
        st.caption("Taken directly from the tools, not the AI's opinion. Use it to check the counsel.")
        st.markdown(f"**Case:** `{result['case_id']}`")
        if inspect:
            st.markdown("**Written requirements:**\n" + "\n".join(f"- {r}" for r in inspect["requirements"]))
        if checks:
            outcome = checks.get("outcome", checks.get("status"))
            st.markdown(f"**Test status:** {STATUS_TEXT.get(outcome, outcome)}"
                        + (f" (exit code {checks['exit_code']})" if "exit_code" in checks else ""))
            if checks.get("command"):
                st.markdown(f"**Command:** `{checks['command']}`")
            st.markdown("**Test output (excerpt):**")
            st.code(output_excerpt(checks.get("output", "")), language="text")
        else:
            st.markdown("*The tests were not run successfully, so nothing can be said "
                        "about whether the program passes them.*")
        if complexity:
            st.markdown("**Time complexity (from the analyze_complexity tool):**")
            rows = ["| Function | Big-O | Why |", "|---|---|---|"]
            for f in complexity["functions"]:
                why = "; ".join(f["why"] + f["assumptions"]).replace("|", "\\|")
                rows.append(f"| `{f['function']}` | **{f['big_o']}** | {why} |")
            st.markdown("\n".join(rows))
            st.caption(complexity.get("method", ""))
        else:
            st.markdown("*No complexity estimate was recorded for this run.*")

    # 3. Journal: the activity trace
    with tab_journal, st.container(key="journal", height=TAB_HEIGHT):
        if not result.get("trace"):
            st.markdown("*No steps were taken.*")
        else:
            st.caption("What the buddy chose to do, why, what came back, and what happened next.")
            for i, step in enumerate(result["trace"], 1):
                icon = next((v for k, v in STEP_ICONS.items() if step["action"].startswith(k)), "•")
                st.markdown(
                    f"**{i}. {icon} {step['action']}**  \n"
                    f"*Why:* {step['reason']}  \n"
                    f"*Result:* {step['result']}  \n"
                    f"*Next:* {step['next']}"
                )
            if "model_calls" in result:
                st.caption(f"{result['model_calls']} model calls (limit {buddy_agent.MAX_MODEL_CALLS}) · "
                           f"{result['tool_calls']} tool runs (limit {buddy_agent.MAX_TOOL_CALLS}) · "
                           f"model: {result['model']}")


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------
st.markdown('<p class="title">🕯️ The Complex Time Saver 🕯️</p>', unsafe_allow_html=True)
st.markdown(
    '<p class="intro">The Complex Time Saver is a study partner for beginner programmers: it runs a '
    "small Python program's real tests and uses a complexity tool to find how fast the code is "
    "(its Big-O). The Sage then explains in plain words what works, what is slow, and what you "
    "could improve, without ever changing your code.</p>",
    unsafe_allow_html=True,
)
st.markdown(
    '<div class="steps">'
    '<div class="step"><span class="num">1</span><div><b>Pick a program</b>'
    "<span>from the list on the left</span></div></div>"
    '<div class="step"><span class="num">2</span><div><b>Ask the Sage</b>'
    "<span>write a request, or keep the example</span></div></div>"
    '<div class="step"><span class="num">3</span><div><b>Press Run my buddy</b>'
    "<span>he reads, tests, and analyzes the code</span></div></div>"
    '<div class="step"><span class="num">4</span><div><b>Read the results</b>'
    "<span>start with the counsel, then check the evidence</span></div></div>"
    "</div>",
    unsafe_allow_html=True,
)

# One screen: request | the Sage | findings, all the same height.
ctrl_col, sage_col, out_col = st.columns([1.05, 0.9, 2.45], gap="medium")
with ctrl_col, st.container(key="panel_controls", height=PANEL_HEIGHT):
    st.markdown('<div class="panel-title">📜 Your request</div>', unsafe_allow_html=True)
    case = st.selectbox("1. Choose a program", CASES, key="case",
                        format_func=lambda c: CASE_LABELS[c], on_change=clear_result)
    st.markdown(f'<p class="blurb">{CASE_BLURBS[case]}</p>', unsafe_allow_html=True)
    task = st.text_area("2. What should the Sage look at?", key="task", height=100)
    col_run, col_reset = st.columns([1.7, 1])
    run_clicked = col_run.button("Run my buddy", type="primary", width="stretch")
    col_reset.button("Reset", on_click=reset, width="stretch")
    with st.expander("📖 The Sage's glossary"):
        st.markdown(GLOSSARY)
    # with st.expander("⏪ Replay a saved run"):
    #     st.caption("Shows one of your earlier runs from this visit again, without calling the model. "
    #                "It is not a fresh run. Reloading the page clears this list.")
    #     history = st.session_state.history
    #     if not history:
    #         st.markdown("*You haven't run the buddy yet during this visit.*")
    #     else:
    #         pick = st.selectbox(
    #             "Your earlier runs", range(len(history) - 1, -1, -1),
    #             format_func=lambda i: f"#{i + 1} · {history[i]['case_id']} · {history[i]['started_at'][11:]}")
    #         if st.button("Show saved run"):
    #             st.session_state.result = {**history[pick], "replay": True}
    #             st.rerun()
    with st.expander("⏪ Replay a saved run"):
        st.caption("Shows a recording of an earlier run without calling the model. "
                   "It is not a fresh run.")
        history = st.session_state.history
        saved_files = sorted(buddy_agent.REPLAY_DIR.glob("*.json")) if buddy_agent.REPLAY_DIR.exists() else []
        # Recordings shipped with the app first, then runs from this visit (newest first).
        options = [("file", path) for path in saved_files] + \
                  [("visit", i) for i in range(len(history) - 1, -1, -1)]

        def replay_label(option):
            kind, ref = option
            if kind == "file":
                return f"Saved recording · {ref.stem}"
            return f"This visit #{ref + 1} · {history[ref]['case_id']} · {history[ref]['started_at'][11:]}"

        if not options:
            st.markdown("*No saved runs are available yet.*")
        else:
            pick = st.selectbox("Saved runs", options, format_func=replay_label)
            if st.button("Show saved run"):
                kind, ref = pick
                try:
                    chosen = buddy_agent.load_run(ref) if kind == "file" else history[ref]
                except Exception:
                    st.error("That saved run could not be read.")
                else:
                    st.session_state.result = {**chosen, "replay": True}
                    st.rerun()

with sage_col, st.container(key="panel_sage", height=PANEL_HEIGHT):
    st.markdown('<div class="panel-title">🧐 The Sage</div>', unsafe_allow_html=True)
    sage_slot = st.empty()

with out_col:
    out_panel = st.container(key="panel_output", height=PANEL_HEIGHT)

if run_clicked:
    if not task.strip():
        st.session_state.result = {"case_id": case, "error": "Please write a request for the Sage first.",
                                   "trace": []}
    else:
        sage_slot.markdown(sage_html("pondering"), unsafe_allow_html=True)
        with out_panel:
            with st.spinner("The Sage is reading the code, running the tests, and estimating its time complexity..."):
                st.session_state.result = buddy_agent.run_buddy(case, task.strip())
        if st.session_state.result.get("report"):
            st.session_state.history.append(st.session_state.result)
    st.rerun()

result = st.session_state.result
sage_slot.markdown(sage_html(mood_for(result)), unsafe_allow_html=True)
with out_panel:
    render_result(result)
