import ast
from pathlib import Path

# The editor runs on another machine with its own libraries, so only its two text functions are loaded here.
source = ast.parse((Path(__file__).parent.parent / "nightdesk" / "remote" / "edit.py").read_text())
space = {}
exec("import difflib, re", space)
exec(compile(ast.Module([n for n in source.body if isinstance(n, ast.FunctionDef) and n.name in ("spelled", "groups")], []), "edit.py", "exec"), space)


def heard(text):
    return [[i * 0.3, i * 0.3 + 0.3, w] for i, w in enumerate(text.split())]


def lines(text, say):
    return [t for _, _, t in space["groups"](space["spelled"](heard(text), say))]


def test_a_caption_never_runs_two_sentences_together():
    got = lines("she can say no you don't get to uninvite by silence or do you", "She can say no. You don't get to un-invite by silence. Or do you?")
    assert got[0] == "She can say no." and got[-1] == "Or do you?" and got[1].startswith("You don't")


def test_what_was_said_wins_over_the_script():
    assert "forty" in " ".join(lines("it costs forty dollars", "It costs fifty dollars.")) and lines("so it goes", "") == ["so it goes"]
