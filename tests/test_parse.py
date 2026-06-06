from __future__ import annotations

import unittest

from mas_litebus.llm.parse import extract_json, extract_json_then_code


class ExtractJsonTests(unittest.TestCase):
    def test_plain_json(self) -> None:
        self.assertEqual(extract_json('{"a": 1}'), {"a": 1})

    def test_markdown_fence(self) -> None:
        self.assertEqual(extract_json('```json\n{"a": 1}\n```'), {"a": 1})

    def test_leading_prose(self) -> None:
        self.assertEqual(extract_json('Here is the plan: {"steps": ["retrieve"]}'), {"steps": ["retrieve"]})

    def test_trailing_brace_in_prose_does_not_break_match(self) -> None:
        # Regression: a greedy {.*} regex spanned to the LAST brace and failed.
        # The balanced-object finder must recover the first valid object.
        self.assertEqual(
            extract_json('{"summary": "done"}\nNote: use {curly} carefully.'),
            {"summary": "done"},
        )

    def test_first_of_two_objects(self) -> None:
        self.assertEqual(
            extract_json('Plan: {"steps": ["retrieve"]} and {"other": 1}'),
            {"steps": ["retrieve"]},
        )

    def test_trailing_comma_is_tolerated(self) -> None:
        self.assertEqual(extract_json('{"a": 1, "b": 2,}'), {"a": 1, "b": 2})

    def test_nested_object(self) -> None:
        self.assertEqual(
            extract_json('noise {"a": {"b": [1, 2]}} tail'),
            {"a": {"b": [1, 2]}},
        )

    def test_stray_closing_brace_before_object(self) -> None:
        # Regression: a '}' before the object must not desync the brace counter
        # and make the finder miss the first valid object that follows.
        self.assertEqual(extract_json('} then {"a": 1}'), {"a": 1})
        self.assertEqual(extract_json('oops } {"steps": ["retrieve"]}'), {"steps": ["retrieve"]})

    def test_empty_raises(self) -> None:
        with self.assertRaises(ValueError):
            extract_json("")

    def test_no_json_raises(self) -> None:
        with self.assertRaises(ValueError):
            extract_json("just some prose, no object here")


class ExtractJsonThenCodeTests(unittest.TestCase):
    def test_header_then_delimited_code(self) -> None:
        text = '{"artifact_kind": "csv_analysis"}\n---CODE---\nprint(1)\n'
        header, code = extract_json_then_code(text)
        self.assertEqual(header["artifact_kind"], "csv_analysis")
        self.assertEqual(code.strip(), "print(1)")

    def test_code_in_fence(self) -> None:
        text = '{"artifact_kind": "x"}\n```python\nprint(2)\n```'
        header, code = extract_json_then_code(text)
        self.assertEqual(code.strip(), "print(2)")

    def test_no_header_falls_back_to_code_body(self) -> None:
        header, code = extract_json_then_code("print('hello')")
        self.assertEqual(header["artifact_kind"], "generic_checklist")
        self.assertIn("hello", code)

    def test_braces_in_code_do_not_confuse_header_split(self) -> None:
        text = '{"artifact_kind": "x"}\n---CODE---\nd = {"k": [1, 2]}\nprint(d)\n'
        header, code = extract_json_then_code(text)
        self.assertEqual(header["artifact_kind"], "x")
        self.assertIn('d = {"k": [1, 2]}', code)


if __name__ == "__main__":
    unittest.main()
