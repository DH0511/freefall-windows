"""A stronger planner is used sparingly, not on every turn.

The routine provider still owns the loop. The configured escalation model
takes the first challenge turn and comes back after consecutive planner
turns that produced no usable command. A failed model call gets the fallback
model for the immediate same-turn retry.
"""

import asyncio

import pytest

from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.brain import Brain, BrainConfig
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.config import ConfigError, load_config
from freefall.decide.fake import FakeDecider
from freefall.providers.base import ProviderError
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.settings import EDITABLE
from freefall.types import DisplayGeometry, Frame

DISPLAY = DisplayGeometry(1, 0, 0, 1512, 982, 2.0)


def make(primary, strong, *, after=2, first=True, max_turns=4):
    clock = SessionClock()
    ring = FrameRing()
    ring.push(Frame(b"\xff\xd8jpeg", 1280, 831, clock.now(), display=DISPLAY))
    ks = KillSwitch()
    decider = FakeDecider({"risk": 0, "step_done": 0.9})
    brain = Brain(
        provider=primary,
        escalation_provider=strong,
        escalation_after=after,
        escalation_first=first,
        decider=decider,
        ring=ring,
        executor=Executor(DryRunBackend(), clock, ks),
        gate=SafetyGate(decider),
        clock=clock,
        killswitch=ks,
        config=BrainConfig(max_turns=max_turns, verify_done=False, early_done_threshold=None),
        printer=lambda _msg: None,
    )
    waits = []

    async def no_wait(seconds):
        waits.append(seconds)

    brain._blip_sleep = no_wait
    return brain, waits


def test_the_first_planner_turn_uses_the_strong_model_then_returns_to_routine():
    primary = FakeProvider("fast", ['done "ok"\n'])
    strong = FakeProvider("strong", ["click 10 10\n"])
    brain, _ = make(primary, strong)
    result = asyncio.run(brain.run("test"))
    assert result.status == "done"
    assert len(strong.calls) == 1
    assert len(primary.calls) == 1


def test_escalates_after_consecutive_turns_without_usable_commands_and_then_returns():
    primary = FakeProvider("fast", ["I think I should click.\n", "I think I should click.\n", 'done "ok"\n'])
    strong = FakeProvider("strong", ['done "ok"\n'])
    brain, _ = make(primary, strong, first=False, after=2)
    result = asyncio.run(brain.run("test"))
    assert result.status == "done"
    assert len(primary.calls) == 2
    assert len(strong.calls) == 1


class BoomProvider(FakeProvider):
    async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
        self.calls.append({"messages": messages, "images": len(images)})
        raise ProviderError("HTTP 503 from api.example.com: overloaded", status=503)
        yield ""  # mark this method as an async generator, like a real provider


def test_a_failed_model_call_uses_the_escalation_model_for_the_immediate_retry():
    primary = BoomProvider("fast")
    strong = FakeProvider("strong", ['done "ok"\n'])
    brain, waits = make(primary, strong, first=False, after=2)
    result = asyncio.run(brain.run("test"))
    assert result.status == "done"
    assert len(primary.calls) == 1
    assert len(strong.calls) == 1
    assert waits == [1.0]


def test_escalation_settings_are_editable_and_validated(tmp_path):
    assert {"escalation_provider", "escalation_after", "escalation_first"} <= EDITABLE
    p = tmp_path / "config.toml"
    p.write_text("[x]\n", encoding="utf-8")
    assert load_config(path=p).escalation_after == 2
    p.write_text("escalation_after = 0\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="escalation_after must be at least 1"):
        load_config(path=p)
