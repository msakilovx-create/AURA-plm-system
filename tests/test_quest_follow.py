import unittest
from unittest.mock import Mock, patch

from aura.quest_follow import QuestFollow, QuestOffline


class QuestFollowTests(unittest.TestCase):
    def test_only_sends_latest_revision_and_retries_an_offline_quest(self):
        follow = QuestFollow.__new__(QuestFollow)
        follow.app = Mock()
        follow.stopped = follow.in_flight = False
        follow.attempted = ""
        follow.retry_at = 0
        follow.process = Mock()
        follow.process.poll.return_value = None
        follow.window = Mock()
        follow.status = Mock()
        follow.observed = ("original", "Assembly", 100)
        with patch("aura.quest_follow.monotonic", return_value=102) as clock, patch(
            "aura.quest_follow.send_selected", return_value=True,
        ) as send:
            follow._tick()
            first = send.call_args.kwargs["follow"]
            follow.observed = ("saved", "Assembly", 103)
            self.assertFalse(first.is_current())
            first.finished(None)
            follow._tick()
            send.assert_called_once()
            clock.return_value = 105
            follow._tick()
            latest = send.call_args.kwargs["follow"]
            self.assertEqual(latest.key, "saved")
            latest.finished(QuestOffline("offline"))
            clock.return_value = 116
            follow._tick()
            self.assertEqual(send.call_count, 2)
            clock.return_value = 118
            follow._tick()
            self.assertEqual(send.call_count, 3)
            self.assertEqual(send.call_args.kwargs["follow"].key, "saved")
