"""Тесты чистых функций sb-panel (SPEC шаг 5). Без сети и systemd."""
import importlib.util
import os
import sys
import types
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_spec = importlib.util.spec_from_file_location("sb_panel_under_test", os.path.join(ROOT, "sb_panel.py"))
P = importlib.util.module_from_spec(_spec)
# serve не вызываем; модуль только загружается
_spec.loader.exec_module(P)


def _install_traffic_stubs():
    """Заглушки grpc/protobuf: QA-venv панели их не ставит, а импорт sb_traffic собирает сообщения."""
    try:
        grpc_spec = importlib.util.find_spec("grpc")
    except ModuleNotFoundError:
        grpc_spec = None
    if grpc_spec is None and "grpc" not in sys.modules:
        grpc = types.ModuleType("grpc")

        def insecure_channel(*_a, **_k):
            ch = types.SimpleNamespace()
            ch.unary_stream = lambda *a, **k: (lambda *aa, **kk: iter(()))
            ch.unary_unary = lambda *a, **k: (lambda *aa, **kk: types.SimpleNamespace(startedAt=0))
            return ch

        grpc.insecure_channel = insecure_channel
        sys.modules["grpc"] = grpc

    try:
        proto_spec = importlib.util.find_spec("google.protobuf")
    except ModuleNotFoundError:
        proto_spec = None
    if proto_spec is not None:
        return

    class _Field:
        def __init__(self):
            self.name = ""
            self.number = 0
            self.type = 0
            self.label = 0
            self.type_name = ""

    class _Repeated:
        def __init__(self, factory):
            self._items = []
            self._factory = factory

        def add(self, **kw):
            item = self._factory()
            for k, v in kw.items():
                setattr(item, k, v)
            self._items.append(item)
            return item

        def __iter__(self):
            return iter(self._items)

    class _MsgDesc:
        def __init__(self, name=""):
            self.name = name
            self.field = _Repeated(_Field)

    class FieldDescriptorProto:
        LABEL_OPTIONAL = 1
        LABEL_REPEATED = 3
        TYPE_STRING = 9
        TYPE_INT64 = 3
        TYPE_INT32 = 5
        TYPE_BOOL = 8
        TYPE_MESSAGE = 11

    class FileDescriptorProto:
        def __init__(self, name="", package="", syntax=""):
            self.name = name
            self.package = package
            self.syntax = syntax
            self.message_type = _Repeated(_MsgDesc)

    class DescriptorPool:
        def __init__(self):
            self._files = []

        def Add(self, fdp):
            self._files.append(fdp)

        def FindMessageTypeByName(self, name):
            short = name.rsplit(".", 1)[-1]
            for fdp in self._files:
                for m in fdp.message_type:
                    if m.name == short:
                        return m
            raise KeyError(name)

    class _DynMsg:
        def __init__(self, **kw):
            self.__dict__.update(kw)

        def SerializeToString(self):
            return b""

        @classmethod
        def FromString(cls, _data):
            return cls()

    class MessageFactory:
        def __init__(self, pool):
            self.pool = pool

        def GetPrototype(self, desc):
            return type(desc.name, (_DynMsg,), {})

    descriptor_pb2 = types.ModuleType("google.protobuf.descriptor_pb2")
    descriptor_pb2.FieldDescriptorProto = FieldDescriptorProto
    descriptor_pb2.FileDescriptorProto = FileDescriptorProto
    descriptor_pool = types.ModuleType("google.protobuf.descriptor_pool")
    descriptor_pool.DescriptorPool = DescriptorPool
    message_factory = types.ModuleType("google.protobuf.message_factory")
    message_factory.MessageFactory = MessageFactory
    # protobuf 3.x: GetMessageClass нет — sb_traffic должен взять GetPrototype через getattr
    google = sys.modules.get("google") or types.ModuleType("google")
    protobuf = types.ModuleType("google.protobuf")
    protobuf.descriptor_pb2 = descriptor_pb2
    protobuf.descriptor_pool = descriptor_pool
    protobuf.message_factory = message_factory
    google.protobuf = protobuf
    sys.modules["google"] = google
    sys.modules["google.protobuf"] = protobuf
    sys.modules["google.protobuf.descriptor_pb2"] = descriptor_pb2
    sys.modules["google.protobuf.descriptor_pool"] = descriptor_pool
    sys.modules["google.protobuf.message_factory"] = message_factory


@patch.dict(sys.modules)
def _load_sb_traffic():
    _install_traffic_stubs()
    path = os.path.join(ROOT, "sb-traffic", "sb_traffic.py")
    spec = importlib.util.spec_from_file_location("sb_traffic_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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


class PublicPanelCompat(unittest.TestCase):
    def test_version_and_public_defaults(self):
        self.assertEqual(P.VERSION, "1.0.6")
        self.assertEqual(P.PANEL_VERSION, "1.0.6")
        self.assertTrue(P.PANEL)
        self.assertEqual(P.DEFAULTS["listen"], "127.0.0.1:8888")
        self.assertEqual(P.DEFAULTS["base_path"], "")
        self.assertTrue(P.DEFAULTS["nginx_managed"])
        self.assertIn("start_password", P.DEFAULTS)
        self.assertEqual(P.LANGS, ("ru", "en"))

    def test_conf_get_requires_load(self):
        conf = P.Conf(os.path.join(ROOT, "no-such-config.json"))
        with self.assertRaises(RuntimeError):
            conf.get()

    def test_jobs_bound_ctx(self):
        jobs = P.Jobs()
        with self.assertRaises(RuntimeError):
            jobs.bound_ctx()
        jobs.ctx = ("conf", "st", "checker", "nt")
        self.assertEqual(jobs.bound_ctx(), ("conf", "st", "checker", "nt"))

    def test_ver_sort_key(self):
        self.assertEqual(P.ver_key("1.14.0"), (1, 14, 0, 1))
        self.assertIsNone(P.ver_key("not-a-version"))
        self.assertEqual(P.ver_sort_key("not-a-version"), (0, 0, 0, 0))
        self.assertEqual(max(["1.9.0", "1.14.0", "1.10.2"], key=P.ver_sort_key), "1.14.0")
        self.assertGreater(P.ver_key("1.14.0"), P.ver_key("1.13.9"))

    def test_users_edit_keeps_indent(self):
        text = (
            '{\n'
            '  "inbounds": [\n'
            '    {\n'
            '      "tag": "in-http",\n'
            '      "users": [\n'
            '        {"name": "alice"}\n'
            '      ]\n'
            '    }\n'
            '  ]\n'
            '}\n'
        )
        out = P.users_edit_text(text, [("in-http", "add", {"name": "bob"})])
        self.assertIn('"name": "bob"', out)
        self.assertIn('"name": "alice"', out)
        parsed = P.parse_jsonc(out)
        names = [u.get("name") for u in parsed["inbounds"][0]["users"]]
        self.assertEqual(names, ["alice", "bob"])


class TrafficCompat(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.T = _load_sb_traffic()

    def test_source_ip(self):
        self.assertEqual(self.T.source_ip("192.0.2.1:5678"), "192.0.2.1")
        self.assertEqual(self.T.source_ip("[2001:db8::1]:443"), "2001:db8::1")
        self.assertEqual(self.T.source_ip("::ffff:192.0.2.1"), "192.0.2.1")
        self.assertEqual(self.T.source_ip(""), "")
        self.assertEqual(self.T.source_ip("not-an-ip"), "")

    def test_protobuf3_getprototype_and_metadata_tuple(self):
        self.assertIn("ConnectionEvents", self.T.M)
        self.assertIn("StartedAt", self.T.M)
        client = self.T.APIClient("127.0.0.1:9091", "secret")
        self.assertEqual(client.metadata, (("authorization", "Bearer secret"),))
        self.assertIsInstance(client.metadata, tuple)
        bare = self.T.APIClient("127.0.0.1:9091")
        self.assertIsNone(bare.metadata)

    def test_doc_fallback_for_cli(self):
        with patch.object(self.T, "__doc__", None), patch("sys.stdout"), self.assertRaises(SystemExit) as exit_ctx:
            self.T.main(["--version"])
        self.assertEqual(exit_ctx.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
