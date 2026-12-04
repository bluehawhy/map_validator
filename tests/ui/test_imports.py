"""Optional Qt smoke import; no windows, hooks or capture operations."""
import importlib.util
import unittest


@unittest.skipUnless(importlib.util.find_spec("PyQt6"), "PyQt6 not installed")
class UIImportTests(unittest.TestCase):
    def test_common_widgets_import(self):
        from ui.widgets.evidence_layers import EvidenceLayers
        from ui.widgets.image_preview import EvidencePreview
        from ui.widgets.individual_review_controls import IndividualReviewControls
        self.assertTrue(all(callable(cls) for cls in
                            (EvidenceLayers, EvidencePreview, IndividualReviewControls)))
