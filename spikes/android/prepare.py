"""Extract only the default desktop template. Never package transcripts."""
import ast
from pathlib import Path

here = Path(__file__).resolve().parent
source = here.parents[1] / "backend/app/services/agents/prompts.py"
tree = ast.parse(source.read_text(encoding="utf-8"))
template = next(ast.literal_eval(node.value) for node in tree.body
                if isinstance(node, ast.Assign) and any(
                    isinstance(name, ast.Name) and name.id == "OBJECTION_HANDLER_PROMPT"
                    for name in node.targets))
prompt = template.format(
    meeting_context_text="Pilot scope and price review.",
    speakers_text="S1: Presenter\nS2: Buyer",
    directives_text="(None)",
    recent_objections="(No objections surfaced yet)",
    transcript_window="__TRANSCRIPT__",
)
assets = here / "src/main/assets"
assets.mkdir(parents=True, exist_ok=True)
if any(path.name != "objection.prompt" for path in assets.iterdir()):
    raise SystemExit("Unexpected asset. Only the default prompt may be packaged.")
(assets / "objection.prompt").write_text(prompt, encoding="utf-8")
