"""3 Dec 2026: the strategist keeps thinking at "medium" effort (GLOBAL_AGENT_EFFORT); the user will not trade idea quality
for speed."""

from app.config import get_settings
from app.global_markets.agent import brain


def test_the_strategist_thinks_at_medium_effort_by_default():
    from app.config import Settings
    assert Settings.model_fields["global_agent_effort"].default == "medium"
    seen = {}

    def call(system, user, schema, **kw):
        seen.update(kw)
        return {}

    brain.strategist({"price": {"last": 1}}, call)
    assert seen["effort"] == "medium" and seen["name"] == "global_agent_strategist"


def test_the_effort_setting_is_read_and_a_bad_value_falls_back_to_medium(monkeypatch):
    monkeypatch.setattr(get_settings(), "global_agent_effort", "High ")
    assert brain.strategist_effort() == "high"
    monkeypatch.setattr(get_settings(), "global_agent_effort", "fast")
    assert brain.strategist_effort() == "medium"
