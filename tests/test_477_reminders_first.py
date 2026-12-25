"""Our tool's text begins with reminders, or a model takes Hermes' job tool for them (#477). Which one it takes is measured with real models, not here."""
from heartbeat2.tool import DESCRIPTION


def test_the_first_sentence_names_one_time_and_repeating_reminders():
    first = DESCRIPTION.split('. ')[0]
    assert first.startswith('Reminders') and all(x in first for x in ('remind me at 7', 'every morning at 7', 'every Friday', 'tell me when'))
    assert 'back into this conversation' in DESCRIPTION[:400]
