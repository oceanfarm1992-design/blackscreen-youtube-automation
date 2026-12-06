"""Live (Modal) uploads: no health claims, never 'made for kids', AI disclosed."""
import importlib.util
import os
import re

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FOLDERS = ("scripts", "aether", "hearth", "horizon", "manor", "resonance", "sanctuary")
PAT = re.compile(r"\bheal(ing|s|ed|er)?\b|anxiety|anxious|insomnia|stress relief|cellular|detox|"
                 r"cleanse|miracle|\bcures?\b|therap|\bbab(y|ies)\b|\bkids?\b|\bchild", re.I)


def _themes(folder):
    spec = importlib.util.spec_from_file_location(f"{folder}_t", os.path.join(REPO, folder, "themes.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_no_health_claims_or_baby_kids_wording_in_any_theme():
    for folder in FOLDERS:
        for t in _themes(folder).THEMES:
            text = " ".join([t["name"], t.get("short_title", ""), t.get("long_title", ""),
                             t.get("description", ""), " ".join(t.get("tags", []))])
            assert not PAT.search(text), (folder, t["key"], PAT.search(text).group(0))


def test_uploads_are_declared_not_made_for_kids_and_synthetic_when_ai():
    src = open(os.path.join(REPO, "scripts", "upload_youtube.py"), encoding="utf-8").read()
    assert '"selfDeclaredMadeForKids": False' in src
    assert 'body["status"]["containsSyntheticMedia"] = True' in src


def test_ai_paragraph_writer_refuses_health_and_kids_words():
    import sys
    sys.path.insert(0, os.path.join(REPO, "scripts"))
    import llm_copy
    text = "This calm track gives gentle relief from anxiety and helps your baby sleep soundly all night long, " \
           "so you can rest well and wake up refreshed in the morning, every single night of the week."
    assert llm_copy.validate(text)[0] is None
