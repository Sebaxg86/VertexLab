import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sims.iracing_yaml import extract_session_info, parse_distance_meters, parse_iracing_yaml
from tests.iracing_fixtures import DEFAULT_YAML


class IracingYamlTests(unittest.TestCase):
    def test_parses_cp1252_colons_quoted_strings_and_nested_sections(self):
        raw = DEFAULT_YAML.encode('cp1252') + b'\x00ignored trailing garbage'
        parsed = parse_iracing_yaml(raw)
        info = extract_session_info(parsed)

        self.assertEqual(info['trackId'], 163)
        self.assertEqual(info['trackName'], 'Circuit de Spa-Francorchamps')
        self.assertEqual(info['trackShortName'], 'Spa')
        self.assertEqual(info['trackConfig'], 'Grand Prix Pits')
        self.assertAlmostEqual(info['trackLengthM'], 6930.0, places=3)
        self.assertEqual(info['iracingSessionId'], 123456)
        self.assertEqual(info['iracingSubSessionId'], 654321)

        # Must pick DriverCarIdx=3 (NOT Pace Car at CarIdx=0) and preserve cp1252 + colon in name.
        self.assertEqual(info['driverCarIdx'], 3)
        self.assertEqual(info['carId'], 169)
        self.assertEqual(info['carName'], 'Porsche 911 GT3 R (992)')
        self.assertEqual(info['carClassName'], 'GT3')
        self.assertEqual(info['driverName'], 'Luis: Coach Torreón')
        self.assertEqual(parsed['DriverInfo']['Drivers'][1]['CarNumber'], '024')
        self.assertAlmostEqual(info['engineMaxRpm'], 9250.0)
        self.assertEqual(
            info['shiftLights'],
            {'firstRpm': 7500.0, 'shiftRpm': 8700.0, 'lastRpm': 8950.0, 'blinkRpm': 9150.0, 'redlineRpm': 9250.0},
        )

        self.assertEqual(
            info['sectors'],
            [
                {'num': 0, 'startPct': 0.0},
                {'num': 1, 'startPct': 0.3125},
                {'num': 2, 'startPct': 0.6789},
            ],
        )
        self.assertEqual(info['sessions'][0]['type'], 'Practice')
        self.assertEqual(info['sessions'][1]['type'], 'Lone Qualify')
        self.assertEqual(info['sessions'][2]['type'], 'Race')

    def test_empty_values_and_nested_results_lists_do_not_corrupt_siblings(self):
        yaml_text = """---
WeekendInfo:
 TrackID: 42
 TrackName: laguna
 TrackConfigName:
 TrackLength: 2.24 mi
SessionInfo:
 Sessions:
 - SessionNum: 0
   SessionType: Race
   ResultsPositions:
   - Position: 1
     CarIdx: 5
   - Position: 2
     CarIdx: 8
DriverInfo:
 DriverCarIdx: 5
 DriverCarRedLine: 8200.0
 Drivers:
 - CarIdx: 5
   CarID: 99
   CarScreenName: Mazda MX-5 Cup
...
"""
        info = extract_session_info(parse_iracing_yaml(yaml_text))
        self.assertEqual(info['trackId'], 42)
        self.assertEqual(info['trackName'], 'laguna')
        self.assertIsNone(info['trackConfig'])
        self.assertAlmostEqual(info['trackLengthM'], 2.24 * 1609.344, places=2)
        self.assertEqual(info['carId'], 99)
        self.assertEqual(info['carName'], 'Mazda MX-5 Cup')
        self.assertAlmostEqual(info['engineMaxRpm'], 8200.0)
        self.assertEqual(info['sessions'][0]['type'], 'Race')

    def test_distance_unit_parsing(self):
        self.assertAlmostEqual(parse_distance_meters('4.309 km'), 4309.0)
        self.assertAlmostEqual(parse_distance_meters('1.50 mi'), 2414.016, places=2)
        self.assertAlmostEqual(parse_distance_meters('950 m'), 950.0)
        self.assertIsNone(parse_distance_meters('unknown'))


if __name__ == '__main__':
    unittest.main()
