import re
from pathlib import Path


def test_release_workflow_references_full_action_commit_ids():
    workflow = Path(__file__).resolve().parents[1] / ".github/workflows/ci.yml"
    references = re.findall(r"^\s*(?:- )?uses:\s+(\S+)", workflow.read_text(encoding="utf-8"), re.MULTILINE)
    assert references
    for action in references:
        if action.startswith("./"):
            continue
        assert re.fullmatch(r"[^@\s]+@[a-f0-9]{40}", action), action
