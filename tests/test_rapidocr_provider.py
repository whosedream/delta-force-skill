"""Tests for RapidOCR provider selection (DELTA_OCR_PROVIDER / DELTA_OCR_THREADS) and CPU fallback."""

import os
import unittest
from unittest.mock import MagicMock, patch

from scripts import rapidocr_reader


class RapidOcrProviderTests(unittest.TestCase):
    def setUp(self):
        self._saved_engine = rapidocr_reader._ocr_engine
        rapidocr_reader._ocr_engine = None

    def tearDown(self):
        rapidocr_reader._ocr_engine = self._saved_engine

    def test_default_provider_uses_cpu_two_threads(self):
        fake_cls = MagicMock()
        with patch.dict(os.environ, {}, clear=False), \
             patch("rapidocr.RapidOCR", fake_cls):
            os.environ.pop("DELTA_OCR_PROVIDER", None)
            os.environ.pop("DELTA_OCR_THREADS", None)
            rapidocr_reader._get_engine()
        fake_cls.assert_called_once_with(params={
            "EngineConfig.onnxruntime.intra_op_num_threads": 2,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        })

    def test_dml_provider_passes_use_dml_true(self):
        fake_cls = MagicMock()
        with patch.dict(os.environ, {"DELTA_OCR_PROVIDER": "dml", "DELTA_OCR_THREADS": "4"}), \
             patch("rapidocr.RapidOCR", fake_cls):
            rapidocr_reader._get_engine()
        fake_cls.assert_called_once_with(params={
            "EngineConfig.onnxruntime.intra_op_num_threads": 4,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
            "EngineConfig.onnxruntime.use_dml": True,
        })

    def test_dml_initialization_error_falls_back_to_cpu(self):
        cpu_engine = object()
        fake_cls = MagicMock(side_effect=[RuntimeError("dml unavailable"), cpu_engine])
        with patch.dict(os.environ, {"DELTA_OCR_PROVIDER": "dml"}), \
             patch("rapidocr.RapidOCR", fake_cls):
            engine = rapidocr_reader._get_engine()
        self.assertIs(engine, cpu_engine)
        self.assertEqual(fake_cls.call_count, 2)
        self.assertTrue(fake_cls.call_args_list[0].kwargs["params"]["EngineConfig.onnxruntime.use_dml"])
        self.assertNotIn("EngineConfig.onnxruntime.use_dml", fake_cls.call_args_list[1].kwargs["params"])


if __name__ == "__main__":
    unittest.main()
