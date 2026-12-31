"""A model sometimes sends reasoning as a list; it's joined, not a lost turn."""

from campaign_rpg_engine.llm.schemas import AgentCompoundTurn


def test_reasoning_sent_as_a_list_is_joined():
    turn = AgentCompoundTurn.model_validate(
        {"reasoning": ["Garrick looks tired.", "I'll ask him."], "action": "none"}
    )
    assert turn.reasoning == "Garrick looks tired. I'll ask him."
