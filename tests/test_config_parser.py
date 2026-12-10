"""TVBox JSONC is parsed strictly as data without corrupting string contents."""
import unittest

from livevideo.config_parser import parse_config_text


class ConfigParserTests(unittest.TestCase):
    def test_urls_comment_text_and_escaped_quotes_stay_inside_strings(self):
        text = r'''{
          "url": "https://example.test/a//b?x=/*value*/",
          "text": "a \"quote\" // still a string",
          "path": "C:\\media\\file",
          "sites": [{"api": "http://example.test/api.php/provide/vod/"}]
        }'''
        value = parse_config_text(text)
        self.assertEqual(value["url"], "https://example.test/a//b?x=/*value*/")
        self.assertEqual(value["text"], 'a "quote" // still a string')
        self.assertEqual(value["path"], r"C:\media\file")
        self.assertEqual(value["sites"][0]["api"], "http://example.test/api.php/provide/vod/")

    def test_comments_and_trailing_commas_before_braces_and_brackets(self):
        text = '''\ufeff{
          // directory URL is not a comment
          "sites": [
            {"name": "样本", "type": 1, /* before brace */ },
            // before bracket
          ], /* before outer brace */
        } // final comment'''
        self.assertEqual(parse_config_text(text), {"sites": [{"name": "样本", "type": 1}]})

    def test_comment_between_key_and_value_keeps_tokens_separate(self):
        self.assertEqual(parse_config_text('{"sites"/* note */:/* note */[]}'), {"sites": []})
        with self.assertRaises(ValueError):
            parse_config_text('{"number": 1/* cannot join numbers */2}')

    def test_unclosed_block_comment_is_rejected_including_after_trailing_comma(self):
        for text in ('{"sites": [] /* unfinished', '{"sites": [], /* unfinished', '{} /* unfinished'):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "unterminated_config_comment"):
                parse_config_text(text)

    def test_nonfinite_numbers_are_rejected(self):
        for number in ("NaN", "Infinity", "-Infinity", "1e999", "-1e999"):
            with self.subTest(number=number), self.assertRaises(ValueError):
                parse_config_text('{"value": ' + number + '}')

    def test_top_level_must_be_an_object(self):
        for text in ("[]", '[{"sites": []}]', "null", "true", '"config"', "42"):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "config_top_level_must_be_object"):
                parse_config_text(text)

    def test_malformed_json_is_rejected(self):
        for text in ("", "{", '{"sites": [}', '{"a":1,,}', '{"a":"unterminated}', '{"a":1} {"b":2}', "<html>failure</html>"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_config_text(text)


if __name__ == "__main__":
    unittest.main()
