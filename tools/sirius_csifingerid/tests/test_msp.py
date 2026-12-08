import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sirius_runner as runner  # noqa: E402


class MspQueryTests(unittest.TestCase):
    def test_mspurity_ids_and_existing_peak_ids(self):
        fixture = Path(__file__).resolve().parents[1] / "test-data" / "mspurity-mona.msp"
        first, second = fixture.read_bytes().split(b"\n\n")
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "galaxy.dat"
            query = Path(directory) / "query.msp"
            for header in (b"PEAKID: native", b'Comments: "PEAKID=native"'):
                with self.subTest(header=header):
                    second_with_id = second.replace(b"Num Peaks:", header + b"\nNum Peaks:")
                    source.write_bytes(first + b"\n\n" + second_with_id)
                    runner.prepare_msp_query(source, query)
                    expected = first.replace(b"Num Peaks:", b"PEAKID: 11\nNum Peaks:")
                    self.assertEqual(query.read_bytes(), expected + b"\n\n" + second_with_id)

    def test_massbank_export_explains_how_to_reexport(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "galaxy.dat"
            source.write_bytes(b"PK$NUM_PEAK: 1\nPK$PEAK: m/z int. rel.int.\n")
            with self.assertRaisesRegex(SystemExit, "MSP.*Num Peaks:.*MGF"):
                runner.prepare_msp_query(source, Path(directory) / "query.msp")
