from types import SimpleNamespace

from django.test import SimpleTestCase

from bots.bot_controller.media_capture_health_monitor import ParticipantCaptionsWithoutAudioCheck
from bots.models import TranscriptionProviders, Utterance
from bots.utils import backfill_transcript_with_closed_captions

AUDIO = Utterance.Sources.PER_PARTICIPANT_AUDIO
CAPTION = Utterance.Sources.CLOSED_CAPTION_FROM_PLATFORM


def utterance(participant_id, start_ms, duration_ms, text, source=AUDIO):
    return SimpleNamespace(
        participant_id=participant_id,
        timestamp_ms=start_ms,
        duration_ms=duration_ms,
        transcription=None if text is None else {"transcript": text},
        source=source,
    )


def recording(provider=TranscriptionProviders.DEEPGRAM):
    return SimpleNamespace(transcription_provider=provider, object_id="rec_test")


class BackfillTranscriptWithClosedCaptionsTest(SimpleTestCase):
    def test_no_captions_returns_transcript_sorted(self):
        a = utterance(1, 5000, 1000, "second")
        b = utterance(1, 1000, 1000, "first")
        self.assertEqual(backfill_transcript_with_closed_captions(recording(), [a, b]), [b, a])

    def test_caption_overlapping_the_speakers_transcript_is_dropped(self):
        audio = utterance(1, 10_000, 5_000, "hello there")
        caption = utterance(1, 11_000, 3_000, "hello there", CAPTION)
        self.assertEqual(backfill_transcript_with_closed_captions(recording(), [audio, caption]), [audio])

    def test_caption_within_margin_of_the_speakers_transcript_is_dropped(self):
        audio = utterance(1, 10_000, 5_000, "hello")
        caption = utterance(1, 17_000, 1_000, "hello", CAPTION)  # 2 s after the audio ends
        self.assertEqual(backfill_transcript_with_closed_captions(recording(), [audio, caption]), [audio])

    def test_caption_in_a_gap_of_the_speakers_transcript_is_kept_and_marked(self):
        # Speaker 1's audio stops after 20 s (the screen share case); speaker 2 keeps talking
        before = utterance(1, 10_000, 5_000, "can you see my screen")
        other = utterance(2, 60_000, 5_000, "yes we can")
        caption = utterance(1, 61_000, 4_000, "this is the deductions view", CAPTION)
        result = backfill_transcript_with_closed_captions(recording(), [before, other, caption])
        self.assertEqual(result, [before, other, caption])
        self.assertEqual(caption.transcription["backfilled_from"], "meeting_closed_captions")
        self.assertEqual(caption.transcription["transcript"], "this is the deductions view")

    def test_caption_for_speaker_with_no_transcript_at_all_is_kept(self):
        other = utterance(2, 1_000, 5_000, "hi")
        caption = utterance(3, 2_000, 2_000, "hello from the silent one", CAPTION)
        self.assertEqual(backfill_transcript_with_closed_captions(recording(), [other, caption]), [other, caption])

    def test_untranscribed_and_empty_utterances_count_as_coverage(self):
        pending = utterance(1, 10_000, 5_000, None)
        empty = utterance(1, 30_000, 5_000, "")
        caption_a = utterance(1, 11_000, 2_000, "while pending", CAPTION)
        caption_b = utterance(1, 31_000, 2_000, "while empty", CAPTION)
        self.assertEqual(backfill_transcript_with_closed_captions(recording(), [pending, empty, caption_a, caption_b]), [pending, empty])

    def test_long_utterance_before_window_still_counts(self):
        long_audio = utterance(1, 0, 120_000, "a two minute monologue")
        short_audio = utterance(1, 50_000, 1_000, "aside")
        caption = utterance(1, 100_000, 2_000, "end of monologue", CAPTION)
        self.assertEqual(backfill_transcript_with_closed_captions(recording(), [long_audio, short_audio, caption]), [long_audio, short_audio])

    def test_empty_captions_are_never_added(self):
        caption = utterance(1, 1_000, 1_000, "", CAPTION)
        self.assertEqual(backfill_transcript_with_closed_captions(recording(), [caption]), [])

    def test_closed_caption_transcripts_are_returned_unchanged(self):
        a = utterance(1, 2_000, 1_000, "b", CAPTION)
        b = utterance(1, 1_000, 1_000, "a", CAPTION)
        result = backfill_transcript_with_closed_captions(recording(TranscriptionProviders.CLOSED_CAPTION_FROM_PLATFORM), [a, b])
        self.assertEqual(result, [b, a])
        self.assertNotIn("backfilled_from", a.transcription)


class ParticipantCaptionsWithoutAudioCheckTest(SimpleTestCase):
    def make_check(self):
        self.last_audio = {}
        return ParticipantCaptionsWithoutAudioCheck(get_last_audio_time=self.last_audio.get)

    def test_reports_participant_with_captions_but_no_audio(self):
        check = self.make_check()
        for t in range(0, 150, 10):
            check.record_caption("devices/127", 1000 + t)
        self.assertEqual(check.evaluate(), [("devices/127", 140)])
        # Reported once only
        check.record_caption("devices/127", 2000)
        self.assertEqual(check.evaluate(), [])

    def test_audio_from_the_participant_resets_it(self):
        check = self.make_check()
        for t in range(0, 150, 10):
            check.record_caption("devices/127", 1000 + t)
        self.last_audio["devices/127"] = 1145
        self.assertEqual(check.evaluate(), [])

    def test_other_participants_audio_does_not_reset_it(self):
        check = self.make_check()
        self.last_audio["devices/128"] = 5000
        for t in range(0, 150, 10):
            check.record_caption("devices/127", 1000 + t)
        self.assertEqual(check.evaluate(), [("devices/127", 140)])

    def test_needs_two_minutes_of_captions(self):
        check = self.make_check()
        for t in range(0, 100, 10):
            check.record_caption("devices/127", 1000 + t)
        self.assertEqual(check.evaluate(), [])

    def test_captions_before_audio_resumed_do_not_count(self):
        check = self.make_check()
        for t in range(0, 100, 10):
            check.record_caption("devices/127", 1000 + t)
        self.last_audio["devices/127"] = 1095
        for t in range(100, 150, 10):
            check.record_caption("devices/127", 1000 + t)
        self.assertEqual(check.evaluate(), [])
