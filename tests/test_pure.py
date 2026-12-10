"""Тесты чистых функций sb-panel (SPEC шаг 5). Без сети и systemd."""
import importlib.util
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_spec = importlib.util.spec_from_file_location("sb_panel_under_test", os.path.join(ROOT, "sb_panel.py"))
P = importlib.util.module_from_spec(_spec)
# serve не вызываем; модуль только загружается
_spec.loader.exec_module(P)


class PasswordHash(unittest.TestCase):
    def test_roundtrip(self):
        h = P.hash_pw("secret-ok")
        self.assertTrue(P.check_pw("secret-ok", h))
        self.assertFalse(P.check_pw("wrong", h))
        self.assertFalse(P.check_pw("secret-ok", "bad"))

    def test_start_pw(self):
        self.assertEqual(P.get_start_pw({"start_password": " abc "}), "abc")
        self.assertEqual(P.get_start_pw({}), "")
        self.assertEqual(P.get_start_pw(None), "")


class Jsonc(unittest.TestCase):
    def test_comments_and_trailing_comma(self):
        text = '{\n  // line\n  "a": 1, /*x*/\n  "b": [2, 3,],\n}\n'
        self.assertEqual(P.parse_jsonc(text), {"a": 1, "b": [2, 3]})

    def test_mask_preserves_offsets(self):
        src = '{"k":1} // tail'
        m = P.mask_jsonc(src)
        self.assertEqual(len(m), len(src))
        self.assertTrue(m.startswith('{"k":1}'))

    def test_jspan_object(self):
        t = P.mask_jsonc('{"u":"x","n":2}')
        node = P.JSpan(t).value()
        self.assertEqual(node["t"], "obj")
        self.assertEqual(P.jget(node, "u")["v"], "x")
        self.assertIsNone(P.jget(node, "missing"))


class ConfHelpers(unittest.TestCase):
    def test_deep_merge(self):
        base = {"a": 1, "b": {"c": 2, "d": 3}}
        over = {"b": {"c": 9}, "e": 4}
        self.assertEqual(P.deep_merge(base, over), {"a": 1, "b": {"c": 9, "d": 3}, "e": 4})

    def test_precheck_re(self):
        self.assertTrue(P.PRECHECK_RE.match("sing-box check -c {config}"))
        self.assertTrue(P.PRECHECK_RE.match("sing-box check -C /etc/sing-box"))
        self.assertFalse(P.PRECHECK_RE.match("rm -rf /"))
        self.assertFalse(P.PRECHECK_RE.match("sing-box run -c {config}"))

    def test_domain_re(self):
        self.assertTrue(P.DOMAIN_RE.match("vpn.example.com"))
        self.assertFalse(P.DOMAIN_RE.match("not a domain"))
        self.assertFalse(P.DOMAIN_RE.match("-bad.com"))

    def test_link_host(self):
        self.assertEqual(P.link_host({"links": {"host": " a.example "}}), "a.example")
        self.assertEqual(P.link_host({"links": {"host": ""}}), "")

    def test_require_http_url(self):
        self.assertEqual(P._require_http_url("https://example.com/x"), "https://example.com/x")
        with self.assertRaises(ValueError):
            P._require_http_url("file:///etc/passwd")
        with self.assertRaises(ValueError):
            P._require_http_url("ftp://x")

    def test_validate_conf_start_password(self):
        c = P.deep_merge(P.DEFAULTS, {
            "listen": "127.0.0.1:8888",
            "start_password": "secret1",
            "auth": {"admin": {"login": "admin", "hash": P.hash_pw("adminpass"), "default": False}},
        })
        self.assertEqual(P.validate_conf(c), [])
        c2 = P.deep_merge(c, {"start_password": "x"})
        self.assertTrue(any("start_password" in e for e in P.validate_conf(c2)))


class BlockMark(unittest.TestCase):
    def test_block_re(self):
        m = P.BLOCK_RE.match("  #sbm-blocked# {\"name\":\"u\"}")
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "  ")
        self.assertIn("name", m.group(2))


if __name__ == "__main__":
    unittest.main()
