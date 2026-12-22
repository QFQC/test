from ashare.v130_terminal import TERMINAL_HTML


def test_ai_research_terminal_wires_provider_draft_and_save_note():
    assert 'id="aiProviderCheck"' in TERMINAL_HTML
    assert 'id="aiResearchContextLoad"' in TERMINAL_HTML
    assert 'id="aiResearchGenerate"' in TERMINAL_HTML
    assert 'id="aiResearchSave"' in TERMINAL_HTML
    assert '/api/v1/research/assistant/context/' in TERMINAL_HTML
    assert '/api/v1/research/assistant/provider-status' in TERMINAL_HTML
    assert '/api/v1/research/assistant/draft' in TERMINAL_HTML
    assert '/api/v1/research/assistant/save-note' in TERMINAL_HTML
    assert "latestAiResearchEvidence" in TERMINAL_HTML
    assert "draft_unverified" not in TERMINAL_HTML  # UI does not invent server status
