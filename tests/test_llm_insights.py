from __future__ import annotations

from pathlib import Path
import tempfile
import sys
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from jmc_dfs_agent.llm_insights import (
    LlmInsightError,
    LlmChunkInsight,
    _INSIGHT_JSON_SCHEMA,
    _extract_json_payload,
    _sanitize_text_for_prompt,
    aggregate_chunk_insights,
    resolve_api_key,
    split_text_into_chunks,
)
from jmc_dfs_agent.models import RunStatus


class LlmInsightsTests(unittest.TestCase):
    def test_split_text_into_chunks(self) -> None:
        text = "abcdefghij"
        chunks = split_text_into_chunks(text, max_chunk_chars=4, max_chunks=5)
        self.assertEqual(chunks, ["abcd", "efgh", "ij"])

    def test_split_text_into_chunks_honors_max_chunks(self) -> None:
        text = "abcdefghij"
        chunks = split_text_into_chunks(text, max_chunk_chars=3, max_chunks=2)
        self.assertEqual(chunks, ["abc", "def"])

    def test_aggregate_chunk_insights_majority_status(self) -> None:
        result = aggregate_chunk_insights(
            [
                LlmChunkInsight(
                    status=RunStatus.FAILED,
                    confidence=0.9,
                    root_cause="Missing input file",
                    insights=["Input path is empty"],
                    evidence_lines=["FileNotFoundError at line 212"],
                    fix_suggestions=["Validate metadata path before run"],
                ),
                LlmChunkInsight(
                    status=RunStatus.FAILED,
                    confidence=0.8,
                    root_cause="Missing input file",
                    insights=["Stderr confirms missing file"],
                    evidence_lines=["No such file or directory"],
                    fix_suggestions=["Upload input file to expected folder"],
                ),
            ]
        )
        self.assertEqual(result.status, RunStatus.FAILED)
        self.assertEqual(result.root_cause, "Missing input file")
        self.assertGreaterEqual(result.confidence or 0, 0.8)
        self.assertTrue(result.fix_suggestions)

    def test_extract_json_payload_from_fenced_block(self) -> None:
        payload = _extract_json_payload(
            """```json
            {"status":"failed","confidence":0.87}
            ```"""
        )
        self.assertEqual(payload["status"], "failed")
        self.assertEqual(payload["confidence"], 0.87)

    def test_resolve_api_key_from_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            key_file = Path(temp_dir) / "openai.key"
            key_file.write_text("# comment\n\nsk-test-123\n", encoding="utf-8")
            key = resolve_api_key(api_key_env="DOES_NOT_EXIST", api_key_file=str(key_file))
            self.assertEqual(key, "sk-test-123")

    def test_resolve_api_key_file_missing_raises(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            missing_path = Path(temp_dir) / "missing_openai_key.txt"
            with self.assertRaises(LlmInsightError):
                resolve_api_key(api_key_env="DOES_NOT_EXIST", api_key_file=str(missing_path))

    def test_insight_json_schema_contains_required_fields(self) -> None:
        payload = _extract_json_payload(_INSIGHT_JSON_SCHEMA)
        self.assertEqual(payload["type"], "object")
        self.assertIn("status", payload["required"])
        self.assertIn("fix_suggestions", payload["required"])

    def test_sanitize_text_for_prompt_replaces_null_byte(self) -> None:
        cleaned = _sanitize_text_for_prompt("abc\x00def")
        self.assertEqual(cleaned, "abc\\x00def")


if __name__ == "__main__":
    unittest.main()
