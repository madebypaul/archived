"""Physics and astronomy: open problems and unexplained observations, from Wikipedia's own lists."""

from __future__ import annotations

from archived.sources.wikitopics import WikiTopicSource


class PhysicsSource(WikiTopicSource):
    name = "physics"
    categories = ("physics", "astronomy", "strange lights", "strange sounds", "strange weather")
    topics = (
        ("Unsolved problems in physics", "physics"),
        ("Unsolved problems in astronomy", "astronomy"),
        ("Atmospheric ghost lights", "strange lights"),
        ("Unidentified sounds", "strange sounds"),
        ("Anomalous weather", "strange weather"),
    )
    guidance = (
        "Source: physics (open problems in physics and astronomy, and unexplained lights, sounds and weather).",
        "achievable: deep theory (quantum gravity, dark matter, confinement) is out of reach for one person: score it very "
        "low. Tabletop effects, field observations and re-analysis of open data sets can be within reach.",
        "proof: a repeatable measurement, or a model that predicts data it was not fitted to. A new idea alone proves nothing.",
        "solvable_now: modern enablers are cheap cameras, sensors and radios, open telescope and sensor archives, simulation.",
        "payout: only a documented prize counts. ownable/recognition: usually a published result, not a patent.",
        "crowded: famous problems have thousands of professionals on them; odd local phenomena often have nobody.",
    )


SOURCE = PhysicsSource()
