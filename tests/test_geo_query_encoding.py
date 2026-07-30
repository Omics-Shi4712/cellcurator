import sys
import types
import unittest
from unittest.mock import Mock, patch


# geo_query imports Biopython for SRA lookups, which these SOFT tests do not use.
if "Bio" not in sys.modules:
    bio = types.ModuleType("Bio")
    bio.Entrez = types.SimpleNamespace(email=None, api_key=None)
    sys.modules["Bio"] = bio

from query.geo_query import GEO_Solver


class GeoSoftEncodingTest(unittest.TestCase):
    @staticmethod
    def response(soft: str) -> Mock:
        response = Mock(status_code=200)
        response.content = soft.encode("utf-8")
        # This reproduces requests' wrong fallback for GEO's charset-less response.
        response.text = response.content.decode("iso-8859-1")
        return response

    def test_gsm_soft_is_decoded_as_utf8(self):
        solver = GEO_Solver()
        solver.session.get = Mock(return_value=self.response(
            "!Sample_geo_accession = GSM1\n"
            "!Sample_extract_protocol_ch1 = Add 5 μl at 4 °C\n"
        ))

        with patch("query.geo_query.time.sleep"):
            result = solver.get_gsm_soft("GSM1")

        self.assertEqual(result["extract_protocol"], ["Add 5 μl at 4 °C"])

    def test_gse_soft_is_decoded_as_utf8(self):
        solver = GEO_Solver()
        solver.session.get = Mock(return_value=self.response(
            "!Series_geo_accession = GSE1\n"
            "!Series_summary = Incubated at 37 °C with 5 μl reagent\n"
        ))

        with patch("query.geo_query.time.sleep"):
            result = solver.get_gse_soft("GSE1")

        self.assertEqual(result["summary"], "Incubated at 37 °C with 5 μl reagent")


if __name__ == "__main__":
    unittest.main()
