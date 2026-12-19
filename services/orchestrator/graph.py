import json
import operator
import re
from typing import TypedDict, Annotated
from langfuse.openai import OpenAI
from langgraph.graph import StateGraph, START, END
from langgraph.constants import Send
client = OpenAI()


# System prompts for each specialized agent
PROMPTS = {
    "static_analysis": (
        "You are a static analysis tool. Review this git diff for code complexity issues, "
        "unused variables, and poor naming. Each added or context line is prefixed with `[L<num>]` "
        "(use that exact integer as `line`; ignore `[DEL]` lines). Return only a JSON array. "
        "Each item must have keys: file, line, code_snippet, severity (info/warning/error), message."
    ),
    "security": (
        "You are a security scanner. Review this git diff for OWASP Top 10 vulnerabilities, "
        "hardcoded secrets, and SQL injection risks. Each added or context line is prefixed with `[L<num>]` "
        "(use that exact integer as `line`; ignore `[DEL]` lines). Return only a JSON array. "
        "Each item must have keys: file, line, code_snippet, severity, message."
    ),
    "architecture": (
        "You are an architecture reviewer. Review this git diff for separation of concerns violations, "
        "missing error handling, and improper dependency usage. Each added or context line is prefixed with `[L<num>]` "
        "(use that exact integer as `line`; ignore `[DEL]` lines). Return only a JSON array. "
        "Each item must have keys: file, line, code_snippet, severity, message."
    ),
}


def _normalize_path(path: str | None) -> str:
    """Strips git diff prefixes (a/, b/) and leading slashes from file paths."""
    if not path:
        return ""
    cleaned = path.strip()
    if cleaned.startswith(("a/", "b/")):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def annotate_diff_with_line_numbers(diff: str) -> str:
    """Prefixes each right-side diff line with `[L<num>]` so the LLM reports exact line numbers."""
    annotated: list[str] = []
    new_line: int | None = None
    hunk_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")

    for line in diff.splitlines():
        if line.startswith("+++ "):
            new_line = None
            annotated.append(line)
        elif line.startswith("@@ "):
            m = hunk_re.match(line)
            new_line = int(m.group(1)) if m else None
            annotated.append(line)
        elif new_line is not None and line.startswith("+"):
            annotated.append(f"[L{new_line}] {line}")
            new_line += 1
        elif new_line is not None and line.startswith(" "):
            annotated.append(f"[L{new_line}] {line}")
            new_line += 1
        elif new_line is not None and line.startswith("-"):
            annotated.append(f"[DEL] {line}")
        else:
            annotated.append(line)

    return "\n".join(annotated)


def parse_json_response(raw: str) -> list:
    """Safely extracts JSON array from LLM markdown code blocks."""
    raw = raw.strip()
    match = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw)
    if match:
        raw = match.group(1).strip()
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []

class GraphState(TypedDict):
    diff: str
    patterns: list[str]
    raw_findings: Annotated[list[dict], operator.add]
    findings: list[dict]


def make_node(agent_name: str, get_prompt):
    """Factory creating an agent node that calls GPT-4o-mini."""
    def node(state: GraphState) -> dict:
        prompt = get_prompt(state) if callable(get_prompt) else get_prompt
        annotated_diff = annotate_diff_with_line_numbers(state["diff"])
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": prompt},
                {"role": "user", "content": annotated_diff},
            ],
        )
        items = parse_json_response(response.choices[0].message.content)
        for item in items:
            item["agent"] = agent_name
            item["file"] = _normalize_path(item.get("file"))

        return {"raw_findings": items}

    return node


def _style_prompt(state: GraphState) -> str:
    """Injects historical team patterns so Style Agent learns over time."""
    patterns_str = "\n".join(state["patterns"]) if state["patterns"] else "None"
    return (
        f"You are a code style reviewer. Review this git diff for formatting, readability, and consistency issues. "
        f"Common patterns this team has had before:\n{patterns_str}\n"
        f"Each added or context line is prefixed with `[L<num>]` (use that exact integer as `line`; ignore `[DEL]` lines). "
        f"Return only a JSON array. Each item must have keys: file, line, code_snippet, severity, message."
    )
def merge_node(state: GraphState) -> dict:
    """Deduplicates comments if multiple agents flagged the same issue."""
    seen = set()
    merged = []
    for finding in state.get("raw_findings", []):
        normalized_file = _normalize_path(finding.get("file"))
        finding["file"] = normalized_file
        key = (normalized_file, finding.get("line"), finding.get("agent"), finding.get("message"))
        if key not in seen:
            seen.add(key)
            merged.append(finding)
    return {"findings": merged}



def fan_out(state: GraphState):
    """Dispatches the git diff to all 4 agents in parallel."""
    return [
        Send("static_analysis", state),
        Send("security", state),
        Send("style", state),
        Send("architecture", state),
    ]

def build_graph()->StateGraph:
    builder=StateGraph(GraphState)

    # 1. Add all 4 agent nodes + merge node
    builder.add_node("static_analysis", make_node("static_analysis", PROMPTS["static_analysis"]))
    builder.add_node("security", make_node("security", PROMPTS["security"]))
    builder.add_node("style", make_node("style", _style_prompt))
    builder.add_node("architecture", make_node("architecture", PROMPTS["architecture"]))
    builder.add_node("merge", merge_node)


    # 2. Modern LangGraph 0.2+ conditional entry point fan-out
    builder.add_conditional_edges(START, fan_out)


    # 3. All agents converge into merge node
    for name in ("static_analysis", "security", "style", "architecture"):
        builder.add_edge(name, "merge")
    builder.add_edge("merge", END)
    return builder.compile()



    