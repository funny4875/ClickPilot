import io
import json
import unittest
from unittest.mock import patch
import update_check

class UpdateCheckTests(unittest.TestCase):
    def test_newer_and_current_versions(self):
        for tag, expected in [('v1.0.8', 'v1.0.8'), ('v1.0.7', None), ('v1.0.6', None), ('v1.0.8-rc1', None)]:
            with self.subTest(tag=tag), patch('update_check.urlopen', return_value=io.BytesIO(json.dumps({'tag_name': tag}).encode())):
                self.assertEqual(update_check.latest_update('1.0.7'), expected)

    def test_offline(self):
        with patch('update_check.urlopen', side_effect=OSError('offline')):
            self.assertIsNone(update_check.latest_update('1.0.7'))

if __name__ == '__main__': unittest.main()
