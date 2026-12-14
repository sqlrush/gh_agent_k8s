"""lib/gsdb_inspect_session.py:巡检发题后按「判断结束」规则等收尾,把事件流里没有的步骤补成 run --format json 的事件。
假时钟测轮询,本机假 opencode(inspect_fake_opencode.py)测接口。只用标准库。
"""
from __future__ import annotations

import base64
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from runpy import run_path
from unittest import mock

HARBOR = Path(__file__).resolve().parents[1]
ses = run_path(str(HARBOR / "lib" / "gsdb_inspect_session.py"))
_spec = importlib.util.spec_from_file_location("_inspect_fake_opencode", Path(__file__).with_name("inspect_fake_opencode.py"))
fake = sys.modules.get(_spec.name) or importlib.util.module_from_spec(_spec)
if _spec.name not in sys.modules:
    sys.modules[_spec.name] = fake
    _spec.loader.exec_module(fake)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


class ReplyStateTest(unittest.TestCase):
    def test_states(self):
        final, draft = fake.first_round() + fake.rewrite_round(), fake.first_round()
        state = ses["reply_state"]
        self.assertEqual(state([]), "running")
        self.assertEqual(state(final[:-1]), "running")                       # 最后一条是用户消息
        self.assertEqual(state(final), "final")
        self.assertEqual(state(draft), "plain")
        self.assertEqual(state(draft[:2]), "running")                        # finish = tool-calls
        self.assertEqual(state([fake.assistant("m", [], completed=False)]), "running")
        aborted = fake.assistant("m", fake.step("m", 1, text="半截"), error={"name": "MessageAbortedError"})
        self.assertEqual(state([aborted]), "error")
        bad = fake.assistant("m", fake.step("m", 1, text="正文\n<!-- inspect-status {坏的} -->"))
        self.assertEqual(state([bad]), "plain")

    def test_reply_text_skips_synthetic(self):
        m = fake.assistant("m", [fake.part("m", "a", "text", text="甲"), fake.part("m", "b", "text", text="乙", synthetic=True)])
        self.assertEqual(ses["reply_text"](m), "甲")


class SettleTest(unittest.TestCase):
    def settle(self, timeline, timeout=60.0, settle_s=5.0):
        """timeline:[(从第几秒起, 消息列表或异常)];按假时钟取当前那一段。"""
        clock = Clock()

        def fetch():
            current = [v for t, v in timeline if t <= clock.t][-1]
            if isinstance(current, Exception):
                raise current
            return current
        messages, outcome = ses["settle"](fetch, timeout, settle_s, 1.0, clock, clock.sleep)
        return messages, outcome, clock.t

    def test_done_after_settle(self):
        msgs = fake.first_round() + fake.rewrite_round()
        _m, outcome, t = self.settle([(0, msgs)])
        self.assertEqual((outcome, t), ("done", 5.0))

    def test_waits_for_rewrite_round(self):
        """初稿后被要求重写:条数变了就重新计时,拿到最后那一轮。"""
        first = fake.first_round()
        final = first + fake.rewrite_round()
        msgs, outcome, t = self.settle([(0, first), (3, final[:-1]), (4, final)])
        self.assertEqual((outcome, len(msgs), t), ("done", 5, 9.0))

    def test_final_comment_needs_stable_count(self):
        final = fake.first_round() + fake.rewrite_round()
        more = final + [fake.user("msg_u3", "再核对一次")]
        msgs, outcome, _t = self.settle([(0, final), (2, more), (3, more + [fake.assistant("msg_a4", fake.step("msg_a4", 4, text=fake.FINAL))])])
        self.assertEqual((outcome, len(msgs)), ("done", 7))

    def test_error_returns_at_once(self):
        aborted = fake.first_round() + [fake.assistant("msg_a3", fake.step("msg_a3", 3, text="半截"),
                                                       error={"name": "MessageAbortedError"})]
        _m, outcome, t = self.settle([(0, aborted)])
        self.assertEqual((outcome, t), ("error", 0.0))

    def test_plain_waits_longer(self):
        _m, outcome, t = self.settle([(0, fake.first_round())])
        self.assertEqual((outcome, t), ("plain", ses["PLAIN_SETTLE_S"]))

    def test_timeout_and_unreachable(self):
        running = fake.first_round()[:2]
        _m, outcome, t = self.settle([(0, running)], timeout=10)
        self.assertEqual((outcome, t), ("timeout", 10.0))
        _m, outcome, t = self.settle([(0, OSError("refused"))])
        self.assertEqual((outcome, t), ("unreachable", 2.0))
        _m, outcome, _t = self.settle([(0, OSError("blip")), (1, fake.first_round() + fake.rewrite_round())])
        self.assertEqual(outcome, "done")


class EventsTest(unittest.TestCase):
    def test_missing_events_only_new_complete_steps(self):
        first = fake.first_round()
        aborted = fake.assistant("msg_a4", fake.step("msg_a4", 4, text="半截")[:2], error={"name": "MessageAbortedError"})
        messages = first + fake.rewrite_round() + [aborted]
        seen = ses["seen_step_finishes"](fake.stream_lines(first) + ["not json", '{"type":"step_finish"}'])
        self.assertEqual(seen, {"prt_msg_a1_f1", "prt_msg_a2_f2"})
        events = ses["missing_events"](messages, seen, fake.SID)
        self.assertEqual([e["type"] for e in events], ["step_start", "text", "step_finish"])
        self.assertEqual({e["sessionID"] for e in events}, {fake.SID})
        self.assertEqual(events[1]["part"]["text"], fake.FINAL)
        self.assertEqual((events[0]["timestamp"], events[1]["timestamp"]), (1765417500000, 1765417600003))

    def test_tool_and_reasoning_parts(self):
        m = fake.assistant("m", fake.step("m", 1, tool="bash")[:1] + [fake.part("m", "r", "reasoning", text="想")]
                           + fake.step("m", 1, tool="bash")[1:])
        events = ses["missing_events"]([m], set(), fake.SID)
        self.assertEqual([e["type"] for e in events], ["step_start", "reasoning", "tool_use", "step_finish"])


class FetchAndFollowTest(unittest.TestCase):
    def test_fetch_with_password(self):
        with fake.Server(fake.first_round()) as srv:
            self.assertEqual(len(ses["fetch_messages"](srv.url, fake.SID, "pw")), 3)
            self.assertEqual(srv.auth[-1], "Basic " + base64.b64encode(b"opencode:pw").decode())
            ses["fetch_messages"](srv.url, fake.SID)
            self.assertIsNone(srv.auth[-1])
            srv.messages = {"not": "a list"}
            with self.assertRaises(ValueError):
                ses["fetch_messages"](srv.url, fake.SID)

    def test_follow_appends_rewrite_round(self):
        first = fake.first_round()
        with tempfile.TemporaryDirectory() as td, fake.Server(first + fake.rewrite_round()) as srv:
            events = Path(td) / "events.jsonl"
            events.write_text("\n".join(fake.stream_lines(first)) + "\n", encoding="utf-8")
            out = io.StringIO()
            with mock.patch.dict("os.environ", {"OPENCODE_SERVER_PASSWORD": ""}):
                result = ses["follow"](srv.url, fake.SID, events, 10.0, 0.2, out=out)
        self.assertEqual(result, {"settle": "done", "appended": 3, "messages": 5})
        lines = [json.loads(x) for x in out.getvalue().splitlines()]
        self.assertEqual(lines[1]["part"]["text"], fake.FINAL)

    def test_follow_unreachable_appends_nothing(self):
        with fake.Server([]) as srv:
            url = srv.url
        out = io.StringIO()
        result = ses["follow"](url, fake.SID, Path("/nonexistent"), 10.0, 0.2, out=out)
        self.assertEqual((result["settle"], result["appended"], out.getvalue()), ("unreachable", 0, ""))


if __name__ == "__main__":
    unittest.main()
