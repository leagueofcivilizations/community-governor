from contextlib import redirect_stdout
from io import StringIO
import unittest
from unittest.mock import patch

from tools import check_public


class PublicTests(unittest.TestCase):
    def scan(self, text, name='README.md'):
        with redirect_stdout(StringIO()) as output:
            code = check_public.check([('', name, 12, text)])
        if code:
            self.assertIn(f'{name}:12:', output.getvalue())
            self.assertNotIn(text, output.getvalue())
        return code

    def test_public_patterns_without_private_list(self):
        with patch.object(check_public, 'TOOLS', check_public.ROOT / 'tests'):
            for path in ('/' + 'Users/', '/' + 'home/', 'C:' + chr(92), 'secrets' + '/'):
                self.assertEqual(self.scan(path + 'example'), 1)
            for prefix in ('lk_', 'pk_'):
                self.assertEqual(self.scan(prefix + '0' * 8), 1)
                self.assertEqual(self.scan(prefix + '0' * 7), 0)
            self.assertEqual(self.scan('LOCIV_ACCESS_KEY'), 0)

    def test_catalog_names_only_in_governor(self):
        self.assertEqual(self.scan("'grain'"), 0)
        self.assertEqual(self.scan("'grain'", 'governor/jobs/example.py'), 1)
        self.assertEqual(self.scan("'founding_stone'", 'governor/content/example.py'), 0)
