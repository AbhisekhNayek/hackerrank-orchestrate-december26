import io
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

from agent import plan_case
from engine.creative import inspect_copy
from main import _case_trace
from providers.base import Generation
from providers.cache import ResponseCache
from tools.creative_inspection import CreativeInspector, Profile, Target
from tools.creative_media import MediaUnavailable, audio, ffmpeg_executable, frame, release_asset
from tools.evidence import EvidenceStore
from tools.evidence_models import Ad

DATASET = Path(__file__).resolve().parents[2] / "dataset"


class MockCreativeProvider:
    def __init__(self, problem=None):
        self.calls = []
        self.problem = problem

    def generate(self, prompt, inputs, *, media=()):
        self.calls.append((inputs, media))
        if self.problem == "quota":
            return Generation("fallback", reason="quota")
        items = []
        for item in inputs["items"]:
            readings = []
            for part in item["parts"]:
                index = part["part"] if self.problem is None else 99
                if part["modality"] == "audio":
                    readings.append({"part": index, "audio_transcript": "fixture transcription"})
                else:
                    readings.append({"part": index, "objects": ["fixture object"], "overlays": ["fixture overlay"]})
            items.append({"item": item["item"], "readings": readings})
        return Generation("mock", prompt.schema.model_validate({"items": items}))


class CreativeTests(unittest.TestCase):
    def setUp(self):
        self.stills = sorted((DATASET / "media").rglob("*.jpg"))
        self.video = next((DATASET / "media" / "starbucks").glob("scheduled-pickup-*.mp4"))
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = ResponseCache(Path(folder.name) / "creative.sqlite")

    def target(self, path, ad="client", profile=Profile()):
        return Target(ad, path.relative_to(DATASET).as_posix(), 1, ("delivery",), profile)

    def test_text_copy_is_verbatim_and_offer_claims_are_observed(self):
        copy = "Choose your starter kit. Eligible customers can save 20%."
        result = inspect_copy(Ad("client", "campaign", copy, "Shop Now", "", "campaign", "Brand"))
        self.assertEqual(result.opening_line, "Choose your starter kit.")
        self.assertEqual(result.cta, "Shop Now")
        self.assertEqual(result.offer_phrases, ["Eligible customers can save 20%."])
        self.assertEqual(result.claims, result.offer_phrases)
        self.assertEqual(result.language, "English cues")

    def test_batch_sends_original_bytes_and_reuses_cache_across_ads_and_runs(self):
        provider = MockCreativeProvider()
        first, second = (self.target(path) for path in self.stills[:2])
        duplicate = self.target(self.stills[0], "another")
        inspector = CreativeInspector(DATASET, "test-model", self.cache, provider, input_token_budget=40000)
        rows = inspector.inspect([first, second, duplicate])
        self.assertEqual(len(provider.calls), 1)
        payloads = provider.calls[0][1]
        self.assertEqual([part.data for part in payloads], [path.read_bytes() for path in self.stills[:2]])
        self.assertEqual([row.state for row in rows], ["inspected"] * 3)
        self.assertEqual(rows[2].target.ad_id, "another")
        later = CreativeInspector(DATASET, "test-model", self.cache)
        fetched, = later.inspect([duplicate])
        self.assertEqual(fetched.origin, "cache")
        self.assertEqual(fetched.observation, rows[0].observation)
        changed = CreativeInspector(DATASET, "different-model", self.cache)
        self.assertEqual(changed.inspect([duplicate])[0].state, "uninspected")

    def test_no_fabricated_references_or_caching_for_invalid_parts(self):
        provider = MockCreativeProvider("invalid_reference")
        inspector = CreativeInspector(DATASET, "test-model", self.cache, provider, input_token_budget=20000)
        target = self.target(self.stills[0])
        result, = inspector.inspect([target])
        self.assertEqual(result.reason, "invalid_part_references")
        self.assertIsNone(result.observation)
        result, = CreativeInspector(DATASET, "test-model", self.cache).inspect([target])
        self.assertEqual(result.state, "uninspected")
        bad = Target("bad", "output_json.md", 1, ())
        self.assertEqual(inspector.inspect([bad])[0].reason, "missing_or_outside_media_root")

    def test_budget_and_quota_stop_calls_for_new_assets(self):
        first, second = (self.target(path) for path in self.stills[:2])
        provider = MockCreativeProvider("quota")
        inspector = CreativeInspector(DATASET, "test-model", None, provider, input_token_budget=0)
        self.assertEqual(inspector.inspect([first])[0].reason, "creative_input_budget")
        self.assertEqual(len(provider.calls), 0)
        inspector.input_token_budget = 40000
        self.assertEqual(inspector.inspect([first])[0].reason, "quota")
        self.assertEqual(inspector.inspect([second])[0].reason, "quota")
        self.assertEqual(len(provider.calls), 1)

    def _require_ffmpeg(self):
        try:
            ffmpeg_executable()
        except MediaUnavailable:
            self.skipTest("FFmpeg is unavailable")

    def test_real_video_frame_and_audio_are_windowed_and_remain_in_memory(self):
        self._require_ffmpeg()
        asset = release_asset(DATASET, self.video.relative_to(DATASET).as_posix())
        shot = frame(asset, 3201, 4000)
        self.assertGreaterEqual(shot.timestamp_ms, 3201)
        self.assertLess(shot.timestamp_ms, 4000)
        self.assertTrue(shot.part.data.startswith(b"\xff\xd8"))
        sound = audio(asset, 1000, 2000)
        with wave.open(io.BytesIO(sound.part.data), "rb") as wav:
            self.assertEqual(wav.getframerate(), 16000)
            self.assertEqual(wav.getnframes(), 16000)
        profiles = [Profile((3201,), (3200, 4000), True), Profile((4500,), (4000, 5000))]
        provider = MockCreativeProvider()
        inspector = CreativeInspector(DATASET, "test-model", self.cache, provider, input_token_budget=40000)
        results = inspector.inspect([self.target(self.video, str(i), profile) for i, profile in enumerate(profiles)])
        self.assertEqual([result.state for result in results], ["inspected", "inspected"])
        self.assertEqual(len(provider.calls), 1)
        self.assertEqual(results[0].observation.parts[0].timestamp_ms, shot.timestamp_ms)
        self.assertEqual(results[0].observation.parts[1].audio_window_ms, (3200, 4000))
        self.assertEqual(results[1].observation.parts[0].timestamp_ms, 4500)

    def test_plan_links_segment_recommendations_to_observed_original_time(self):
        self._require_ffmpeg()
        store = EvidenceStore(DATASET, DATASET / "sample_marketing_requests.csv")
        request, = [r for r in store.marketing_requests() if "CTA clicks per 100 playbacks" in r.question]
        inspector = CreativeInspector(DATASET, "test-model", None, MockCreativeProvider(), input_token_budget=150000)
        run = plan_case(request, store, creative_inspector=inspector)
        rec, = run.plan.creative_recommendations_json
        self.assertTrue(rec.reference.startswith("original "))
        self.assertIn("test hypothesis", rec.reason)
        self.assertIn(rec.source_id, {ref.source_id for ref in run.plan.evidence_refs_json})
        self.assertTrue(_case_trace(run)["creative"]["media"])

    def test_new_creative_with_a_usable_brief_and_peer_provenance(self):
        store = EvidenceStore(DATASET)
        request, = [r for r in store.marketing_requests() if "brief for one new still-image ad" in r.question]
        run = plan_case(request, store, creative_inspector=CreativeInspector(DATASET, "test-model", None))
        rec, = run.plan.creative_recommendations_json
        self.assertIsNone(rec.ad_variant_id)
        self.assertIn("headline", rec.proposed_change)
        self.assertIn("CTA", rec.proposed_change)
        self.assertEqual(run.creative.peer_use, "creative_inspiration")
        self.assertTrue(all(item.observation is None for item in run.creative.media))
